"""M5（P2-PREDICT）の採点を、事前の期待値 materials/expected/g2/G2-ELIG-*.json と照合する（読むだけ）。

期待値は鍵の集合（change_keys・keep_keys）と提示した選択肢を持つ。採点の点数そのものは期待値に無いので、
「期待値の鍵どおりに選べば各枠 5 点」と、設計の例（正解1つと誤り1つ、鍵が1つなら 2.5）を確かめる。
"""

import unittest
from fractions import Fraction as F

from n1.change.eligibility import ledger_keys
from n1.grading import grade, keys

from l5_helpers import GOOD_PREDICTION, read_json, stub_machine_inputs
from test_grading_flow import FlowBase

CARDS = ("C1", "C2", "C6")


def expected(card: str) -> dict:
    return read_json(f"expected/g2/G2-ELIG-{card}.json")


class ExpectedKeysTest(unittest.TestCase):
    def setUp(self):
        self.ledger = read_json("ledger/teacher-ledger.json")

    def test_ledger_keys_match_expected(self):
        for card in CARDS:
            with self.subTest(card=card):
                exp, got = expected(card), ledger_keys(self.ledger, card)
                self.assertEqual(exp["answer_key_version"], self.ledger["answer_key_version"])
                self.assertEqual(set(got["change_keys"]), set(exp["change_keys"]))
                self.assertEqual(set(got["keep_keys"]), set(exp["keep_keys"]))
                self.assertEqual(got["options_presented"], exp["options_presented"])

    def test_expected_keys_score_full(self):
        for card in CARDS:
            with self.subTest(card=card):
                exp, key = expected(card), ledger_keys(self.ledger, card)
                pts = keys.m5_points({"change_set": exp["change_keys"], "keep_set": exp["keep_keys"]}, key)
                self.assertEqual((pts["change"], pts["keep"], pts["total"]), (5, 5, 10))

    def test_design_example(self):
        # 設計：鍵が1つのとき、正解1つと誤り1つを選ぶと 5 × 1/2 = 2.5
        key = {"change_keys": ["R3"], "keep_keys": ["A8"]}
        pts = keys.m5_points({"change_set": ["R3", "A5"], "keep_set": ["A8"]}, key)
        self.assertEqual((pts["change"], pts["keep"]), (F(5, 2), 5))
        # 片方だけ空は 0、両方空は満点
        self.assertEqual(keys.m5_points({"change_set": [], "keep_set": ["A8"]}, key)["change"], 0)
        self.assertEqual(keys.m5_points({"change_set": [], "keep_set": []},
                                        {"change_keys": [], "keep_keys": []})["total"], 10)


class EndToEndTest(FlowBase):
    def test_good_prediction_scores_ten(self):
        # fixture は C2 を公開し、期待値の鍵どおりの予測を固定している
        exp = expected("C2")
        self.assertEqual(set(GOOD_PREDICTION["change_set"]), set(exp["change_keys"]))
        self.assertEqual(set(GOOD_PREDICTION["keep_set"]), set(exp["keep_keys"]))
        eff = keys.effective_prediction_keys(self.conn, "ev1")
        self.assertEqual((eff["card"], eff["amendment_ids"]), ("C2", []))
        state = grade.current_grade(self.conn, "a1", machine_inputs=stub_machine_inputs)
        self.assertEqual(state["grade"]["slots"]["P2-PREDICT"]["value"], 10)
