"""教授の閲覧・読了・分数の記録の画面（interfaces §9.16）。D2・D3、一覧の集計、学生への非表示、英語だけ。

記録は L5 の保存先（professor_views・professor_readings）に実際に入れ、画面を通して確かめる。
"""

from __future__ import annotations

import re

from l6_helpers import form_post

from prof.test_prof_screens import L5, V2Base

JAPANESE = re.compile(r"[぀-ヿ一-鿿]")


def _visible(html: str) -> str:
    html = re.sub(r"<(script|style)\b.*?</\1>", "", html, flags=re.S)
    return re.sub(r"<[^>]+>", " ", html)


def _readings_part(page: str) -> str:
    start = page.index("Reading record")
    return page[start:page.index("</section>", start)]


class ReadingsBase(V2Base):
    def review(self, user="p1"):
        r = self.get(user, "/ui/roster/a1")
        self.assertEqual(r.status, 200, r.text)
        return r.text

    def count(self, table):
        return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def hidden(self, page, name, index=0):
        return re.findall(rf'name="{name}" value="([^"]*)"', page)[index]

    def reading_post(self, fields, user="p1"):
        data = {"request_id": self.rid()}
        data.update(fields)
        return form_post(self.client(user), "/ui/roster/a1/reading", data)


class ReviewPanelTest(ReadingsBase):
    def test_opening_records_one_view_and_shows_the_panel(self):
        text = _visible(_readings_part(self.review()))
        self.assertEqual(self.count("professor_views"), 1)
        self.review()
        self.assertEqual(self.count("professor_views"), 1)
        for label in ("Reading record", "Opened by", "1 professor(s)", "Not marked as read", "Mark as read",
                      "Preparation (minutes)", "Oral exam (minutes)", "not used for points"):
            self.assertIn(label, text)

    def test_mark_as_read_waits_for_classification(self):
        page = self.review()
        self.assertNotIn('value="read"', page)
        self.assertIn("Available after the reading sample", page)
        r = self.reading_post({"kind": "read"})
        self.assertEqual(r.status, 409, r.text)
        self.assertEqual(self.count("professor_readings"), 0)

    def test_mark_as_read_after_classification_and_double_send(self):
        L5.add_day4_rows(self.conn, "a1")
        self.conn.commit()
        page = self.review()
        self.assertIn('value="read"', page)
        request_id = self.hidden(_readings_part(page), "request_id")
        data = {"request_id": request_id, "kind": "read"}
        for _ in range(2):
            r = form_post(self.client("p1"), "/ui/roster/a1/reading", data)
            self.assertEqual(r.status, 303, r.text)
        self.assertEqual(self.count("professor_readings"), 1)
        self.assertIn("You marked this as read.", self.review())

    def test_minutes_are_saved_and_shown(self):
        r = self.reading_post({"kind": "prep", "minutes": "25"})
        self.assertEqual(r.status, 303, r.text)
        self.assertEqual(self.reading_post({"kind": "oral", "minutes": "9"}).status, 303)
        part = self.review()
        self.assertIn("Your latest: 25", part)
        self.assertIn("Your latest: 9", part)

    def test_bad_minutes_are_422_in_english(self):
        for minutes in ("", "abc", "-1", "601", "1.5"):
            r = self.reading_post({"kind": "prep", "minutes": minutes})
            self.assertEqual(r.status, 422, (minutes, r.text))
            self.assertIn("Minutes must be a whole number from 0 to 600", r.text)
        self.assertEqual(self.count("professor_readings"), 0)

    def test_d2_and_d3_show_na_when_data_is_missing(self):
        text = _visible(_readings_part(self.review()))
        self.assertIn("Release to first view", text)
        self.assertIn("First view to revision submitted", text)
        self.assertIn("Fixed P2P passed in P1 and still passing in P2", text)
        self.assertIn("N/A", text)
        self.assertNotIn("Extended", text)

    def test_extension_mark(self):
        self.conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('s2','Two','student','demo')")
        self.conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','s2','student')")
        self.conn.execute(
            "INSERT INTO attempts(attempt_id, course_id, exam_version_id, student_id, state, revision, accommodation_json)"
            " VALUES ('a2','c1','ev1','s2','FROZEN',2,'{\"extra\": 1}')")
        r = self.get("p1", "/ui/roster/a2")
        self.assertEqual(r.status, 200, r.text)
        self.assertIn("Extended", _visible(_readings_part(r.text)))
        self.assertNotIn("extra", _readings_part(r.text))

    def add_infra_run(self, purpose, phase):
        self.conn.execute(
            "INSERT INTO runs(run_id, exam_version_id, attempt_id, purpose, phase, status, result_json, created_at_utc)"
            " VALUES (?,'ev1','a1',?,?,'infra_error','{}','2026-12-23T00:00:00Z')", (self.rid(), purpose, phase))
        self.conn.commit()

    def test_system_failure_mark_is_separate_from_extension(self):
        self.add_infra_run("p2_contract", "P1")
        self.assertNotIn("System failure", _visible(_readings_part(self.review())))
        self.add_infra_run("p1_contract", "P1")
        text = _visible(_readings_part(self.review()))
        self.assertIn("System failure", text)
        self.assertNotIn("Extended", text)
        self.assertNotIn("System failure", self.get("s1", "/ui/attempts/a1").text)

    def test_read_with_minutes_is_422(self):
        L5.add_day4_rows(self.conn, "a1")
        self.conn.commit()
        r = self.reading_post({"kind": "read", "minutes": "5"})
        self.assertEqual(r.status, 422, r.text)
        self.assertIn("A read record has no minutes", r.text)
        self.assertEqual(self.count("professor_readings"), 0)

    def test_huge_minutes_are_422_not_500(self):
        for minutes in ("9" * 5000, "0" * 5000 + "601"):
            r = self.reading_post({"kind": "prep", "minutes": minutes})
            self.assertEqual(r.status, 422, r.text[:200])
        self.assertEqual(self.count("professor_readings"), 0)

    def test_long_digit_strings_are_422_even_with_leading_zeros(self):
        for minutes in ("0005", "0000", "0" * 5000):
            r = self.reading_post({"kind": "prep", "minutes": minutes})
            self.assertEqual(r.status, 422, (minutes[:10], r.text[:200]))
        self.assertEqual(self.count("professor_readings"), 0)

    def test_duplicated_fields_are_422(self):
        L5.add_day4_rows(self.conn, "a1")
        self.conn.commit()
        cases = (
            [("kind", "read"), ("minutes", ""), ("minutes", "5")],
            [("kind", "prep"), ("minutes", "5"), ("minutes", "6")],
            [("kind", "prep"), ("kind", "read"), ("minutes", "5")],
        )
        for fields in cases:
            with self.subTest(fields):
                r = form_post(self.client("p1"), "/ui/roster/a1/reading", [("request_id", self.rid())] + fields)
                self.assertEqual(r.status, 422, r.text[:200])
                self.assertIn("The same field was sent more than once", r.text)
        self.assertEqual(self.count("professor_readings"), 0)

    def test_recording_failure_still_returns_200(self):
        self.conn.execute("DROP TABLE professor_views")
        r = self.get("p1", "/ui/roster/a1")
        self.assertEqual(r.status, 200, r.text)
        self.assertIn("Student One", r.text)

    def test_text_is_english_only(self):
        L5.add_day4_rows(self.conn, "a1")
        self.conn.commit()
        self.assertIsNone(JAPANESE.search(_visible(_readings_part(self.review()))))
        self.reading_post({"kind": "prep", "minutes": "x"})
        err = self.reading_post({"kind": "read", "request_id": self.rid()})
        self.assertIsNone(JAPANESE.search(_visible(err.text)))


class RosterSummaryTest(ReadingsBase):
    def test_roster_shows_the_summary_per_exam_version(self):
        L5.add_day4_rows(self.conn, "a1")
        self.conn.commit()
        self.review()
        self.reading_post({"kind": "read"})
        self.reading_post({"kind": "prep", "minutes": "30"})
        text = _visible(self.get("p1", "/ui/roster").text)
        for label in ("Reading record of this exam", "All attempts", "Flag list", "Pool", "Excluded", "Not classified",
                      "Valid part-change values", "Unique views", "Preparation minutes", "30 min over 1 attempt(s)"):
            self.assertIn(label, text)
        self.assertIsNone(JAPANESE.search(text.split("Reading record of this exam", 1)[1]))


class StudentHiddenTest(ReadingsBase):
    def test_student_screens_and_apis_show_nothing(self):
        self.review()
        L5.add_day4_rows(self.conn, "a1")
        self.reading_post({"kind": "prep", "minutes": "30"})
        for path in ("/ui/attempts/a1", "/ui", "/attempts/a1"):
            r = self.get("s1", path)
            for word in ("Reading record", "Mark as read", "professor_views", "professor_readings", "prep_minutes",
                         "Opened by"):
                self.assertNotIn(word, r.text, (path, word))

    def test_student_cannot_open_review_or_record(self):
        self.assertEqual(self.get("s1", "/ui/roster/a1").status, 403)
        self.assertEqual(self.reading_post({"kind": "prep", "minutes": "5"}, user="s1").status, 403)
        self.assertEqual(self.count("professor_views"), 0)
        self.assertEqual(self.count("professor_readings"), 0)
