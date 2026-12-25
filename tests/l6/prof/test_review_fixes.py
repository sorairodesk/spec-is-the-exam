"""12/23 の自動レビューの指摘（#57・#51・#42・#47・#38）の回帰テスト。直す前は落ちる。"""

from __future__ import annotations

import json
import re
import unittest
from fractions import Fraction as F
from types import SimpleNamespace

from n1.api.ui import prof_data
from n1.core import manifest
from n1.grading import m8
from n1.web.pages import prof_review as page
from n1.web.pages import prof_points
from n1.web.pages.prof_reasons import reason_text
from n1.web import display_en

from prof.test_prof_screens import L5, InputsThroughScreensTest, V1ExamTest, V2Base
from prof.test_m8_view import M8Base, _metric


def _row_pairs(html: str) -> list[tuple[str, str]]:
    return [(a, no) for no, a in re.findall(
        r'<td class="c-no"[^>]*>(\d+)</td><td class="c-name"[^>]*><a class="row-anchor" href="/ui/roster/(\w+)"', html)]


class CrossCourseRosterTest(V1ExamTest):
    """#57 P0：他コースの教授は、他コースの試験版の一覧も M8 集計も見られない（p9 は別コース c9 の教授）。"""

    def add_m8(self, attempt_id="a1"):
        self.conn.execute(
            "INSERT INTO grades(grade_id, attempt_id, evidence_key_json, components_json, state) VALUES (?,?,?,?,?)",
            ("g-x-1", attempt_id, "{}", "{}", "ready"))
        self.conn.execute(
            "INSERT INTO m8_results(attempt_id, grade_id, format_gap_json, delta_json, source, fallback_reason)"
            " VALUES (?,?,?,?,?,?)",
            (attempt_id, "g-x-1", json.dumps(_metric(20, m8.FLAG)), json.dumps(_metric(-45, m8.FLAG)),
             "student_revision", None))
        self.conn.commit()

    def test_other_course_professor_gets_403_for_foreign_exam(self):
        self.add_m8()
        r = self.get("p9", "/ui/roster?exam=ev1")
        self.assertEqual(r.status, 403, r.text)
        self.assertNotIn("m8-row", r.text)
        self.assertNotIn("Reference medians", r.text)

    def test_unknown_exam_is_403_too(self):
        self.assertEqual(self.get("p1", "/ui/roster?exam=no-such").status, 403)

    def test_other_course_professor_without_exam_sees_nothing_of_ev1(self):
        self.add_m8()
        r = self.get("p9", "/ui/roster")
        self.assertEqual(r.status, 200, r.text)
        self.assertNotIn("m8-row", r.text)
        self.assertNotIn("ev1", r.text)
        self.assertNotIn("/ui/roster/a1", r.text)

    def test_other_screens_are_closed_to_other_course_professor(self):
        self.assertEqual(self.get("p9", "/ui/points/ev1").status, 403)
        self.assertEqual(self.get("p9", "/ui/roster/a1").status, 403)

    def test_own_exam_still_shows_summary_with_its_version(self):
        self.add_m8()
        r = self.get("p1", "/ui/roster?exam=ev1")
        self.assertEqual(r.status, 200, r.text)
        self.assertIn("C, version 1", r.text)
        self.assertIn('data-source="student_revision" data-metric="format_gap" data-n="1"', r.text)

    def test_without_exam_each_version_has_its_own_summary(self):
        body = manifest.build(entries=L5.asset_entries(), rules=L5.RULES, m9=L5.M9, grading=L5.GRADING, runner=L5.RUNNER)
        manifest.register(self.conn, exam_version_id="ev1b", course_id="c1", manifest=body, selected_card="C2")
        text = self.get("p1", "/ui/roster").text
        self.assertIn("C, version 1<", text)
        self.assertIn("C, version 2<", text)
        self.assertEqual(text.count('<table class="m8-summary">'), 2)


class V1M8Test(V1ExamTest):
    """#57 P1：v1 の試験の 1 人分の画面にも M8 の欄を出す。"""

    def test_v1_review_has_m8_panel_even_before_it_exists(self):
        text = self.get("p1", "/ui/roster/a1").text
        self.assertIn("Diagnostics", text)

    def test_v1_review_shows_saved_m8_values(self):
        self.conn.execute(
            "INSERT INTO grades(grade_id, attempt_id, evidence_key_json, components_json, state) VALUES (?,?,?,?,?)",
            ("g-v1-1", "a1", "{}", "{}", "ready"))
        self.conn.execute(
            "INSERT INTO m8_results(attempt_id, grade_id, format_gap_json, delta_json, source, fallback_reason)"
            " VALUES (?,?,?,?,?,?)",
            ("a1", "g-v1-1", json.dumps(_metric(20, m8.FLAG)), json.dumps(_metric(-45, m8.FLAG)), "reference",
             "ast_unmatched"))
        self.conn.commit()
        text = self.get("p1", "/ui/roster/a1").text
        self.assertIn("[reference]", text)
        self.assertIn("20.00", text)
        self.assertIn("ast_unmatched", text)


class RosterNumberTest(M8Base):
    """#42 P2：No. は並べ替えで振り直さない。"""

    def test_numbers_follow_the_student_not_the_position(self):
        c = self.conn
        c.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('x1','X One','student','demo')")
        c.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','x1','student')")
        c.execute("INSERT INTO attempts(attempt_id, course_id, exam_version_id, student_id, state, revision)"
                  " VALUES ('ax1','c1','ev1','x1','READY',1)")
        c.commit()
        asc = _row_pairs(self.get("p1", "/ui/roster?sort=no&dir=asc").text)
        desc = _row_pairs(self.get("p1", "/ui/roster?sort=no&dir=desc").text)
        self.assertEqual(asc, [("a1", "1"), ("ax1", "2")])
        self.assertEqual(desc, [("ax1", "2"), ("a1", "1")])


class FinalizeDecisionTest(unittest.TestCase):
    """#57 P1：Finalize の可否は L5 の finalize_blockers を優先し、なければ M9 の分類を確かめる。"""

    def test_blockers_win_and_are_shown(self):
        can, reasons = page.finalize_decision({"can_finalize": True, "finalize_blockers": ["m9_unclassified"]}, True)
        self.assertFalse(can)
        self.assertEqual(len(reasons), 1)
        self.assertIn("reading sample", reasons[0])

    def test_empty_blockers_win_over_local_m9_guess(self):
        self.assertEqual(page.finalize_decision({"can_finalize": True, "finalize_blockers": []}, False), (True, []))

    def test_unknown_blocker_code_is_shown_not_dropped(self):
        can, reasons = page.finalize_decision({"can_finalize": False, "finalize_blockers": ["x_new_code"]}, True)
        self.assertFalse(can)
        self.assertIn("x_new_code", reasons[0])

    def test_without_blockers_unclassified_m9_blocks(self):
        can, reasons = page.finalize_decision({"can_finalize": True}, False)
        self.assertFalse(can)
        self.assertTrue(reasons)

    def test_without_blockers_classified_or_unknown_follows_can_finalize(self):
        self.assertEqual(page.finalize_decision({"can_finalize": True}, True), (True, []))
        self.assertEqual(page.finalize_decision({"can_finalize": True}, None), (True, []))
        self.assertEqual(page.finalize_decision({"can_finalize": False}, True), (False, []))

    def test_button_is_disabled_with_reason_in_the_html(self):
        att = SimpleNamespace(attempt_id="a1", revision=7, state=SimpleNamespace(value="READY"))
        html = page.action_section(att, {"can_finalize": True, "missing": []}, "r1", False)
        self.assertRegex(html, r"<button[^>]*disabled>Finalize")
        self.assertIn("not in a reading sample", html)


class AmendmentAndM9ExcludedTest(unittest.TestCase):
    def test_amendment_pending_blocker_is_shown_in_english(self):
        can, reasons = page.finalize_decision({"can_finalize": True, "finalize_blockers": ["amendment_pending"]}, True)
        self.assertFalse(can)
        self.assertEqual(reasons, ["An answer-key amendment for this student is still being recalculated."])

    def test_m9_hint_points_above_not_below(self):
        from n1.web.strings import t
        self.assertNotIn("below", t("prof_blocker_m9_unclassified"))
        self.assertNotIn("below", t("prof_m9_needed"))

    def test_excluded_classification_does_not_count_as_classified(self):
        from n1.api.ui import prof_review as ui
        att = SimpleNamespace(attempt_id="a1", exam_version_id="ev", revision=1, state=SimpleNamespace(value="READY"))
        for category, expected in (("flag", True), ("sample_pool", True), ("excluded", False)):
            grading = SimpleNamespace(
                run_batch=None, batch_count=None, list_batches=lambda c, e: [],
                classification=lambda c, a, category=category: {"batch_id": "b", "category": category, "reason": "",
                                                                "cutoff_jst": "", "selected": False})
            _html, classified = ui._m9_section(None, SimpleNamespace(grading=grading), att, "r1")
            self.assertEqual(classified, expected, category)


class FinalizeThroughScreenTest(InputsThroughScreensTest):
    def test_ready_but_unclassified_finalize_is_disabled_on_the_page(self):
        self._score_everything_else()
        self.post("/ui/roster/a1/inputs", {"p2_revision.spec_revision": "5/2", "p2_turn_decision": "5"})
        for slot in (1, 2):
            self.post(f"/ui/roster/a1/quizzes/quiz-a1-{slot}/q4", {"q4_a": "1", "q4_b": "1/2"})
        self.post("/ui/roster/a1/ready", {})
        text = self.get("p1", "/ui/roster/a1").text
        self.assertRegex(text, r"<button[^>]*disabled>Finalize")
        self.assertIn("not in a reading sample", text)


class P2InputsLockTest(unittest.TestCase):
    """#51 P1：影響予測の確定前は Part 2 の枠を押せない。"""

    FIELDS = [
        {"key": "p2_revision.spec_revision", "label": "prof_input_spec_revision", "options": [("5/2", "2.5")],
         "current": None},
        {"key": "p1_judgment.reason_alternative", "label": "pf_reason_alternative", "options": [("5/2", "2.5")],
         "current": None},
    ]

    def att(self, state):
        return SimpleNamespace(attempt_id="a1", revision=2, state=SimpleNamespace(value=state))

    def select(self, html, name):
        return re.search(r'<select class="input" name="' + re.escape(name) + r'"([^>]*)>', html).group(1)

    def test_frozen_disables_part2_field_only(self):
        html = page.inputs_section(self.att("FROZEN"), self.FIELDS, "r1")
        self.assertIn("disabled", self.select(html, "p2_revision.spec_revision"))
        self.assertNotIn("disabled", self.select(html, "p1_judgment.reason_alternative"))
        self.assertIn("Part 2 scores open", html)

    def test_revising_opens_part2_field(self):
        html = page.inputs_section(self.att("REVISING"), self.FIELDS, "r1")
        self.assertNotIn("disabled", self.select(html, "p2_revision.spec_revision"))
        self.assertNotIn("Part 2 scores open", html)

    def test_only_part2_field_in_frozen_disables_save(self):
        html = page.inputs_section(self.att("PREDICTING"), self.FIELDS[:1], "r1")
        self.assertRegex(html, r"<button[^>]*disabled>")


class SlideCurrentTest(unittest.TestCase):
    """#42 P1：スライドの配点が 0 でも、保存した判定を正しく読み戻す。"""

    def rubric(self):
        sub = SimpleNamespace(key="p2_presentation.craft", levels=lambda: (F(0), F(5, 2), F(5)))
        return SimpleNamespace(sub=lambda key: sub if key == sub.key else None)

    def test_restores_each_choice_from_the_stored_level(self):
        key = "p2_presentation.craft"
        for stored, expected in ((F(0), "wrong"), (F(5, 2), "partly"), (F(5), "right")):
            self.assertEqual(prof_data.slide_current(self.rubric(), {key: stored}, "craft"), expected)

    def test_unset_is_none(self):
        self.assertIsNone(prof_data.slide_current(self.rubric(), {}, "craft"))


class PointsErrorTest(V2Base):
    """#42 P1：不正な配点（"--1"）でも 500 にせず、エラー画面を出す。"""

    with_attempt = False

    def test_double_minus_is_422_not_500(self):
        from l6_helpers import form_post
        page_html = self.get("p1", "/ui/points/ev1").text
        from l6_helpers import hidden_value
        fields = {"versions": hidden_value(page_html, "versions"), "behavior": "20", "spec": "--1", "written": "20",
                  "change": "15", "quick_check": "10", "slides": "10", "oral": "10"}
        r = form_post(self.client("p1"), "/ui/points/ev1", fields)
        self.assertEqual(r.status, 422, r.text)
        self.assertIn("Not saved", r.text)


class ReasonsTest(unittest.TestCase):
    def test_several_quizzes_are_all_translated(self):
        text = reason_text("Quiz 1: Q4 が未採点、Quiz 2: Q4 が未採点")
        self.assertEqual(text, "Quick check 1: Q4 not scored; Quick check 2: Q4 not scored")

    def test_quiz_with_two_parts_then_another_quiz(self):
        text = reason_text("Quiz 1: Q1 が未採点、Q4 が未採点、Quiz 2: Q4 が未採点")
        self.assertEqual(text, "Quick check 1: Q1 not scored, Q4 not scored; Quick check 2: Q4 not scored")


class DisplayTableTest(unittest.TestCase):
    """#57 P2：翻訳ファイルの形が壊れていても、原文に戻る。"""

    def test_entries_not_a_list_gives_empty_table(self):
        import tempfile
        from pathlib import Path
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            for body in ('{"entries":1}', '{"entries":[1,"x",null]}', "[1]", '{"entries":{"a":1}}'):
                (Path(tmp) / "en-student.json").write_text(body, encoding="utf-8")
                display_en.clear_cache()
                with mock.patch.object(display_en, "DISPLAY_DIR", Path(tmp)):
                    self.assertEqual(display_en.student_text("原文"), "原文", body)
        display_en.clear_cache()


class SwitchAndLoginTest(unittest.TestCase):
    """#47：ロール切り替えはデモの利用者だけ。デモが無効ならログイン画面にデモのボタンを出さない。"""

    def test_login_page_without_demo_has_no_demo_forms(self):
        from n1.web.pages.common_login import login_page

        html = str(login_page(True, False))
        self.assertIn("/auth/google/start", html)
        self.assertNotIn('action="/ui/login"', html)
        self.assertIn('action="/ui/login"', str(login_page(True, True)))

    def test_user_bar_hides_switch_when_not_allowed(self):
        from n1.web.layout import user_bar

        user = SimpleNamespace(role="student", display_name="G", user_id="u")
        self.assertNotIn("/ui/switch", str(user_bar(user, False)))
        self.assertIn("/ui/switch", str(user_bar(user, True)))
        self.assertIn("/ui/logout", str(user_bar(user, False)))


class SwitchThroughAppTest(V1ExamTest):
    def test_google_user_has_no_switch_button_demo_user_has(self):
        self.conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('g1','G One','student','google')")
        self.conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','g1','student')")
        self.conn.commit()
        self.assertNotIn("/ui/switch", self.get("g1", "/ui/").text)
        self.assertIn("/ui/switch", self.get("p1", "/ui/").text)

    def test_demo_disabled_hides_switch_and_demo_login(self):
        self.app.ctx.demo = None
        self.assertNotIn("/ui/switch", self.get("p1", "/ui/").text)
        from n1.api.testing import Client

        text = Client(self.app).get("/ui/login").text
        self.assertNotIn('action="/ui/login"', text)


if __name__ == "__main__":
    unittest.main()
