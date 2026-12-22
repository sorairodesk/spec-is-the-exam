"""L5 の「未判定」の理由（日本語）を、英語の画面の文言にする。L5 の実際の文言を入れて確かめる。"""

from __future__ import annotations

import re
import unittest

from n1.web.pages.prof_reasons import reason_known, reason_text, score_label

# L5（grade.py・quiz.py・oral.py・written.py・score.py）が返す理由の例
L5_REASONS = (
    "口頭 q1 が未記録",
    "口頭 q2 の記録が今の版と合わない",
    "口頭 q1（対象 SHA が違う）",
    "口頭の対象が決まらない: 仕様がない",
    "Quiz 1 がない",
    "Quiz 2 の回答がない",
    "Quiz 1 が未採点",
    "Quiz 1: Q4 が未採点",
    "Quiz 2: Q1 が未採点、Q4 が未採点",
    "p2_revision.spec_revision が未採点",
    "p2_turn_decision が未採点",
    "p1_judgment.stack_rationale が未判定（教授の判定がない）",
    "p1_judgment.design_intent が未判定",
    "p2_presentation.craft が未入力",
    "p1_contract の記録がない",
    "p1_trace の分母が0",
    "影響予測がない",
    "p2_oral.q1 が見つからない",
    "Quiz 1 が未採点、p2_turn_decision が未採点",
)
JAPANESE = re.compile(r"[　-ヿ㐀-鿿＀-￯]")


class ReasonTextTest(unittest.TestCase):
    def test_every_known_l5_reason_becomes_english(self):
        for raw in L5_REASONS:
            with self.subTest(raw=raw):
                self.assertTrue(reason_known(raw))
                self.assertIsNone(JAPANESE.search(reason_text(raw)), reason_text(raw))

    def test_examples(self):
        self.assertEqual(reason_text("p1_judgment.stack_rationale が未判定"), "Why this stack: not decided")
        self.assertEqual(reason_text("口頭 q1 が未記録"), "Oral q1: not recorded")
        self.assertEqual(reason_text("Quiz 2: Q1 が未採点、Q4 が未採点"), "Quick check 2: Q1 not scored, Q4 not scored")

    def test_unknown_japanese_is_generic_and_ascii_is_kept(self):
        self.assertEqual(reason_text("まだ知らない理由"), "Needs a decision (see the full record)")
        self.assertEqual(reason_text("plain ascii"), "plain ascii")
        self.assertFalse(reason_known("まだ知らない理由"))

    def test_score_label_translates_only_the_reason(self):
        text = score_label({"pending": True, "reason": "Quiz 1 が未採点"})
        self.assertEqual(text, "pending (Quick check 1: not scored)")
        self.assertEqual(score_label({"num": 5, "den": 2, "display": "2.50"}), "2.50")


if __name__ == "__main__":
    unittest.main()
