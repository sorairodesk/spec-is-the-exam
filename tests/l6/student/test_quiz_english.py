"""変異クイズの設問を、実際の quiz モジュールの定数・q2_format・student_view から作って表示し、日本語が残らないことを確かめる。

定数や q2_format の文が変わったら、ここが落ちる（訳の表を合わせる合図）。
"""

from __future__ import annotations

import glob
import json
import re
import unittest
from pathlib import Path
from types import SimpleNamespace

from n1.mutation import quiz as quiz_mod
from n1.mutation.prepare import student_view
from n1.web.ja_en import quiz_text
from n1.web.pages import student_quick, student_quiz

JAPANESE = re.compile("[　-ヿ㐀-鿿＀-￯]")
TEMPLATES = Path(__file__).resolve().parents[3] / "materials" / "mutation" / "templates"


def real_problems():
    """材料の全テンプレートについて、本物の student_view で学生に見せる 1 問を作る。"""
    out = []
    for path in sorted(glob.glob(str(TEMPLATES / "*.json"))):
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(doc.get("q2"), dict) or "projection" not in doc["q2"]:
            continue
        template = SimpleNamespace(q2=doc["q2"], q3_pool=doc.get("q3_pool") or [])
        pair = SimpleNamespace(file="library_submission.py", lineno=10, before_line="a = 1", after_line="a = 2")
        problem = SimpleNamespace(script={"steps": []})
        out.append((Path(path).name, student_view(pair, 1, problem, template)))
    return out


class QuizEnglishTest(unittest.TestCase):
    def test_templates_found(self):
        self.assertGreaterEqual(len(real_problems()), 10)

    def test_constants_are_english(self):
        for text in (quiz_mod.Q2_PROMPT, quiz_mod.Q3_PROMPT, quiz_mod.Q4_PROMPT):
            self.assertIsNone(JAPANESE.search(quiz_text(text)), quiz_text(text))

    def test_quick_check_has_no_japanese_in_the_questions(self):
        for name, problem in real_problems():
            with self.subTest(template=name):
                html = student_quick.quick_inputs(problem)
                self.assertIsNone(JAPANESE.search(html), JAPANESE.search(html) and html)

    def test_old_quiz_page_has_no_japanese_in_the_questions(self):
        for name, problem in real_problems():
            with self.subTest(template=name):
                html = student_quiz._quiz_inputs(problem)
                self.assertIsNone(JAPANESE.search(html), JAPANESE.search(html) and html)

    def test_sent_values_are_unchanged(self):
        for _, problem in real_problems():
            html = student_quick.quick_inputs(problem)
            self.assertIn('value="YES"', html)
            self.assertIn('value="NO"', html)

    def test_unknown_text_is_shown_as_is(self):
        self.assertEqual(quiz_text("学生が書いた文"), "学生が書いた文")


if __name__ == "__main__":
    unittest.main()
