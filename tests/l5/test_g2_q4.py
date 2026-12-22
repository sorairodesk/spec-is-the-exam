"""G2 の Q4 × 固定 Quiz 3件（materials/expected/g2/index.v2.json）。期待値は読むだけで書き換えない。

- 各ファイルの canonical_json の sha256 が index と一致する。
- human_fixed_points（名前付きの二部分）を L5 の q4_points_named で計算すると expected_points になる。
- fixture（fixtures/quiz/quiz-N.v2.json）の mock_answer.q4_points [a, b] でも同じ点になる。
- machine_expected は "pending"：機械は Q4 を採点しない（未採点の Q4 は未判定として扱う）。
"""

import unittest
from fractions import Fraction as F

from n1.core import canonical
from n1.grading import score

from l5_helpers import read_json

Q4_CASES = ("G2-Q4-quiz1", "G2-Q4-quiz2", "G2-Q4-quiz3")
# 独立に書いた期待（ファイルの expected_points との二重確認用）
INDEPENDENT = {
    "G2-Q4-quiz1": {"YES": F(2), "NO": F(3, 2)},
    "G2-Q4-quiz2": {"YES": F(0), "NO": F(1, 2)},
    "G2-Q4-quiz3": {"YES": F(3, 2), "NO": F(0)},
}


class G2Q4Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = read_json("expected/g2/index.v2.json")
        cls.entries = {c["case_id"]: c for c in cls.index["cases"]}

    def test_index_lists_three_q4_cases(self):
        self.assertEqual(self.index["sha256_basis"], "canonical_json")
        q4 = sorted(cid for cid in self.entries if cid.startswith("G2-Q4-"))
        self.assertEqual(q4, list(Q4_CASES))

    def load(self, case_id):
        entry = self.entries[case_id]
        doc = read_json(entry["path"])
        self.assertEqual(canonical.sha256(doc), entry["sha256"], f"{case_id} の sha256 が index と違う")
        self.assertEqual(doc["case_id"], case_id)
        self.assertEqual(doc["item"], "Q4")
        return doc

    def test_human_fixed_points(self):
        for case_id in Q4_CASES:
            doc = self.load(case_id)
            for kind in ("YES", "NO"):
                with self.subTest(case=case_id, kind=kind):
                    p = doc["problems"][kind]
                    got = score.q4_points_named(kind, p["human_fixed_points"])
                    self.assertEqual(got, score.to_fraction(p["expected_points"]))
                    self.assertEqual(got, INDEPENDENT[case_id][kind])
                    self.assertLessEqual(got, score.to_fraction(p["max_points"]))
                    self.assertEqual(p["machine_expected"], "pending")
                    # 機械側の Q4 は未判定（0 で埋めない）
                    self.assertIsInstance(score.q4_points("pending", "pending"), score.Pending)

    def test_fixture_q4_points(self):
        for case_id in Q4_CASES:
            doc = self.load(case_id)
            fx = read_json(doc["fixture_path"])
            self.assertEqual(fx["quiz_id"], doc["quiz_id"])
            self.assertEqual(fx["order"], doc["order"])
            self.assertEqual([p["kind"] for p in sorted(fx["problems"], key=lambda p: p["slot"])], doc["order"])
            for p in fx["problems"]:
                with self.subTest(case=case_id, kind=p["kind"]):
                    a, b = p["mock_answer"]["q4_points"]
                    self.assertEqual(score.q4_points(a, b), INDEPENDENT[case_id][p["kind"]])
                    # 名前付きの部分と [a, b] の並びが一致する（YES は mechanism・effect、NO は invariance・contrast）
                    named = score.q4_named_parts(p["kind"], doc["problems"][p["kind"]]["human_fixed_points"])
                    self.assertEqual(
                        tuple(score.to_fraction(x) for x in named),
                        (score.to_fraction(a), score.to_fraction(b)),
                    )
                    # quiz_scores に入れる文字列へ変換できる（尺度 0・½・1）
                    self.assertIn(score.q4_db_value(score.to_fraction(a)), ("0", "0.5", "1"))

    def test_mutation_slot_from_fixed_quizzes(self):
        """固定 Quiz の Q4 人手点で P2-MUTATION（Q1–Q3 は満点と仮定）が満点 10 以内に収まる。"""
        for case_id in Q4_CASES:
            doc = self.load(case_id)
            slot_points = [
                score.quiz_points(1, 1, 1, *score.q4_named_parts(kind, doc["problems"][kind]["human_fixed_points"]))
                for kind in doc["order"]
            ]
            value = score.total(slot_points)
            with self.subTest(case=case_id):
                self.assertEqual(value, 6 + sum(INDEPENDENT[case_id].values()))
                self.assertLessEqual(value, 10)


if __name__ == "__main__":
    unittest.main()
