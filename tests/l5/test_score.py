"""採点の純関数（設計 §6・§6.1）：Fraction、表示だけ half-up 2桁、未判定の伝播、尺度の検証。"""

import unittest
from fractions import Fraction as F

from n1.contracts import InvalidRequest, StateConflict
from n1.grading import score

from l5_helpers import GRADING


class DisplayTest(unittest.TestCase):
    def test_half_up(self):
        cases = [
            (F(12345, 1000), "12.35"),
            (F(10, 3), "3.33"),
            (F(2, 3), "0.67"),
            (F(5, 2), "2.50"),
            (F(1, 200), "0.01"),
            (F(1, 201), "0.00"),
            (F(-1, 200), "-0.01"),
            (F(-1, 1000), "0.00"),
            (F(0), "0.00"),
            (F(100), "100.00"),
            (F(1, 8), "0.13"),  # 0.125 → 0.13（銀行丸めなら 0.12）
            (F(3, 8), "0.38"),  # 0.375 → 0.38
        ]
        for value, text in cases:
            with self.subTest(value=value):
                self.assertEqual(score.display_half_up(value), text)

    def test_score_json_roundtrip(self):
        j = score.score_json(F(20, 3))
        self.assertEqual(j, {"num": 20, "den": 3, "display": "6.67"})
        self.assertEqual(score.score_from_json(j), F(20, 3))
        p = score.score_json(score.Pending("x"))
        self.assertEqual(p, {"pending": True, "reason": "x"})
        self.assertIsInstance(score.score_from_json(p), score.Pending)


class FractionInputTest(unittest.TestCase):
    def test_accepts(self):
        self.assertEqual(score.to_fraction(3), F(3))
        self.assertEqual(score.to_fraction({"num": 1, "den": 2}), F(1, 2))
        self.assertEqual(score.to_fraction("1/2"), F(1, 2))
        self.assertEqual(score.to_fraction("0.5"), F(1, 2))

    def test_rejects_float_and_bool(self):
        for bad in (0.5, 1.0, True, None, {"num": 1}, {"num": 1, "den": 0}, {"num": 1.0, "den": 2}, "x", [1, 2]):
            with self.subTest(bad=bad), self.assertRaises(InvalidRequest):
                score.to_fraction(bad)

    def test_levels(self):
        self.assertEqual(score.to_level({"num": 5, "den": 2}, score.LEVELS_5, name="x"), F(5, 2))
        for bad in (1, 3, {"num": 1, "den": 3}, 6):
            with self.subTest(bad=bad), self.assertRaises(InvalidRequest):
                score.to_level(bad, score.LEVELS_5, name="x")


class CompositionTest(unittest.TestCase):
    def test_ratio_points(self):
        self.assertEqual(score.ratio_points(20, 22, 10, name="c"), F(100, 11))
        self.assertIsInstance(score.ratio_points(0, 0, 10, name="c"), score.Pending)
        self.assertIsInstance(score.ratio_points(None, 22, 10, name="c"), score.Pending)
        self.assertIsInstance(score.ratio_points(3, None, 10, name="c"), score.Pending)
        for bad in ((23, 22), (-1, 22), (1.0, 2), (True, 2)):
            with self.subTest(bad=bad), self.assertRaises(InvalidRequest):
                score.ratio_points(*bad, 10, name="c")

    def test_pending_propagates_not_zero(self):
        t = score.total([F(1), score.Pending("A がない"), F(2), score.Pending("B がない"), score.Pending("A がない")])
        self.assertIsInstance(t, score.Pending)
        self.assertEqual(t.reason, "A がない、B がない")
        self.assertEqual(score.total([F(1, 3), F(2, 3)]), F(1))

    def test_quiz_points(self):
        self.assertEqual(score.quiz_points(1, 0, 1, 1, {"num": 1, "den": 2}), F(7, 2))
        self.assertIsInstance(score.quiz_points(1, 1, 1, "pending", 1), score.Pending)
        self.assertIsInstance(score.quiz_points(None, 1, 1, 1, 1), score.Pending)
        with self.assertRaises(InvalidRequest):
            score.quiz_points(2, 1, 1, 1, 1)
        with self.assertRaises(InvalidRequest):
            score.quiz_points(1, 1, 1, {"num": 1, "den": 3}, 1)

    def test_q4_db_value(self):
        self.assertEqual([score.q4_db_value(x) for x in score.Q4_PART_LEVELS], ["0", "0.5", "1"])

    def test_oral_points(self):
        self.assertEqual(score.oral_question_points("q1", {"score": 5})[0], F(5))
        pts, parts = score.oral_question_points("q2", {"result": {"num": 5, "den": 2}, "basis": 5})
        self.assertEqual(pts, F(15, 2))
        self.assertEqual(parts, {"result": {"num": 5, "den": 2}, "basis": {"num": 5, "den": 1}})
        for qid, parts in (("q3", {"score": 5}), ("q1", {"result": 5}), ("q2", {"result": 5}), ("q1", {"score": 4}), ("q1", {"score": 5.0})):
            with self.subTest(qid=qid, parts=parts), self.assertRaises(InvalidRequest):
                score.oral_question_points(qid, parts)


FULL_SUB = {
    "p1_contract": F(100, 11),
    "p1_trace": F(9),
    "p1_judgment.reason_alternative": F(10),
    "p1_judgment.cost_responsibility": F(5),
    "p2_predict": F(15, 4),
    "p2_revision.f2p": F(5),
    "p2_revision.p2p": F(4),
    "p2_revision.spec_revision": F(5, 2),
    "p2_mutation.slot1": F(7, 2),
    "p2_mutation.slot2": F(9, 2),
    "p2_turn_decision": F(10),
    "p2_oral.q1": F(5, 2),
    "p2_oral.q2": F(15, 2),
}


class GradeTest(unittest.TestCase):
    def test_grading_must_match_slots(self):
        score.check_grading(GRADING)
        for bad in (None, {}, {**GRADING, "p1": 50, "p2": 50}, {**GRADING, "rounding": "banker"}):
            with self.subTest(bad=bad), self.assertRaises(StateConflict):
                score.check_grading(bad)

    def test_slot_totals(self):
        self.assertEqual(sum(p for _, _, p in score.SLOTS), 100)
        self.assertEqual(sum(p for _, part, p in score.SLOTS if part == "p1"), 40)

    def test_compute_full(self):
        g = score.compute_grade(FULL_SUB, GRADING)
        expected_p1 = F(100, 11) + 9 + 10 + 5
        expected_p2 = F(15, 4) + 5 + 4 + F(5, 2) + F(7, 2) + F(9, 2) + 10 + F(5, 2) + F(15, 2)
        self.assertEqual(g["p1"], expected_p1)
        self.assertEqual(g["p2"], expected_p2)
        self.assertEqual(g["total"], expected_p1 + expected_p2)
        self.assertEqual(score.pending_slots(g), [])
        j = score.grade_json(g)
        self.assertEqual(j["total"]["display"], score.display_half_up(expected_p1 + expected_p2))
        self.assertEqual([s["slot_id"] for s in j["slots"]], [s for s, _, _ in score.SLOTS])

    def test_missing_is_pending(self):
        sub = dict(FULL_SUB)
        del sub["p2_revision.f2p"]
        g = score.compute_grade(sub, GRADING)
        self.assertEqual(g["p1"], F(100, 11) + 24)
        self.assertIsInstance(g["p2"], score.Pending)
        self.assertIsInstance(g["total"], score.Pending)
        self.assertEqual(len(score.pending_slots(g)), 1)
        self.assertTrue(score.pending_slots(g)[0].startswith("P2-REVISION"))

    def test_out_of_range_slot(self):
        with self.assertRaises(StateConflict):
            score.compute_grade({**FULL_SUB, "p2_mutation.slot1": F(8)}, GRADING)


if __name__ == "__main__":
    unittest.main()
