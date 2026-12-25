"""第2回レビューの直し（教授側）：根拠の行、畳み、判定バーの固定、結果の見せ方。"""

from __future__ import annotations

import re
from unittest import TestCase

from n1.web.components import code_file


SOURCE = "\n".join(f"    line_{n} = {n}" for n in range(1, 41)) + "\n"


class QuietFoldTest(TestCase):
    def test_supported_only_range_is_folded_with_a_count_label(self):
        html = str(code_file("code/a.py", SOURCE, {20: "ok", 21: "ok"}, {}, anchor="cc", quiet={20: [1], 21: [2]}))
        self.assertIn('class="code-fold code-quiet"', html)
        self.assertRegex(html, r"Lines 17–24 · 2 supported claims")
        self.assertIn('id="cc-L20"', html)

    def test_contradicted_lines_are_not_folded(self):
        html = str(code_file("code/a.py", SOURCE, {20: "bad"}, {}, anchor="cc", quiet={}))
        self.assertNotIn("code-quiet", html)
        self.assertIn('id="cc-L20"', html)

    def test_common_indentation_is_removed_per_chunk(self):
        html = str(code_file("code/a.py", SOURCE, {20: "bad"}, {}, anchor="cc"))
        self.assertNotIn("<code>    line_20", html)
        self.assertIn("line_20 = 20", html)

    def test_line_order_is_kept(self):
        html = str(code_file("code/a.py", SOURCE, {5: "bad", 9: "ok"}, {}, anchor="cc", quiet={9: [1]}))
        ids = [int(n) for n in re.findall(r'id="cc-L(\d+)"', html)]
        self.assertEqual(ids, sorted(ids))


class PointsAndRosterViewTest(TestCase):
    def test_locked_points_show_numbers_and_no_save_button(self):
        from n1.web.pages.prof_points import points_form
        view = {"items": ["behavior"], "points": {"behavior": 20}, "default": {"behavior": 20}, "editable": False, "versions": 0}
        html = str(points_form(view, "ev1", exam_label="Demo"))
        self.assertIn('<span class="points-value">20</span>', html)
        self.assertNotIn("<button", html)
        self.assertNotIn("<input class", html)

    def test_pending_items_become_a_primary_action(self):
        from n1.web.pages.prof_roster import _next_cell
        cell = _next_cell({"state": "ORAL_PENDING", "pending_count": 10})
        self.assertIn("btn-advance", cell)
        self.assertIn("Review 10 pending items", cell)
        self.assertIn("Review 1 pending item", _next_cell({"state": "ORAL_PENDING", "pending_count": 1}))
