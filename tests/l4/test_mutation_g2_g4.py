"""G2 の Q カテゴリ（Q1–Q3 × 固定 Quiz 3 = 9 件）と G4 の 5 行を、L0 の期待値と照合する。

期待値（materials/expected/g2・g4）は読むだけで書き換えない。鍵はテンプレートから作り、
期待値の key と一致することも確かめる。
"""

import json
import unittest

from n1.mutation import project, score_q123
from n1.mutation.quiz import score_q2

from l4_helpers import MATERIALS
from mutation_helpers import template


def load(rel):
    return json.loads((MATERIALS / rel).read_text(encoding="utf-8"))


def fixture(quiz_id):
    return load("fixtures/quiz/%s.v2.json" % quiz_id)


class G2QuizTest(unittest.TestCase):
    def q_cases(self):
        """索引（index.v2.json）の Q1–Q3 の件（case_id -> path）。"""
        index = load("expected/g2/index.v2.json")
        return {e["case_id"]: e["path"] for e in index["cases"]
                if e["case_id"].startswith("G2-Q") and e["case_id"].split("-")[1] in ("Q1", "Q2", "Q3")}

    def test_index_has_nine_q123_cases(self):
        self.assertEqual(sorted(self.q_cases()),
                         sorted("G2-%s-quiz%d" % (q, i) for q in ("Q1", "Q2", "Q3") for i in (1, 2, 3)))

    def test_q123_points_match_expected(self):
        results = []
        for cid, path in sorted(self.q_cases().items()):
            exp = load(path)
            self.assertEqual(exp["case_id"], cid)
            item = exp["item"].lower()
            fx = fixture(exp["quiz_id"])
            t = template(fx["template_id"])
            self.assertEqual(fx["template_id"], exp["template_id"])
            self.assertEqual(fx["order"], exp["order"])
            for p in fx["problems"]:
                kind = p["kind"]
                with self.subTest(case=cid, kind=kind):
                    key = t.key(kind)
                    self.assertEqual(key[item], exp["problems"][kind]["key"])
                    self.assertEqual(p["mock_answer"][item], exp["problems"][kind]["mock_answer"])
                    got = score_q123(key, p["mock_answer"])[item]
                    self.assertEqual(got, exp["problems"][kind]["expected_points"])
                    self.assertEqual(exp["problems"][kind]["max_points"], 1)
                    results.append((cid, kind, got))
        self.assertEqual(len(results), 18)  # 9 件 × YES/NO

    def test_normalization(self):
        key = template("MUT-C1-A3-01").key("YES")
        self.assertEqual(score_q123(key, {"q1": " ｙｅｓ ", "q2": ["０"], "q3": ["o5"]}), {"q1": 1, "q2": 1, "q3": 1})
        self.assertEqual(score_q123(key, {"q1": "Y", "q2": [0, 0], "q3": ["O5", "O6"]}), {"q1": 0, "q2": 0, "q3": 0})
        self.assertEqual(score_q2([0], [False]), 0)
        self.assertEqual(score_q2(["success", 1], ["Success", 1]), 0)  # 例外の型名は大小文字を区別する
        self.assertEqual(score_q123(key, {}), {"q1": 0, "q2": 0, "q3": 0})


class G4Test(unittest.TestCase):
    def test_five_rows(self):
        g4 = load("expected/g4/g4.json")
        self.assertEqual(len(g4["rows"]), 5)
        report = []
        for row in g4["rows"]:
            with self.subTest(row=row["g4_id"]):
                t = template(row["template_id"])
                yes = t.cases["yes"]
                self.assertEqual(yes.case_id, row["input_script_id"])
                self.assertEqual(dict(t.q2["projection"]), row["q2_projection"])
                self.assertEqual(row["original_version_ref"]["path"], t.reference_pair["base_reference"])
                self.assertEqual(row["original_version_ref"]["sha256"], t.reference_pair["base_sha256"])
                self.assertEqual(row["mutant_sha256"], t.reference_pair["mutant_sha256"])
                self.assertEqual(row["original_expected_steps"], yes.original_steps)
                self.assertEqual(row["mutant_expected_steps"], yes.mutant_steps)
                orig = project(yes.original_steps, row["q2_projection"])
                mut = project(yes.mutant_steps, row["q2_projection"])
                self.assertEqual(orig, row["q2_original"])
                self.assertEqual(mut, row["q2_mutant"])
                got = score_q123(t.key("YES"), {"q2": row["student_answer"]})["q2"]
                self.assertEqual(got, row["q2_score"])
                report.append((row["g4_id"], orig, mut, got, row["q2_score"]))
        print("\nG4 (期待値どうしの照合):", report)


if __name__ == "__main__":
    unittest.main()
