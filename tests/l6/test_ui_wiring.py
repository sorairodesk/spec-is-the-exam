"""L6 つなぎ：段階の線のリンク、入口、教授のホーム、差し込み口。"""

import re
import unittest

from n1.web import services as svc
from n1.web.pages import common_stages

from l6_helpers import UiTest


class StagesTest(unittest.TestCase):
    def test_open_by_state(self):
        self.assertEqual(sorted(common_stages.stage_links("a", "DRAFT")), [1, 3])
        self.assertEqual(sorted(common_stages.stage_links("a", "FROZEN")), [1, 2, 3, 5])
        self.assertEqual(sorted(common_stages.stage_links("a", "FINAL")), list(range(1, 9)))
        self.assertEqual(common_stages.stage_links("a", "FROZEN")[2], "/ui/attempts/a/runs")
        self.assertEqual(common_stages.stage_url("a", 6), "/ui/attempts/a/quick")

    def test_entry_stage(self):
        self.assertIsNone(common_stages.entry_stage("DRAFT"))
        self.assertEqual(common_stages.entry_stage("AUTHORING"), 1)
        self.assertEqual(common_stages.entry_stage("READY"), 8)


class SlotsTest(unittest.TestCase):
    def test_defaults_detect_real_modules(self):
        s = svc.Services()
        self.assertIsNotNone(s.written.submit_answer)
        self.assertEqual(s.written.stack_rationale, "stack_rationale")
        self.assertIsNotNone(s.review.review_view)
        self.assertIsNotNone(s.review.load_rubric)
        self.assertIsNotNone(s.points.points_view)
        self.assertIsNotNone(s.slides.upload_slides)


class WiringScreensTest(UiTest):
    def test_student_stage_bar_links_and_entry(self):
        client = self.login("student")
        aid = self.student_attempt(client)
        page = client.get(f"/ui/attempts/{aid}/stack").text
        bar = re.search(r'<ol class="stage-bar".*?</ol>', page, re.S).group(0)
        self.assertEqual(bar.count("<li"), 8)
        self.assertIn(f'href="/ui/attempts/{aid}/submit"', bar)
        self.assertIn(f'href="/ui/attempts/{aid}/stack"', bar)
        self.assertNotIn(f'href="/ui/attempts/{aid}/day"', bar)  # DRAFT ではまだ開けない

    def test_professor_home_entries(self):
        prof = self.login("professor")
        page = prof.get("/ui/").text
        self.assertIn('href="/ui/roster"', page)
        self.assertIn('href="/ui/schedule"', page)


if __name__ == "__main__":
    unittest.main()
