"""学生の 8 段階の「終わった段階」は 1 か所で決め、終わっていない段階を緑にしない。27（Attempt overview）の見え方も確かめる。"""

from __future__ import annotations

import types
import unittest

from n1.web.pages import attempts
from n1.web.pages.student_progress import completed_stages, done_marks, runs_passed
from n1.web.pages.submit_steps import runs_facts


class CompletedStagesTest(unittest.TestCase):
    def test_nothing_is_done_before_the_code_is_frozen(self):
        for state in ("DRAFT", "AUTHORING"):
            self.assertEqual(completed_stages(state), frozenset())

    def test_runs_step_needs_the_required_checks_not_only_the_state(self):
        self.assertEqual(completed_stages("FROZEN"), frozenset({1}))
        self.assertEqual(completed_stages("FROZEN", repo_checks_passed=True), frozenset({1, 2}))

    def test_a_skipped_step_is_not_marked_done_just_because_later_steps_are(self):
        done = completed_stages("PREDICTING", repo_checks_passed=True)
        self.assertNotIn(3, done)  # 技術の選定理由を保存していない
        self.assertIn(3, completed_stages("PREDICTING", repo_checks_passed=True, stack_saved=True))
        self.assertEqual(done_marks(done)[2], False)

    def test_booking_and_exam_day(self):
        self.assertNotIn(7, completed_stages("ORAL_PENDING"))
        self.assertIn(7, completed_stages("ORAL_PENDING", booked=True))
        self.assertNotIn(8, completed_stages("READY", booked=True))
        self.assertIn(8, completed_stages("FINAL", booked=True))

    def test_runs_passed_reads_the_required_checks(self):
        ok = {"status": "ok", "result_json": '{"runner": "podman"}'}
        self.assertTrue(runs_passed(runs_facts({"kind": "github", "ref": "main"}, ok)))
        self.assertFalse(runs_passed(runs_facts({"kind": "github", "ref": "dev"}, ok)))
        self.assertFalse(runs_passed(runs_facts(None, None)))
        self.assertFalse(runs_passed(None))


def _att(state: str):
    return types.SimpleNamespace(state=types.SimpleNamespace(value=state), revision=6, deadline_utc="2026-12-28T00:00:00Z",
                                 attempt_id="a_x")


class StudentSummaryTest(unittest.TestCase):
    def test_eight_plain_steps_without_internal_state_names(self):
        html = str(attempts.attempt_summary(_att("ORAL_PENDING"), viewer_role="student"))
        for name in ("Submit your repo", "It runs", "Why this stack?", "The rule changes", "Submit again",
                     "Quick check", "Pick a time", "Exam day"):
            self.assertIn(name, html)
        self.assertNotIn("student (yourself)", html)
        self.assertNotIn("Viewing as", html)
        head = html.split("<details")[0]
        self.assertNotIn("Revision", head)
        for internal in ("DRAFT", "FROZEN", "CHANGE_OPEN", "REVISING"):
            self.assertNotIn(internal, html)

    def test_only_real_completion_is_marked_done(self):
        html = str(attempts.attempt_summary(_att("ORAL_PENDING"), viewer_role="student", done={1, 6}))
        head = html.split("<details")[0]  # 折りたたみの履歴は内部の状態の並びなので数えない
        self.assertEqual(head.count('class="done"'), 2)
        self.assertIn('class="current"', head)

    def test_history_is_folded_and_keeps_the_state_text(self):
        html = str(attempts.attempt_summary(_att("ORAL_PENDING"), viewer_role="student"))
        self.assertIn("<details", html)
        self.assertIn("waiting for oral (current)", html)
        self.assertIn("Revision", html.split("<details")[1])

    def test_professor_view_is_unchanged(self):
        html = str(attempts.attempt_summary(_att("ORAL_PENDING"), viewer_role="professor"))
        self.assertIn("Viewing as", html)
        self.assertIn("professor", html)


class DoneMarksInFrameTest(unittest.TestCase):
    """左の欄と上の線の完了印は、done があれば本当に終わった段階だけに付く（なければ従来どおり今の番号より前）。"""

    def test_stage_bar_marks_only_done_stages(self):
        from n1.web.components import stage_bar
        html = str(stage_bar(5, done={1, 3}))
        self.assertEqual(html.count('class="stage done"'), 2)  # 4 は終わっていないので、5 より前でも緑にしない
        self.assertEqual(str(stage_bar(5)).count('class="stage done"'), 4)

    def test_side_nav_marks_only_done_stages(self):
        from n1.web.layout import side_nav
        user = types.SimpleNamespace(role="student")
        html = str(side_nav(user, "/ui/attempts/a_x/runs", 2, {}, None, {1}))
        self.assertEqual(html.count("nav-stage done"), 1)
        self.assertEqual(str(side_nav(user, "/ui/x", 3, {}, None)).count("nav-stage done"), 2)

    def test_home_steps_use_the_same_done_set_as_the_detail_page(self):
        rows = [{"attempt_id": "a_x", "state": "FROZEN", "revision": 1, "deadline_utc": "2026-12-31T00:00:00Z"}]
        plain = str(attempts.student_attempts(rows))
        full = str(attempts.student_attempts(rows, {"a_x": {1, 2, 3}}))
        self.assertEqual(plain.count('<li class="done">'), 1)
        self.assertEqual(full.count('<li class="done">'), 3)
        self.assertIn("&#10003; Why this stack?", full)
        self.assertNotIn("&#10003; Why this stack?", plain)

    def test_home_card_done_steps_are_green_like_the_detail_page(self):
        import pathlib
        import n1.web
        css = (pathlib.Path(n1.web.__file__).parent / "static" / "parts" / "student.css").read_text(encoding="utf-8")
        self.assertIn(".home-card ol.steps li.done", css)


class InternalNamesHiddenTest(unittest.TestCase):
    """Saved versions と Run records に、内部の名前を出さない（保存する値は変えない）。"""

    def test_snapshots_use_plain_names_and_keep_ids_in_details(self):
        snaps = [{"phase": "DRAFT0", "snapshot_id": "snap_1", "spec_sha": "a" * 40, "code_sha": None,
                  "student_test_sha": None, "created_at_utc": "2026-12-25T00:00:00Z"}]
        html = str(attempts.snapshots_table(snaps))
        self.assertIn("First draft", html)
        self.assertNotIn("DRAFT0", html)
        head, details = html.split("<details")
        self.assertNotIn("snap_1", head)
        self.assertIn("snap_1", details)

    def test_run_purposes_are_plain(self):
        for purpose in ("p1_contract", "p2_contract", "f2p", "p2p", "mutation"):
            label = attempts.run_purpose_label(purpose)
            self.assertNotIn(label, ("F2P", "P2P", "Mutation", "P1 contract", "P2 contract"))

    def test_side_by_side_reads_fields_not_raw_json(self):
        html = str(attempts.spec_views([("First draft spec", {"fields": {"purpose": "Sort numbers"}})]))
        self.assertIn("Sort numbers", html)
        self.assertNotIn('"fields"', html)
        self.assertIn("Purpose", html)

    def test_side_by_side_shows_every_spec_table(self):
        from n1.specgate.spec import LIST_KEYS
        spec = {"fields": {"purpose": "Sort numbers"}, **{k: [{"id": f"X{i}", "text": f"body-{k}"}] for i, k in enumerate(LIST_KEYS)}}
        html = str(attempts.spec_views([("Part 1 spec", spec)]))
        for key in LIST_KEYS:
            self.assertIn(f"body-{key}", html)
            self.assertIn(attempts.t(f"spec_table_{key}"), html)
        only_tables = str(attempts.spec_views([("Part 1 spec", {"fields": {}, "requirements": [{"text": "R-only"}]})]))
        self.assertIn("R-only", only_tables)

    def test_readable_keeps_acronyms_in_labels(self):
        from n1.web.components import readable
        html = str(readable({"public I/O": "x", "due_date": "y"}))
        self.assertIn("<dt>Public I/O</dt>", html)
        self.assertIn("<dt>Due date</dt>", html)


if __name__ == "__main__":
    unittest.main()


class P2DisplayTest(unittest.TestCase):
    def test_strings_and_styles_of_the_second_round(self):
        from n1.web.strings import t
        from n1.web.pages import booking_schedule
        self.assertEqual(t("booking_go_day"), "Next: Exam day")
        self.assertEqual(t("student_home_title"), "Your exam")
        self.assertIn("Write it in step 1 first", t("student_stack_locked"))
        slot = types.SimpleNamespace(slot_id="s1", is_booked=False, had_reservation=False)
        html = booking_schedule._action_cell(slot)
        self.assertIn("btn-cancel", html)
        self.assertNotIn("Save link", html)
        self.assertIn("booking-form-schedule", booking_schedule.create_form([{"course_id": "c", "title": "T"}]))
