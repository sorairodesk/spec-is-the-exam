"""M8 の2指標の表示（interfaces §9.12）。1人分の画面と、一覧の source 別の参考集計。

L5 の保存先（grades・m8_results）に実際の行を入れ、review_view と cohort_summary を通して確かめる。
学生の画面には M8 を出さない。
"""

from __future__ import annotations

import json
import re
from fractions import Fraction as F

from n1.api.ui import prof_data
from n1.grading import m8

from prof.test_prof_screens import V2Base

LABELS = ("Format vs. prediction gap", "Part change")


def _visible(html: str) -> str:
    html = re.sub(r"<(script|style)\b.*?</\1>", "", html, flags=re.S)
    return re.sub(r"<[^>]+>", " ", html)


def _m8_part(page: str) -> str:
    """M8 の枠の見える文字だけ（ほかの枠には学生の入力した日本語が出ることがある）。"""
    start = page.index("Diagnostics")
    return _visible(page[start:page.index("</section>", start)])


def _metric(points, status):
    if points is None:
        return {"na": "P1 凍結時の形式率を観測できない（適用規則が0件か記録がない）"}
    return {"value": m8._value(F(points)), "status": status}


class M8Base(V2Base):
    grade_n = 0

    def add_m8(self, attempt_id="a1", *, source="student_revision", reason=None, gap=(F(20), m8.FLAG),
               delta=(F(-45), m8.FLAG)):
        M8Base.grade_n += 1
        grade_id = f"g-m8-{M8Base.grade_n}"
        self.conn.execute(
            "INSERT INTO grades(grade_id, attempt_id, evidence_key_json, components_json, state) VALUES (?,?,?,?,?)",
            (grade_id, attempt_id, "{}", "{}", "ready"))
        gap_json = _metric(*gap) if gap else _metric(None, None)
        delta_json = _metric(*delta) if delta else _metric(None, None)
        self.conn.execute(
            "INSERT INTO m8_results(attempt_id, grade_id, format_gap_json, delta_json, source, fallback_reason)"
            " VALUES (?,?,?,?,?,?)",
            (attempt_id, grade_id, json.dumps(gap_json), json.dumps(delta_json), source, reason))
        self.conn.commit()

    def review_page(self) -> str:
        r = self.get("p1", "/ui/roster/a1")
        self.assertEqual(r.status, 200, r.text)
        return r.text


class ReviewM8Test(M8Base):
    def test_before_ready_says_not_available_yet(self):
        text = _visible(self.review_page())
        for label in LABELS:
            self.assertIn(label, text)
        self.assertIn("Not available until the grade is ready", text)
        self.assertNotIn("[reference]", text)

    def test_student_revision_shows_both_values_without_reference_tag(self):
        self.add_m8(gap=(F(25, 2), m8.OK), delta=(F(7), m8.GROWTH))
        text = _visible(self.review_page())
        self.assertIn("12.50", text)
        self.assertIn("7.00", text)
        self.assertIn("Growth noted", text)
        self.assertNotIn("[reference]", text)

    def test_reference_source_tags_both_values_and_lists_reason_in_english_and_internal_value(self):
        self.add_m8(source="reference", reason="p2_contract_fail")
        page = self.review_page()
        text = _m8_part(page)
        self.assertEqual(text.count("[reference]"), 2)
        self.assertIn("20.00", text)
        self.assertIn("-45.00", text)
        self.assertIn("p2_contract_fail", text)
        self.assertRegex(text, r"(?i)contract")
        self.assertIn("Check", text)
        self.assertNotRegex(text, r"[぀-ヿ一-鿿]")

    def _metric_rows(self) -> dict[str, str]:
        """診断の枠の行を、見出し（指標名）ごとの見える文字にする。"""
        page = self.review_page()
        start = page.index("Diagnostics")
        part = page[start:page.index("</section>", start)]
        rows = {}
        for th, td in re.findall(r"<tr><th>(.*?)</th><td>(.*?)</td></tr>", part, flags=re.S):
            rows[th] = _visible(td)
        return rows

    def test_reference_reason_is_on_each_metric_row_with_a_value(self):
        self.add_m8(source="reference", reason="p2_contract_fail")
        rows = self._metric_rows()
        for label in ("Format vs. prediction gap", "Part change"):
            cell = rows[label]
            self.assertIn("[reference]", cell, label)
            self.assertIn("p2_contract_fail", cell, label)
            self.assertRegex(cell, r"(?i)contract", label)
        self.assertNotIn("Why the reference pair was used", _m8_part(self.review_page()))

    def test_reference_reason_is_on_the_na_row_too_and_the_na_reason_stays(self):
        self.add_m8(source="reference", reason="ast_unmatched", gap=None, delta=(F(3), m8.OK))
        rows = self._metric_rows()
        na_cell = rows["Format vs. prediction gap"]
        self.assertIn("N/A", na_cell)
        self.assertIn("[reference]", na_cell)
        self.assertIn("ast_unmatched", na_cell)
        self.assertIn("No format rate was recorded", na_cell)
        value_cell = rows["Part change"]
        self.assertIn("3.00", value_cell)
        self.assertIn("[reference]", value_cell)
        self.assertIn("ast_unmatched", value_cell)

    def test_student_revision_rows_have_no_reason(self):
        self.add_m8(gap=None, delta=(F(3), m8.OK))
        for cell in self._metric_rows().values():
            self.assertNotIn("[reference]", cell)
        self.assertNotIn("Why the reference pair was used", _m8_part(self.review_page()))

    def _reason_case(self, reason):
        self.add_m8(source="reference", reason=reason)
        text = _m8_part(self.review_page())
        self.assertIn(reason, text)
        self.assertNotRegex(text, r"[぀-ヿ一-鿿]")
        self.assertNotIn("Other reason", text)

    def test_ast_unmatched_has_an_english_sentence(self):
        self._reason_case("ast_unmatched")

    def test_witness_fail_has_an_english_sentence(self):
        self._reason_case("witness_fail")

    def test_na_is_shown_with_a_reason_and_never_as_zero(self):
        self.add_m8(gap=None, delta=(F(3), m8.OK))
        text = _m8_part(self.review_page())
        self.assertIn("N/A", text)
        self.assertIn("No format rate was recorded", text)
        self.assertNotRegex(text, r"Format vs\. prediction gap\s*0(\.00)?\s")
        self.assertNotRegex(text, r"[぀-ヿ一-鿿]")

    def test_shows_student_p2_sha_and_says_original_is_not_recorded(self):
        self.add_m8()
        text = _visible(self.review_page())
        p2 = self.conn.execute("SELECT spec_sha, code_sha, student_test_sha FROM snapshots"
                               " WHERE attempt_id='a1' AND phase='P2'").fetchone()
        for sha in (p2["spec_sha"], p2["code_sha"], p2["student_test_sha"]):
            self.assertIn(sha, text)
        self.assertIn("Quiz original SHA", text)
        self.assertIn("Not recorded", text)

    def test_values_are_html_escaped(self):
        self.add_m8(source="reference", reason="<script>alert(1)</script>")
        page = self.review_page()
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_student_screens_never_show_m8(self):
        self.add_m8(source="reference", reason="p2_contract_fail")
        for path in ("/ui", "/ui/attempts/a1", "/ui/s/a1"):
            text = _visible(self.get("s1", path).text)
            for needle in LABELS + ("[reference]", "p2_contract_fail", "M8"):
                self.assertNotIn(needle, text, f"{path}: {needle}")
        self.assertEqual(self.get("s1", "/ui/roster/a1").status, 403)


class EvidenceTest(M8Base):
    def test_original_sha_comes_from_the_original_run_of_the_quiz(self):
        c = self.conn
        c.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('s2','Two','student','demo')")
        c.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','s2','student')")
        c.execute("INSERT INTO attempts(attempt_id, course_id, exam_version_id, student_id, state, revision)"
                  " VALUES ('a2','c1','ev1','s2','READY',1)")
        c.execute("INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, code_sha, student_test_sha, git_ref)"
                  " VALUES ('p2-a2','a2','P2','s'||hex(zeroblob(2)),'c'||hex(zeroblob(2)),'t'||hex(zeroblob(2)),'r')")
        c.execute("INSERT INTO runs(run_id, exam_version_id, attempt_id, snapshot_id, purpose, status, result_json)"
                  " VALUES ('run-orig','ev1','a2','p2-a2','mutation','ok',?)",
                  (json.dumps({"code_sha256": {"library_submission.py": "ab" * 32}}),))
        c.execute("INSERT INTO quizzes(quiz_id, attempt_id, p2_snapshot_id, slot, source, fallback_reason, original_run_id,"
                  " problem_json) VALUES ('q-a2',?,?,1,'reference','ast_unmatched','run-orig','{}')", ("a2", "p2-a2"))
        c.commit()
        evidence = prof_data.m8_evidence(c, "a2")
        self.assertEqual(evidence["original"], [("library_submission.py", "ab" * 32)])
        self.assertEqual(evidence["p2"]["code_sha"], "c" + "00" * 2)

    def test_missing_rows_give_none_not_an_error(self):
        evidence = prof_data.m8_evidence(self.conn, "no-such-attempt")
        self.assertIsNone(evidence["p2"])
        self.assertIsNone(evidence["original"])


class RosterSummaryTest(M8Base):
    def add_attempt_with_m8(self, n, **kw):
        c = self.conn
        sid = f"x{n}"
        c.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES (?,?, 'student','demo')", (sid, sid))
        c.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1',?, 'student')", (sid,))
        c.execute("INSERT INTO attempts(attempt_id, course_id, exam_version_id, student_id, state, revision)"
                  " VALUES (?, 'c1','ev1',?,'READY',1)", (f"ax{n}", sid))
        self.add_m8(f"ax{n}", **kw)

    def test_no_data_shows_dashes_and_zero_n(self):
        text = _visible(self.get("p1", "/ui/roster").text)
        self.assertIn("Reference medians", text)
        self.assertNotRegex(text, r"\b0\.00\b")
        self.assertIn("—", text)

    def test_per_source_per_metric_median_and_n_without_mixing(self):
        self.add_attempt_with_m8(1, gap=(F(10), m8.OK), delta=(F(2), m8.OK))
        self.add_attempt_with_m8(2, gap=(F(30), m8.OK), delta=None)
        self.add_attempt_with_m8(3, source="reference", reason="ast_unmatched", gap=(F(7), m8.OK), delta=(F(-4), m8.OK))
        page = self.get("p1", "/ui/roster").text
        text = _visible(page)
        self.assertIn("Student revision", text)
        self.assertIn("Reference", text)
        # student_revision: gap の中央値 20.00（n=2）、delta は 2.00（n=1。N/A は数えない）
        rows = re.findall(r'<tr class="m8-row"[^>]*data-source="([a-z_]+)" data-metric="([a-z_]+)" data-n="(\d+)"'
                          r' data-median="([^"]*)"', page)
        self.assertIn(("student_revision", "format_gap", "2", "20.00"), rows)
        self.assertIn(("student_revision", "delta", "1", "2.00"), rows)
        self.assertIn(("reference", "format_gap", "1", "7.00"), rows)
        self.assertIn(("reference", "delta", "1", "-4.00"), rows)
        self.assertEqual(len(rows), 4)
        # 混ぜた値と順位は出さない
        self.assertNotRegex(text, r"(?i)\boverall\b|\brank\b|\branking\b|\bpercentile")

    def test_n_zero_median_is_a_dash(self):
        self.add_attempt_with_m8(1, gap=None, delta=None)
        page = self.get("p1", "/ui/roster").text
        rows = re.findall(r'data-source="student_revision" data-metric="format_gap" data-n="(\d+)" data-median="([^"]*)"', page)
        self.assertEqual(rows, [("0", "—")])

    def test_student_cannot_see_roster_summary(self):
        self.assertEqual(self.get("s1", "/ui/roster").status, 403)
