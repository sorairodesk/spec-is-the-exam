"""採点の確定後（FINAL）は、学生の画面が続きや予約を促さない。"""

from __future__ import annotations

import unittest

from n1.web.pages import attempts
from n1.web.pages import booking_student
from n1.web.strings import t


def _row(state: str) -> dict:
    return {"attempt_id": "a_x", "state": state, "revision": 1, "deadline_utc": "2026-12-28T00:00:00Z"}


class FinishedStudentTest(unittest.TestCase):
    def test_home_says_finished_without_continue(self):
        html = str(attempts.student_attempts([_row("FINAL")]))
        self.assertIn(t("student_home_lead_final"), html)
        self.assertNotIn("btn-advance", html)
        self.assertNotIn("Continue", html)
        self.assertIn("/ui/attempts/a_x", html)

    def test_home_keeps_continue_while_running(self):
        for state in ("AUTHORING", "PREDICTING", "ORAL_PENDING", "READY"):
            with self.subTest(state=state):
                html = str(attempts.student_attempts([_row(state)]))
                self.assertIn(t("student_home_lead"), html)
                self.assertIn("btn-advance", html)

    def test_home_with_one_finished_and_one_running(self):
        html = str(attempts.student_attempts([_row("FINAL"), _row("AUTHORING")]))
        self.assertIn(t("student_home_lead"), html)
        self.assertEqual(html.count("btn-advance"), 1)

    def test_detail_entry_is_empty_after_final(self):
        self.assertEqual(str(attempts.stage_entry("a_x", "FINAL")), "")
        self.assertIn("Next: ", str(attempts.stage_entry("a_x", "AUTHORING")))  # 27 の入口は他の段階と同じ Next ボタン

    def test_booking_after_final_does_not_ask_to_pick(self):
        html = str(booking_student.pick_page("a_x", None, [], finished=True))
        self.assertIn(t("booking_lead_finished"), html)
        self.assertNotIn(t("booking_lead_pick"), html)
        self.assertNotIn("<form", html)

    def test_booking_without_slots_says_to_wait(self):
        html = str(booking_student.pick_page("a_x", None, []))
        self.assertIn(t("booking_lead_no_slots"), html)
        self.assertNotIn(t("booking_lead_pick"), html)


if __name__ == "__main__":
    unittest.main()
