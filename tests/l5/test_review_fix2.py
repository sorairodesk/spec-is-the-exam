"""PR #64 の自動レビューの指摘（interfaces §9.15）の回帰テスト。

- 再計算の要求：要求 ID と版を、成績・通知を書く前に確保する（並行した別の要求は 409 で何も書かない。
  確保したあとに止まった要求は、同じ要求 ID の再送で再開し、二重に書かない）。別の DB 接続で確かめる。
- finalize_blockers の amendment_pending：未完了の改訂がある間は FINAL だけを止める（READY は止めない）。
- 改訂の通知の M5：新旧とも同じ配点を適用した点。
- 配点の PUT：冪等の判定は、正規化する前の本文。
"""

import json
from fractions import Fraction as F
from unittest import mock

from n1.contracts import IdempotencyConflict, RevisionConflict, StateConflict
from n1.core import db, manifest
from n1.core.db import utc_now
from n1.grading import amend, grade, points as points_mod
from n1.grading.amend_targets import pending_amendments

from l5_helpers import (
    GRADING,
    L5_ITEMS,
    L5_PREFIXES,
    M9,
    REPO_ROOT,
    RULES,
    RUNNER,
    TempDirTest,
    add_frozen_attempt,
    head_commit,
    setup_oral_pending,
    stub_machine_inputs,
)
from test_amend import BODY, AmendBase, jst_now
from test_m8_m9 import FAR
from test_review_regressions import V2RoutesBase
from test_v2_e2e import _entries
from test_points_v2 import V2_POINTS

REVERT = {**BODY, "new_acceptance": {"change_keys": ["R3", "A2"], "keep_keys": ["A8", "A9"]},
          "reason": "A3 の別解は誤りだった"}


class RecalcClaimTest(AmendBase):
    """指摘1：副作用を書く前に、要求 ID と版を原子的に確保する。"""

    def setUp(self):
        super().setUp()
        self.fill("a1")
        self.ready_of("a1")
        resp, _ = self.approve()
        self.aid = resp["amendment"]["amendment_id"]
        self.other = db.connect(self.tmp / "t.db")           # 別の DB 接続（並行した別の要求）
        self.addCleanup(self.other.close)

    def request(self, conn, rid, count):
        return amend.recalc_request(conn, self.aid, None, actor_id="p1", request_id=rid, expected_count=count,
                                    machine_inputs=stub_machine_inputs)

    def written(self):
        return {"grades": self.count("grades"), "m8": self.count("m8_results"),
                "audit": self.count("audit_events"), "idem": self.count("idempotency")}

    def test_concurrent_other_request_id_gets_409_and_writes_nothing(self):
        real, seen = amend.recalc, {}

        def first_request_in_flight(*args, **kwargs):
            if "b" not in seen:                         # 要求 A の再計算の最中に、別の接続から要求 B
                before = self.written()
                with self.assertRaises(RevisionConflict):
                    self.request(self.other, "req-B", 0)
                seen["b"] = (before, self.written())
            return real(*args, **kwargs)

        with mock.patch.object(amend, "recalc", side_effect=first_request_in_flight):
            out, replayed = self.request(self.conn, "req-A", 0)
        self.assertFalse(replayed)
        self.assertEqual(seen["b"][0], seen["b"][1])
        # 成績の行も通知も1回だけ（A の分）
        self.assertEqual(self.count("grades", "amendment_id=?", (self.aid,)), 1)
        self.assertEqual(self.count("audit_events", "action=? AND target='a1'", (amend.NOTICE_ACTION,)), 1)
        self.assertEqual(amend.recalc_request_count(self.conn, self.aid), 1)
        self.assertTrue(out["complete"])

    def test_two_requests_same_version_only_one_is_taken(self):
        self.request(self.conn, "req-A", 0)
        with self.assertRaises(RevisionConflict):
            self.request(self.other, "req-B", 0)
        # 同じ要求 ID の再送は版より先に返る
        again, replayed = self.request(self.other, "req-A", 0)
        self.assertTrue(replayed)
        self.assertEqual(again["amendment_id"], self.aid)

    def test_stopped_request_resumes_with_same_id_without_double_writes(self):
        real = amend.recalc

        def crash_after_recalc(*args, **kwargs):
            real(*args, **kwargs)                        # 答案の成績・通知・冪等の行は書けた
            raise RuntimeError("応答を保存する前に落ちた")

        with mock.patch.object(amend, "recalc", side_effect=crash_after_recalc):
            with self.assertRaises(RuntimeError):
                self.request(self.conn, "req-A", 0)
        done = self.written()
        self.assertEqual(self.count("recalc_claims", "request_id='req-A'"), 1)
        self.assertEqual(amend.recalc_request_count(self.conn, self.aid), 1)
        self.assertEqual(amend.get_amendment(self.conn, self.aid)["recalc_requests"], 1)
        # 別の要求 ID は古い版では取れない
        with self.assertRaises(RevisionConflict):
            self.request(self.other, "req-B", 0)
        # 同じ要求 ID の再送で再開できる。成績・通知は増えない
        out, replayed = self.request(self.conn, "req-A", 0)
        self.assertFalse(replayed)
        self.assertTrue(out["results"][0]["replayed"])
        self.assertEqual(self.count("grades", "amendment_id=?", (self.aid,)), 1)
        self.assertEqual(self.count("audit_events", "action=? AND target='a1'", (amend.NOTICE_ACTION,)), 1)
        self.assertEqual(self.count("grades"), done["grades"])
        self.assertEqual(amend.recalc_request_count(self.conn, self.aid), 1)
        _, replayed = self.request(self.conn, "req-A", 0)
        self.assertTrue(replayed)

    def test_same_request_id_other_actor_or_body_is_rejected_while_claimed(self):
        real = amend.recalc

        def crash(*args, **kwargs):
            raise RuntimeError("落ちた")

        with mock.patch.object(amend, "recalc", side_effect=crash):
            with self.assertRaises(RuntimeError):
                self.request(self.conn, "req-A", 0)
        with self.assertRaises(IdempotencyConflict):
            amend.recalc_request(self.conn, self.aid, {"x": 1}, actor_id="p1", request_id="req-A", expected_count=0,
                                 machine_inputs=stub_machine_inputs)
        self.assertEqual(real, amend.recalc)


class AmendmentPendingTest(AmendBase):
    """指摘3：未完了の改訂がある間は FINAL にできない。READY は止めない。FINAL のあとの再計算は今までどおり。"""

    def blockers(self):
        state = grade.current_grade(self.conn, "a1", machine_inputs=stub_machine_inputs)
        return grade.finalize_blockers(self.conn, "a1", state)

    def test_ready_attempt_cannot_finalize_until_recalc(self):
        self.fill("a1")
        self.ready_of("a1")
        self.batch(jst_now(), now=FAR)
        self.assertEqual(self.blockers(), [])
        a, _ = self.approve()
        self.assertIn(grade.BLOCKER_AMENDMENT_PENDING, self.blockers())
        with self.assertRaises(StateConflict):
            self.final_of("a1")
        view = grade.finalize_blockers  # 名前が口になる
        self.assertEqual(view.__name__, "finalize_blockers")
        self.recalc(a["amendment"]["amendment_id"])
        self.assertNotIn(grade.BLOCKER_AMENDMENT_PENDING, self.blockers())
        self.final_of("a1")

    def test_later_amendment_applied_grade_is_not_rolled_back(self):
        self.fill("a1")
        self.ready_of("a1")
        self.batch(jst_now(), now=FAR)
        a, _ = self.approve()
        b, _ = self.approve(REVERT, rid="am-2", count=1)
        aid, bid = a["amendment"]["amendment_id"], b["amendment"]["amendment_id"]
        self.assertEqual(pending_amendments(self.conn, "a1"), [aid, bid])
        with self.assertRaises(StateConflict):
            self.final_of("a1")                    # B まで適用した確定点を、A の再計算で巻き戻させない
        self.recalc(aid)
        self.assertEqual(pending_amendments(self.conn, "a1"), [bid])
        self.assertIn(grade.BLOCKER_AMENDMENT_PENDING, self.blockers())
        self.recalc(bid)
        self.assertEqual(pending_amendments(self.conn, "a1"), [])
        self.final_of("a1")

    def test_ready_is_not_blocked_by_pending_amendment(self):
        self.fill("a1")                            # ORAL_PENDING の答案が対象（action=live）
        a, _ = self.approve()
        self.assertEqual(pending_amendments(self.conn, "a1"), [a["amendment"]["amendment_id"]])
        resp, _ = self.ready_of("a1")              # READY へは進める
        self.assertIn("grade_id", resp)
        self.batch(jst_now(), now=FAR)
        self.assertIn(grade.BLOCKER_AMENDMENT_PENDING, self.blockers())
        self.recalc(a["amendment"]["amendment_id"])
        self.final_of("a1")

    def test_amendment_approved_after_final_still_recalcs(self):
        self.fill("a1")
        self.ready_of("a1")
        self.batch(jst_now(), now=FAR)
        self.final_of("a1")
        a, _ = self.approve()
        self.assertEqual(pending_amendments(self.conn, "a1"), [a["amendment"]["amendment_id"]])
        out = self.recalc(a["amendment"]["amendment_id"])
        self.assertTrue(out["complete"])
        self.assertEqual(out["results"][0]["action"], amend.ACTION_FINAL)
        self.assertEqual(pending_amendments(self.conn, "a1"), [])


class NoticePointsTest(TempDirTest):
    """指摘2：通知の M5 の新旧は、同じ配点を適用した点（v2・change を 15 点から 30 点にした試験）。"""

    def setUp(self):
        super().setUp()
        self.conn = db.connect(self.tmp / "t.db")
        self.addCleanup(self.conn.close)
        c = self.conn
        c.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('p1','教授','professor','demo')")
        c.execute("INSERT INTO courses(course_id, title, class_size_frozen) VALUES ('c1','C',1)")
        c.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','p1','professor')")
        c.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('s1','s1','student','demo')")
        c.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','s1','student')")
        body = manifest.build(entries=_entries(), rules=RULES, m9=M9, grading=GRADING, runner=RUNNER)
        manifest.register(c, exam_version_id="ev1", course_id="c1", manifest=body, selected_card="C2")
        manifest.approve(c, "ev1", "p1", resolver=manifest.GitResolver(REPO_ROOT, head_commit()),
                         required_items=L5_ITEMS, required_prefixes=L5_PREFIXES)
        add_frozen_attempt(c, "a1", "s1")
        setup_oral_pending(c, "a1", "s1")
        # change 15 → 30、behavior 20 → 5（合計 100）。公開前の保存は API が確かめるので、行を直接足す
        points = dict(V2_POINTS, change=30, behavior=5)
        c.execute("INSERT INTO exam_points(exam_version_id, seq, points_json, updated_by, updated_at) VALUES (?,?,?,?,?)",
                  ("ev1", 1, json.dumps(points, sort_keys=True), "p1", utc_now()))

    def test_m5_old_and_new_use_the_same_points(self):
        plan = amend.plan(self.conn, "ev1", BODY, actor_id="p1")
        resp, _ = amend.amend(self.conn, "ev1", {**BODY, "plan_sha": plan["plan_sha"]}, actor_id="p1",
                              request_id="am-1", expected_count=0)
        aid = resp["amendment"]["amendment_id"]
        out = amend.recalc(self.conn, aid, actor_id="p1", machine_inputs=stub_machine_inputs)
        r = out["results"][0]
        old, new = F(r["m5_old"]["num"], r["m5_old"]["den"]), F(r["m5_new"]["num"], r["m5_new"]["den"])
        # 素点は 10 → 25/3（減点）。change の配点は 2 倍なので 20 → 50/3
        self.assertEqual((old, new), (F(20), F(50, 3)))
        self.assertTrue(r["m5_changed"])
        n = amend.notices(self.conn, "a1", for_student=False)[0]
        self.assertEqual((n["m5_old"], n["m5_new"]), ({"num": 20, "den": 1}, {"num": 50, "den": 3}))
        self.assertLess(new, old)                    # 減点が増点に見えない


class PointsBodyReplayTest(V2RoutesBase):
    """指摘4：配点 PUT の冪等は、正規化する前の本文で判定する。"""

    PATH = "/exam-versions/ev1/points"

    def test_wrapped_and_bare_body_are_different_bodies(self):
        bare = dict(V2_POINTS, behavior=30, spec=5)
        first = self.mut("p1", "put", self.PATH, bare, "pr1", 0)
        self.assertEqual(first.status, 200, first.text)
        wrapped = self.mut("p1", "put", self.PATH, {"points": bare}, "pr1", 0)
        self.assertEqual(wrapped.status, 409, wrapped.text)
        again = self.mut("p1", "put", self.PATH, bare, "pr1", 0)
        self.assertEqual((again.status, again.header("Idempotent-Replay")), (200, "true"))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM exam_points").fetchone()[0], 1)

    def test_wrapped_first_then_bare_is_409(self):
        bare = dict(V2_POINTS, behavior=30, spec=5)
        self.assertEqual(self.mut("p1", "put", self.PATH, {"points": bare}, "pr2", 0).status, 200)
        self.assertEqual(self.mut("p1", "put", self.PATH, bare, "pr2", 0).status, 409)
        self.assertEqual(points_mod.version_count(self.conn, "ev1"), 1)
