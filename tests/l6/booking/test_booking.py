"""口頭試問の予約（L6 U1 予約）：Zoom リンクの検査、枠の作成、二重予約の防止、画面。"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import threading
import unittest
from unittest import mock

from n1.booking import service as booking
from n1.booking.zoom import normalize_zoom_url
from n1.contracts import Forbidden, InvalidRequest, NotFound, StateConflict
from n1.core.db import new_id
from l6_helpers import UiTest, form_post

ZOOM = "https://us02web.zoom.us/j/123456789?pwd=abc"


def future_jst(days: int = 3, hour: int = 10) -> dt.datetime:
    base = dt.datetime.now(booking.JST) + dt.timedelta(days=days)
    return base.replace(hour=hour, minute=0, second=0, microsecond=0)


def local_text(value: dt.datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M")


class ZoomUrlTest(unittest.TestCase):
    def test_accepts_zoom_and_subdomains(self):
        for url in ("https://zoom.us/j/1", "https://us02web.zoom.us/j/1?pwd=x", "https://ZOOM.us/j/1",
                    "https://zoom.us:443/j/1"):
            self.assertEqual(normalize_zoom_url(url), url)

    def test_empty_means_unset(self):
        self.assertEqual(normalize_zoom_url("  "), "")

    def test_rejects_others(self):
        bad = ("http://zoom.us/j/1", "https://evilzoom.us/j/1", "https://zoom.us.evil.com/j/1",
               "https://evil.com/zoom.us", "https://zoom.us@evil.com/j/1", "https://user:pw@zoom.us/j/1",
               "https://zoom.us\\@evil.com", "https://zoom.us:8443/j", "javascript:alert(1)", "ftp://zoom.us/x",
               "https://zoom.us/a b", "https://.zoom.us/j", "https://zoom.us/" + "a" * 600, "https://zoom.us/あ",
               "//zoom.us/j/1", "zoom.us/j/1")
        for url in bad:
            with self.assertRaises(ValueError, msg=url):
                normalize_zoom_url(url)


class PlanSlotsTest(unittest.TestCase):
    def test_slots_with_breaks_and_remainder_dropped(self):
        s = future_jst()
        got = booking.plan_slots(s, s + dt.timedelta(minutes=50), 15, 5)
        # 0-15, 20-35, 40-55 は 50 分に収まらない
        self.assertEqual([(a - s).seconds // 60 for a, _ in got], [0, 20])

    def test_bad_inputs(self):
        s = future_jst()
        for args in ((s, s, 15, 5), (s, s + dt.timedelta(hours=1), 2, 5), (s, s + dt.timedelta(hours=1), 15, 90),
                     (s, s + dt.timedelta(minutes=10), 15, 5), (s, s + dt.timedelta(days=30), 5, 0)):
            with self.assertRaises(InvalidRequest, msg=args):
                booking.plan_slots(*args)


class BookingBase(UiTest):
    def setUp(self):
        super().setUp()
        self.client = self.login("professor")
        self.student_client = self.client
        self.attempt_id = self.student_attempt(self.client)  # 同じ Client を学生の役へ切り替える
        self.conn = self.app.ctx.connect()
        self.addCleanup(self.conn.close)
        row = self.conn.execute("SELECT course_id, exam_version_id, student_id FROM attempts WHERE attempt_id=?",
                                (self.attempt_id,)).fetchone()
        self.course_id, self.ev_id, self.student_id = row["course_id"], row["exam_version_id"], row["student_id"]
        self.prof_id = self.conn.execute(
            "SELECT user_id FROM enrollments WHERE course_id=? AND role='professor'", (self.course_id,)).fetchone()[0]

    def make_slots(self, minutes: int = 45, **kw) -> list[str]:
        s = kw.pop("start", future_jst())
        return booking.create_slots(
            self.conn, self.course_id, self.prof_id, format=kw.pop("format", "presentation"), range_start=s,
            range_end=s + dt.timedelta(minutes=minutes), slot_minutes=15, break_minutes=0,
            zoom_url=kw.pop("zoom_url", ZOOM))

    def second_attempt(self) -> tuple[str, str]:
        """同じ授業の 2 人目の学生と Attempt を DB に足す。"""
        uid, aid = new_id("u_"), new_id("a_")
        self.conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES (?,?,?,?)",
                          (uid, "Second Student", "student", "demo"))
        # enrollments には足さない（デモの「学生へ切り替え」が先頭の学生を選ぶので、2 人目に切り替わらないようにする）
        self.conn.execute("INSERT INTO attempts(attempt_id, course_id, exam_version_id, student_id, state) VALUES (?,?,?,?,?)",
                          (aid, self.course_id, self.ev_id, uid, "DRAFT"))
        return uid, aid


class ServiceTest(BookingBase):
    def test_create_slots_stores_utc(self):
        ids = self.make_slots(30)
        self.assertEqual(len(ids), 2)
        row = self.conn.execute("SELECT starts_at_utc, ends_at_utc FROM booking_slots WHERE slot_id=?", (ids[0],)).fetchone()
        self.assertTrue(row["starts_at_utc"].endswith("Z"))
        self.assertEqual(booking.from_utc_text(row["starts_at_utc"]), future_jst().astimezone(dt.timezone.utc))

    def test_create_needs_professor_future_and_zoom(self):
        s = future_jst()
        common = dict(format="presentation", range_start=s, range_end=s + dt.timedelta(minutes=30),
                      slot_minutes=15, break_minutes=0, zoom_url=ZOOM)
        with self.assertRaises(Forbidden):
            booking.create_slots(self.conn, self.course_id, self.student_id, **common)
        with self.assertRaises(InvalidRequest):
            booking.create_slots(self.conn, self.course_id, self.prof_id, **{**common, "zoom_url": "https://evil.com/x"})
        with self.assertRaises(InvalidRequest):
            booking.create_slots(self.conn, self.course_id, self.prof_id, **{**common, "format": "exam"})
        past = dt.datetime.now(booking.JST) - dt.timedelta(days=1)
        with self.assertRaises(InvalidRequest):
            booking.create_slots(self.conn, self.course_id, self.prof_id,
                                 **{**common, "range_start": past, "range_end": past + dt.timedelta(minutes=30)})

    def test_reserve_one_student_one_slot(self):
        a, b = self.make_slots(30)
        booked = booking.reserve(self.conn, self.attempt_id, self.student_id, a)
        self.assertEqual(booked.slot_id, a)
        self.assertEqual(booked.student_id, self.student_id)
        self.assertNotIn(a, [s.slot_id for s in booking.open_slots(self.conn, self.course_id)])
        # 同じ枠をもう一度選んでも同じ予約のまま
        self.assertEqual(booking.reserve(self.conn, self.attempt_id, self.student_id, a).reservation_id, booked.reservation_id)
        # 別の枠に付け替える：古い枠は空きに戻る
        moved = booking.reserve(self.conn, self.attempt_id, self.student_id, b)
        self.assertEqual(moved.slot_id, b)
        self.assertEqual(booking.current_reservation(self.conn, self.attempt_id).slot_id, b)
        self.assertIn(a, [s.slot_id for s in booking.open_slots(self.conn, self.course_id)])
        active = self.conn.execute("SELECT COUNT(*) FROM booking_reservations WHERE attempt_id=? AND released_at_utc IS NULL",
                                   (self.attempt_id,)).fetchone()[0]
        self.assertEqual(active, 1)

    def test_second_student_cannot_take_a_booked_slot(self):
        a, _ = self.make_slots(30)
        uid2, aid2 = self.second_attempt()
        booking.reserve(self.conn, self.attempt_id, self.student_id, a)
        with self.assertRaises(StateConflict):
            booking.reserve(self.conn, aid2, uid2, a)
        self.assertIsNone(booking.current_reservation(self.conn, aid2))

    def test_unique_index_blocks_double_booking_even_without_the_service(self):
        a, _ = self.make_slots(30)
        uid2, aid2 = self.second_attempt()
        booking.reserve(self.conn, self.attempt_id, self.student_id, a)
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO booking_reservations(reservation_id, slot_id, attempt_id, student_id, reserved_at_utc)"
                " VALUES (?,?,?,?,?)", (new_id("res_"), a, aid2, uid2, "2026-01-01T00:00:00Z"))
        b = self.make_slots(15, start=future_jst(4))[0]
        with self.assertRaises(sqlite3.IntegrityError):  # 1 Attempt に 2 件の有効な予約も不可
            self.conn.execute(
                "INSERT INTO booking_reservations(reservation_id, slot_id, attempt_id, student_id, reserved_at_utc)"
                " VALUES (?,?,?,?,?)", (new_id("res_"), b, self.attempt_id, self.student_id, "2026-01-01T00:00:00Z"))

    def test_concurrent_booking_gives_exactly_one_winner(self):
        for _ in range(5):  # 競り合いを数回くり返す
            (slot,) = self.make_slots(15, start=future_jst(10 + _))
            users = [(self.attempt_id, self.student_id), self.second_attempt()[::-1]]
            barrier, results = threading.Barrier(2), []

            def run(attempt_id: str, student_id: str) -> None:
                conn = self.app.ctx.connect()
                try:
                    barrier.wait()
                    booking.reserve(conn, attempt_id, student_id, slot)
                    results.append("ok")
                except StateConflict:
                    results.append("conflict")
                finally:
                    conn.close()

            threads = [threading.Thread(target=run, args=u) for u in users]
            for th in threads:
                th.start()
            for th in threads:
                th.join(timeout=60)
            self.assertEqual(sorted(results), ["conflict", "ok"])
            n = self.conn.execute("SELECT COUNT(*) FROM booking_reservations WHERE slot_id=? AND released_at_utc IS NULL",
                                  (slot,)).fetchone()[0]
            self.assertEqual(n, 1)
            for aid in (self.attempt_id, users[1][0]):  # 次の回のため、予約を解除する
                try:
                    booking.cancel(self.conn, aid, self.conn.execute(
                        "SELECT student_id FROM attempts WHERE attempt_id=?", (aid,)).fetchone()[0])
                except NotFound:
                    pass

    def test_other_courses_slot_and_other_students_attempt_are_refused(self):
        other = self.login("professor")
        other_aid = self.student_attempt(other)
        other_conn = self.app.ctx.connect()
        self.addCleanup(other_conn.close)
        o_course, o_prof = other_conn.execute(
            "SELECT a.course_id, e.user_id FROM attempts a JOIN enrollments e ON e.course_id=a.course_id AND e.role='professor'"
            " WHERE a.attempt_id=?", (other_aid,)).fetchone()
        s = future_jst()
        (foreign,) = booking.create_slots(other_conn, o_course, o_prof, format="interview", range_start=s,
                                          range_end=s + dt.timedelta(minutes=15), slot_minutes=15, break_minutes=0, zoom_url="")
        with self.assertRaises(NotFound):
            booking.reserve(self.conn, self.attempt_id, self.student_id, foreign)
        (mine,) = self.make_slots(15)
        with self.assertRaises(Forbidden):
            booking.reserve(self.conn, self.attempt_id, o_prof, mine)

    def test_cannot_change_or_book_after_start(self):
        a, b = self.make_slots(30)
        booking.reserve(self.conn, self.attempt_id, self.student_id, a)
        started = booking.from_utc_text(self.conn.execute(
            "SELECT starts_at_utc FROM booking_slots WHERE slot_id=?", (a,)).fetchone()[0]) + dt.timedelta(minutes=1)
        with self.assertRaises(StateConflict):
            booking.reserve(self.conn, self.attempt_id, self.student_id, b, now=started)
        with self.assertRaises(StateConflict):
            booking.cancel(self.conn, self.attempt_id, self.student_id, now=started)
        self.assertEqual(booking.current_reservation(self.conn, self.attempt_id).slot_id, a)

    def test_cancel_frees_the_slot(self):
        a, _ = self.make_slots(30)
        booking.reserve(self.conn, self.attempt_id, self.student_id, a)
        booking.cancel(self.conn, self.attempt_id, self.student_id)
        self.assertIsNone(booking.current_reservation(self.conn, self.attempt_id))
        self.assertIn(a, [s.slot_id for s in booking.open_slots(self.conn, self.course_id)])

    def test_join_window(self):
        (a,) = self.make_slots(15)
        slot = booking.schedule_for_professor(self.conn, self.prof_id)[0]
        start = booking.from_utc_text(slot.starts_at_utc)
        self.assertFalse(booking.can_join(slot, now=start - dt.timedelta(minutes=11)))
        self.assertTrue(booking.can_join(slot, now=start - dt.timedelta(minutes=10)))
        self.assertTrue(booking.can_join(slot, now=start + dt.timedelta(minutes=14)))
        self.assertFalse(booking.can_join(slot, now=start + dt.timedelta(minutes=15)))

    def test_delete_and_zoom_update(self):
        a, b = self.make_slots(30)
        booking.set_zoom_url(self.conn, a, self.prof_id, "https://zoom.us/j/9")
        self.assertEqual(self.conn.execute("SELECT zoom_url FROM booking_slots WHERE slot_id=?", (a,)).fetchone()[0],
                         "https://zoom.us/j/9")
        with self.assertRaises(InvalidRequest):
            booking.set_zoom_url(self.conn, a, self.prof_id, "https://evil.com/")
        with self.assertRaises(Forbidden):
            booking.set_zoom_url(self.conn, a, self.student_id, "https://zoom.us/j/9")
        booking.reserve(self.conn, self.attempt_id, self.student_id, a)
        with self.assertRaises(StateConflict):
            booking.delete_slot(self.conn, a, self.prof_id)
        booking.delete_slot(self.conn, b, self.prof_id)
        self.assertEqual(len(booking.schedule_for_professor(self.conn, self.prof_id)), 1)

    # ---- 12/23 の自動レビュー #44

    def test_overlapping_slots_of_the_same_professor_are_refused(self):
        s = future_jst()
        (first,) = self.make_slots(15, start=s)
        with self.assertRaises(StateConflict):
            self.make_slots(15, start=s)  # 10:00-10:15 をもう一度
        with self.assertRaises(StateConflict):
            self.make_slots(30, start=s - dt.timedelta(minutes=5))  # 端が重なる
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM booking_slots").fetchone()[0], 1)
        (next_slot,) = self.make_slots(15, start=s + dt.timedelta(minutes=15))  # ちょうど隣は作れる
        self.assertNotEqual(first, next_slot)

    def test_time_is_read_after_the_write_lock(self):
        """判定に使う時刻は BEGIN IMMEDIATE のあとに読む（ロック待ちのあいだに開始時刻を過ぎる競合）。"""
        a, b = self.make_slots(30)
        booking.reserve(self.conn, self.attempt_id, self.student_id, a)
        seen = []

        def fake_now():
            seen.append(self.conn.in_transaction)
            return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)

        with mock.patch.object(booking, "utcnow", side_effect=fake_now):
            booking.reserve(self.conn, self.attempt_id, self.student_id, b)
            booking.cancel(self.conn, self.attempt_id, self.student_id)
        self.assertTrue(seen and all(seen), seen)

    def test_start_boundary_is_decided_at_lock_time(self):
        a, _ = self.make_slots(30)
        start = booking.from_utc_text(self.conn.execute(
            "SELECT starts_at_utc FROM booking_slots WHERE slot_id=?", (a,)).fetchone()[0])
        with mock.patch.object(booking, "utcnow", return_value=start):  # ちょうど開始の時刻
            with self.assertRaises(StateConflict):
                booking.reserve(self.conn, self.attempt_id, self.student_id, a)
        self.assertIsNone(booking.current_reservation(self.conn, self.attempt_id))

    def test_reserve_returns_the_booking_made_in_the_same_transaction(self):
        a, b = self.make_slots(30)
        real = booking.current_reservation
        calls = []

        def spy(conn, attempt_id):
            calls.append(conn.in_transaction)
            return real(conn, attempt_id)

        with mock.patch.object(booking, "current_reservation", side_effect=spy):
            got = booking.reserve(self.conn, self.attempt_id, self.student_id, a)
        self.assertEqual(got.slot_id, a)
        self.assertTrue(calls and calls[-1])  # 返す予約は取引の中で読む

    def test_changes_are_written_to_the_audit_log(self):
        a, b = self.make_slots(30)
        booking.set_zoom_url(self.conn, a, self.prof_id, "https://zoom.us/j/9")
        booking.reserve(self.conn, self.attempt_id, self.student_id, a)
        booking.reserve(self.conn, self.attempt_id, self.student_id, b)
        booking.cancel(self.conn, self.attempt_id, self.student_id)
        c = self.make_slots(15, start=future_jst(6))[0]
        booking.delete_slot(self.conn, c, self.prof_id)
        actions = [r[0] for r in self.conn.execute(
            "SELECT action FROM audit_events WHERE action LIKE 'booking.%' ORDER BY rowid")]
        self.assertEqual(actions.count("booking.slot_created"), 3)
        self.assertEqual(actions.count("booking.slot_link_changed"), 1)
        self.assertEqual(actions.count("booking.reserved"), 2)
        self.assertEqual(actions.count("booking.reservation_released"), 2)  # 付け替えと取消
        self.assertEqual(actions.count("booking.slot_deleted"), 1)

    def test_audit_log_does_not_keep_the_zoom_url(self):
        secret = "https://zoom.us/j/123?pwd=SECRETPASS"
        a, _b = self.make_slots(30, zoom_url=secret)
        booking.set_zoom_url(self.conn, a, self.prof_id, "https://zoom.us/j/9?pwd=OTHERSECRET")
        booking.set_zoom_url(self.conn, a, self.prof_id, "https://zoom.us/j/9?pwd=OTHERSECRET")
        rows = [(r["action"], r["payload_json"]) for r in self.conn.execute(
            "SELECT action, payload_json FROM audit_events WHERE action LIKE 'booking.slot_%' ORDER BY rowid")]
        self.assertTrue(rows)
        for _action, payload in rows:
            for leaked in ("SECRETPASS", "OTHERSECRET", "zoom.us"):
                self.assertNotIn(leaked, payload)
        changes = [json.loads(p) for a_, p in rows if a_ == "booking.slot_link_changed"]
        self.assertEqual([c["changed"] for c in changes], [True, False])
        self.assertTrue(all(c["has_zoom_url"] and c["had_zoom_url"] for c in changes))

    def test_rolled_back_change_leaves_no_audit_row(self):
        a, _ = self.make_slots(30)
        uid2, aid2 = self.second_attempt()
        booking.reserve(self.conn, self.attempt_id, self.student_id, a)
        before = self.conn.execute("SELECT COUNT(*) FROM audit_events WHERE action LIKE 'booking.%'").fetchone()[0]
        with self.assertRaises(StateConflict):
            booking.reserve(self.conn, aid2, uid2, a)
        after = self.conn.execute("SELECT COUNT(*) FROM audit_events WHERE action LIKE 'booking.%'").fetchone()[0]
        self.assertEqual(before, after)


class PagesTest(BookingBase):
    def switch(self, role: str) -> None:
        self.client.get(f"/demo/switch?role={role}")

    def create_via_http(self, **over) -> None:
        s = future_jst()
        fields = {"course_id": self.course_id, "format": "interview", "range_start": local_text(s),
                  "range_end": local_text(s + dt.timedelta(minutes=30)), "slot_minutes": "15", "break_minutes": "0",
                  "zoom_url": ZOOM}
        fields.update(over)
        self.switch("professor")
        return form_post(self.client, "/ui/schedule/slots", fields)

    def test_professor_creates_slots_and_sees_schedule(self):
        r = self.create_via_http()
        self.assertEqual(r.status, 303, r.text)
        self.switch("professor")
        page = self.client.get("/ui/schedule")
        self.assertEqual(page.status, 200)
        self.assertEqual(page.text.count("Interview"), 3)  # 表 2 行 + 作成フォームの選択肢 1 つ
        self.assertIn("JST", page.text)
        self.assertNotIn("Oral exams", page.text)
        self.assertIn(ZOOM.replace("&", "&amp;"), page.text)

    def test_no_delete_button_for_a_slot_whose_booking_was_cancelled(self):
        self.create_via_http()
        slot_id = self.conn.execute("SELECT slot_id FROM booking_slots ORDER BY starts_at_utc").fetchone()[0]
        booking.reserve(self.conn, self.attempt_id, self.student_id, slot_id)
        booking.cancel(self.conn, self.attempt_id, self.student_id)
        self.switch("professor")
        page = self.client.get("/ui/schedule").text
        self.assertNotIn(f"/ui/schedule/slots/{slot_id}/delete", page)
        other = self.conn.execute("SELECT slot_id FROM booking_slots WHERE slot_id<>?", (slot_id,)).fetchone()[0]
        self.assertIn(f"/ui/schedule/slots/{other}/delete", page)

    def test_create_form_labels_point_at_real_ids(self):
        self.switch("professor")
        page = self.client.get("/ui/schedule").text
        for fid in ("booking-format", "booking-start", "booking-end", "booking-length", "booking-break", "booking-zoom"):
            self.assertIn(f'for="{fid}"', page)
            self.assertIn(f'id="{fid}"', page)

    def test_bad_zoom_link_is_rejected_on_the_page(self):
        r = self.create_via_http(zoom_url="https://evil.com/zoom.us")
        self.assertEqual(r.status, 422)
        self.assertIn("zoom.us", r.text)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM booking_slots").fetchone()[0], 0)

    def test_student_cannot_open_schedule_or_create(self):
        self.switch("student")
        self.assertEqual(self.client.get("/ui/schedule").status, 403)
        self.assertEqual(form_post(self.client, "/ui/schedule/slots", {"course_id": self.course_id}).status, 403)

    def open_booking(self, attempt_id: str | None = None) -> None:
        """予約は ORAL_PENDING から。テストの Attempt（DRAFT）をその状態にする。"""
        self.conn.execute("UPDATE attempts SET state='ORAL_PENDING' WHERE attempt_id=?",
                          (attempt_id or self.attempt_id,))
        self.conn.commit()

    def test_booking_before_oral_pending_shows_not_yet_and_refuses_post(self):
        self.create_via_http()
        slot_id = self.conn.execute("SELECT slot_id FROM booking_slots ORDER BY starts_at_utc").fetchone()[0]
        self.switch("student")
        for state in ("DRAFT", "REVISING"):
            self.conn.execute("UPDATE attempts SET state=? WHERE attempt_id=?", (state, self.attempt_id))
            self.conn.commit()
            page = self.client.get(f"/ui/attempts/{self.attempt_id}/booking")
            self.assertEqual(page.status, 200)
            self.assertIn("Not yet", page.text)
            self.assertNotIn('name="slot_id"', page.text)
            r = form_post(self.client, f"/ui/attempts/{self.attempt_id}/booking", {"slot_id": slot_id})
            self.assertEqual(r.status, 409, r.text)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM booking_reservations").fetchone()[0], 0)

    def test_student_picks_then_professor_sees_name_and_grading_link(self):
        self.create_via_http()
        self.open_booking()
        self.switch("student")
        pick = self.client.get(f"/ui/attempts/{self.attempt_id}/booking")
        self.assertEqual(pick.status, 200)
        self.assertIn("Pick a time", pick.text)
        self.assertIn('name="slot_id"', pick.text)
        # 選ばずに押したら、ブラウザが止める（エラー画面へ飛ばさない）。
        self.assertRegex(pick.text, r'name="slot_id" value="[^"]+" required>')
        self.assertNotIn("zoom.us", pick.text)
        slot_id = self.conn.execute("SELECT slot_id FROM booking_slots ORDER BY starts_at_utc").fetchone()[0]
        r = form_post(self.client, f"/ui/attempts/{self.attempt_id}/booking", {"slot_id": slot_id})
        self.assertEqual(r.status, 303, r.text)
        self.assertIn("Your time", self.client.get(f"/ui/attempts/{self.attempt_id}/booking").text)
        self.switch("professor")
        page = self.client.get("/ui/schedule").text
        self.assertIn(f'/ui/attempts/{self.attempt_id}"', page)
        self.assertIn("Open grading", page)

    def test_double_booking_through_the_page_is_409(self):
        self.create_via_http()
        slot_id = self.conn.execute("SELECT slot_id FROM booking_slots ORDER BY starts_at_utc").fetchone()[0]
        uid2, aid2 = self.second_attempt()
        booking.reserve(self.conn, aid2, uid2, slot_id)
        self.open_booking()
        self.switch("student")
        acting = self.attempt_id
        r = form_post(self.client, f"/ui/attempts/{acting}/booking", {"slot_id": slot_id})
        self.assertEqual(r.status, 409)
        self.assertIn("Someone else", r.text)

    def test_day_page_hides_link_until_ten_minutes_before(self):
        self.create_via_http()
        slot_id, starts = self.conn.execute("SELECT slot_id, starts_at_utc FROM booking_slots ORDER BY starts_at_utc").fetchone()
        booking.reserve(self.conn, self.attempt_id, self.student_id, slot_id)
        self.switch("student")
        url = f"/ui/attempts/{self.attempt_id}/day"
        early = self.client.get(url).text
        self.assertIn("Show your work", early)
        self.assertIn("5 min", early)
        self.assertIn("Questions", early)
        self.assertNotIn("zoom.us", early)
        self.assertIn("disabled", early)
        start = booking.from_utc_text(starts)
        with mock.patch.object(booking, "utcnow", return_value=start - dt.timedelta(minutes=9)):
            near = self.client.get(url).text
        self.assertIn('href="https://us02web.zoom.us/j/123456789?pwd=abc"', near)
        self.assertIn("Join Zoom", near)
        with mock.patch.object(booking, "utcnow", return_value=start + dt.timedelta(hours=2)):
            late = self.client.get(url).text
        self.assertNotIn("zoom.us", late)

    def test_other_students_cannot_see_the_day_page(self):
        self.create_via_http()
        slot_id = self.conn.execute("SELECT slot_id FROM booking_slots").fetchone()[0]
        booking.reserve(self.conn, self.attempt_id, self.student_id, slot_id)
        outsider = self.login("student")
        for suffix in ("day", "booking"):
            self.assertEqual(outsider.get(f"/ui/attempts/{self.attempt_id}/{suffix}").status, 403)
        r = form_post(outsider, f"/ui/attempts/{self.attempt_id}/booking", {"slot_id": slot_id})
        self.assertEqual(r.status, 403)
        # 教授は Schedule で見る。学生の当日の画面は出さない
        self.switch("professor")
        self.assertEqual(self.client.get(f"/ui/attempts/{self.attempt_id}/day").status, 403)

    def test_no_reservation_still_lets_oral_be_recorded_page_open(self):
        """予約がなくても、教授の Attempt の画面（口頭の記録）は従来どおり開く。"""
        self.switch("professor")
        self.assertEqual(self.client.get(f"/ui/attempts/{self.attempt_id}").status, 200)
        self.switch("student")
        page = self.client.get(f"/ui/attempts/{self.attempt_id}/day").text
        self.assertIn("not picked a time", page)


if __name__ == "__main__":
    unittest.main()
