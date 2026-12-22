import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))

from n1.runner._types import CaseResult, CaseVerdict, StepObservation  # noqa: E402
from n1.runner.compare import classify, compare  # noqa: E402


def cr(outcome, steps=()):
    return CaseResult("C", "n", outcome, tuple(steps), None, None, 1)


LOAN = {"type": "LoanRecord", "loan_id": "X1", "copy_id": "B", "borrower_id": "U",
        "borrowed_on": "2026-12-01", "due_on": "2026-12-22"}
EXP = {"case_id": "C", "steps": [
    {"kind": "state"},
    {"kind": "return", "value": dict(LOAN, loan_id="$new:L1")},
    {"kind": "return", "value": "$L1.loan_id"},
    {"kind": "raise", "exception": "ZeroPeriod"}]}


def good_steps():
    return [StepObservation(0, "state", None, None), StepObservation(1, "return", LOAN, None),
            StepObservation(2, "return", "X1", None), StepObservation(3, "raise", None, "ZeroPeriod")]


class CompareTest(unittest.TestCase):
    def test_pass(self):
        self.assertEqual(compare(EXP, cr("completed", good_steps())).verdict, "pass")

    def test_wrong_exception_fails(self):
        s = good_steps()
        s[3] = StepObservation(3, "raise", None, "OtherException:KeyError")
        self.assertEqual(compare(EXP, cr("completed", s)).verdict, "fail")

    def test_reference_mismatch_fails(self):
        s = good_steps()
        s[2] = StepObservation(2, "return", "X2", None)
        self.assertEqual(compare(EXP, cr("completed", s)).verdict, "fail")

    def test_invalid_outcomes(self):
        self.assertEqual(compare(EXP, cr("malformed")).verdict, "invalid")
        self.assertEqual(compare(EXP, cr("missing")).verdict, "invalid")

    def test_resource_outcome_is_fail(self):
        self.assertEqual(compare(EXP, cr("case_timeout")).verdict, "fail")

    # P1-12: 新しい貸出 ID が初期貸出の ID と衝突したら fail
    def test_new_id_colliding_with_literal_initial_loan_fails(self):
        exp = {"case_id": "C", "steps": [
            {"kind": "return", "value": dict(LOAN, loan_id="X1")},          # 期待値に直書きされた既存の ID
            {"kind": "return", "value": dict(LOAN, loan_id="$new:L1")}]}
        steps = [StepObservation(0, "return", LOAN, None), StepObservation(1, "return", LOAN, None)]
        v = compare(exp, cr("completed", steps))
        self.assertEqual(v.verdict, "fail")
        self.assertEqual(v.diff[0]["reason"], "id_collision")

    def test_new_id_colliding_with_script_initial_loan_fails(self):
        script = {"steps": [{"call": "init_library", "args": {
            "copies": [], "borrowers": [],
            "initial_loans": [{"loan_id": "X1", "copy_id": "B", "borrower_id": "U",
                               "borrowed_on": "2026-11-01", "due_on": "2026-11-22"}, {"$raw": "junk"}]}}]}
        exp = {"case_id": "C", "steps": [{"kind": "state"},
                                         {"kind": "return", "value": dict(LOAN, loan_id="$new:L1")}]}
        steps = [StepObservation(0, "state", None, None), StepObservation(1, "return", LOAN, None)]
        self.assertEqual(compare(exp, cr("completed", steps)).verdict, "pass")   # 台本なしでは見えない
        v = compare(exp, cr("completed", steps), script=script)
        self.assertEqual(v.verdict, "fail")
        self.assertEqual(v.diff[0]["reason"], "id_collision")
        ok = [steps[0], StepObservation(1, "return", dict(LOAN, loan_id="X2"), None)]
        self.assertEqual(compare(exp, cr("completed", ok), script=script).verdict, "pass")

    def test_classify(self):
        P, F, I = (CaseVerdict("c", v) for v in ("pass", "fail", "invalid"))
        self.assertEqual(classify(F, P, "F2P"), "achieved")
        self.assertEqual(classify(P, P, "F2P"), "already_satisfied")
        self.assertEqual(classify(P, F, "F2P"), "not_achieved")
        self.assertEqual(classify(P, P, "P2P"), "kept")
        self.assertEqual(classify(P, F, "P2P"), "new_regression")
        self.assertEqual(classify(F, F, "P2P"), "inherited_defect")
        self.assertEqual(classify(F, P, "P2P"), "fixed_existing")
        self.assertEqual(classify(I, P, "P2P"), "undetermined")


if __name__ == "__main__":
    unittest.main()
