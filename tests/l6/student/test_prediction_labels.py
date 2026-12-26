"""予測の画面の番号の横の公開用の文。公開用の文が主、学生の仕様の文は従。"""

from __future__ import annotations

import unittest

from n1.web import views


class Att:
    attempt_id = "a1"
    revision = 3


class PredictionLabelsTest(unittest.TestCase):
    def render(self, labels, texts=None):
        return str(views.prediction_form(Att(), ["A2", "A8"], "r", connected=True, texts=texts, labels=labels))

    def cell(self, html, cid):
        return html.split(f'data-choice-id="{cid}"')[1].split("</td>")[0]

    def test_label_comes_before_the_students_own_sentence(self):
        cell = self.cell(self.render({"A2": "Public meaning"}, {"A2": "My own sentence"}), "A2")
        self.assertLess(cell.index("data-rule-ref"), cell.index("data-rule-public"))
        self.assertLess(cell.index("Public meaning"), cell.index("My own sentence"))

    def test_id_without_label_shows_the_number_only(self):
        html = self.render({"A2": "Public meaning"})
        self.assertNotIn("data-rule-public", self.cell(html, "A8"))
        self.assertIn(">A8</span>", self.cell(html, "A8"))

    def test_label_is_escaped_and_form_names_are_unchanged(self):
        html = self.render({"A2": "<b>x</b>"})
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", html)
        self.assertIn('name="choice_A2" value="change"', html)
        self.assertIn('name="reason_A2"', html)


if __name__ == "__main__":
    unittest.main()
