"""機械の枠を runs・run_cases から読む（interfaces §9.6、設計 §6）。"""

import json
import unittest
from fractions import Fraction as F
from unittest import mock

from n1.contracts import NotFound, StateConflict
from n1.grading import grade, machine
from n1.grading.score import Pending, grade_json

from l5_helpers import add_day4_rows, add_run, case_index, oral_body, stub_machine_inputs
from test_grading_flow import PROF_INPUTS, FlowBase

INDEX = case_index()
SCORED = INDEX["p1_contract_scored_ids"]
INIT = INDEX["p1_precondition_ids"]
C2 = INDEX["suites"]["c2"]
C2_F2P = [e["case_id"] for e in C2 if e["purpose"] == "F2P"]
C2_P2P = [e["case_id"] for e in C2 if e["purpose"] == "P2P"]


def p1_verdicts(failed=(), init="fail"):
    """採点対象 22 件（failed は fail）と前提検証 8 件。"""
    v = {cid: ("fail" if cid in failed else "pass") for cid in SCORED}
    v.update({cid: init for cid in INIT})
    return v


def suite_verdicts(ids, failed=()):
    return {cid: ("fail" if cid in failed else "pass") for cid in ids}


class MachineBase(FlowBase):
    def setUp(self):
        super().setUp()
        # L3 の p1_trace の有無に左右されないよう、既定では未接続にしておく
        self.trace_fn = None
        patcher = mock.patch.object(machine, "p1_trace_provider", lambda: self.trace_fn)
        patcher.start()
        self.addCleanup(patcher.stop)

    def inputs(self):
        return machine.runs_machine_inputs(self.conn, "a1")

    def sub(self):
        return grade.current_grade(self.conn, "a1")["grade"]


class SuiteIdsTest(MachineBase):
    def test_denominators_from_index(self):
        ids = machine.suite_ids(INDEX, "C2")
        self.assertEqual(len(ids["p1_contract"]), 22)
        self.assertFalse(set(ids["p1_contract"]) & set(INIT))
        self.assertEqual(len(ids["f2p"]), 3)
        self.assertEqual(len(ids["p2p"]), 5)

    def test_inconsistent_index(self):
        with self.assertRaises(ValueError):
            machine.suite_ids({**INDEX, "p1_contract_denominator": 30}, "C2")


class P1ContractTest(MachineBase):
    def test_denominator_excludes_preconditions(self):
        # 前提検証 8 件がすべて fail でも分母・分子に入らない
        add_run(self.conn, "r-p1", "snap-a1-p1", "p1_contract", p1_verdicts(failed=SCORED[:2]))
        raw = self.inputs()
        self.assertEqual(raw["p1_contract"], {"passed": 20, "denominator": 22, "run_id": "r-p1", "runner": "podman"})
        self.assertEqual(raw["p1_run_id"], "r-p1")
        self.assertEqual(raw["runs"]["p1_contract"]["snapshot_id"], "snap-a1-p1")
        self.assertFalse(raw["fake_runner"])

    def test_no_run_is_pending(self):
        raw = self.inputs()
        self.assertIn("Run がない", raw["p1_contract"]["pending"])
        score = machine_score(self, "p1_contract")
        self.assertIsInstance(score, Pending)

    def test_infra_error_is_pending_not_zero(self):
        add_run(self.conn, "r-p1", "snap-a1-p1", "p1_contract", {}, status="infra_error")
        raw = self.inputs()
        self.assertIn("障害で保留", raw["p1_contract"]["pending"])
        self.assertIn("worker_timeout", raw["p1_contract"]["pending"])
        self.assertIsInstance(machine_score(self, "p1_contract"), Pending)

    def test_ok_run_preferred_over_later_infra_error(self):
        add_run(self.conn, "r-ok", "snap-a1-p1", "p1_contract", p1_verdicts())
        add_run(self.conn, "r-bad", "snap-a1-p1", "p1_contract", {}, status="infra_error")
        self.assertEqual(self.inputs()["p1_contract"]["run_id"], "r-ok")

    def test_invalid_or_missing_case_is_pending(self):
        v = p1_verdicts()
        v[SCORED[0]] = "invalid"
        add_run(self.conn, "r-inv", "snap-a1-p1", "p1_contract", v)
        self.assertIn("欠測（1 件）", self.inputs()["p1_contract"]["pending"])

    def test_missing_scored_case_is_pending(self):
        v = p1_verdicts()
        del v[SCORED[-1]]
        del v[SCORED[-2]]
        add_run(self.conn, "r-miss", "snap-a1-p1", "p1_contract", v)
        self.assertIn("欠測（2 件）", self.inputs()["p1_contract"]["pending"])

    def test_invalid_precondition_does_not_matter(self):
        add_run(self.conn, "r-p1", "snap-a1-p1", "p1_contract", p1_verdicts(init="invalid"))
        self.assertEqual(self.inputs()["p1_contract"]["passed"], 22)


class P2SuiteTest(MachineBase):
    def test_specific_runs(self):
        add_run(self.conn, "r-f2p", "snap-a1-p2", "f2p", suite_verdicts(C2_F2P))
        add_run(self.conn, "r-p2p", "snap-a1-p2", "p2p", suite_verdicts(C2_P2P, failed=C2_P2P[:1]))
        raw = self.inputs()
        self.assertEqual((raw["f2p"]["passed"], raw["f2p"]["denominator"]), (3, 3))
        self.assertEqual((raw["p2p"]["passed"], raw["p2p"]["denominator"]), (4, 5))
        # F2P と P2P が別の Run なので p2_run_id は置かず、個別の列に置く
        self.assertIsNone(raw["p2_run_id"])
        self.assertEqual((raw["f2p_run_id"], raw["p2p_run_id"]), ("r-f2p", "r-p2p"))
        g = self.sub()
        self.assertEqual(sub_of(g, "p2_revision.f2p"), F(5))
        self.assertEqual(sub_of(g, "p2_revision.p2p"), F(4))

    def test_p2_contract_fallback(self):
        add_run(self.conn, "r-p2c", "snap-a1-p2", "p2_contract",
                {**suite_verdicts(C2_F2P, failed=C2_F2P[:1]), **suite_verdicts(C2_P2P)})
        raw = self.inputs()
        self.assertEqual((raw["f2p"]["passed"], raw["f2p"]["run_id"]), (2, "r-p2c"))
        self.assertEqual((raw["p2p"]["passed"], raw["p2p"]["run_id"]), (5, "r-p2c"))
        # 1つの Run で両方を数えたときだけ p2_run_id に置く
        self.assertEqual(raw["p2_run_id"], "r-p2c")

    def test_infra_error_specific_falls_back_to_ok_whole(self):
        add_run(self.conn, "r-f2p", "snap-a1-p2", "f2p", {}, status="infra_error")
        add_run(self.conn, "r-p2c", "snap-a1-p2", "p2_contract", {**suite_verdicts(C2_F2P), **suite_verdicts(C2_P2P)})
        self.assertEqual(self.inputs()["f2p"]["run_id"], "r-p2c")

    def test_infra_error_without_fallback_is_pending(self):
        add_run(self.conn, "r-f2p", "snap-a1-p2", "f2p", {}, status="infra_error")
        raw = self.inputs()
        self.assertIn("障害で保留", raw["f2p"]["pending"])
        self.assertIn("Run がない", raw["p2p"]["pending"])

    def test_p1_snapshot_runs_are_not_used_for_p2(self):
        add_run(self.conn, "r-old", "snap-a1-p1", "f2p", suite_verdicts(C2_F2P))
        self.assertIn("Run がない", self.inputs()["f2p"]["pending"])

    def test_maintenance_diagnostic(self):
        # P1 では F2P 01 が失敗・02/03 は元から成功。P2 では全成功。P2P 01 は P1 で成功・P2 で失敗（新規回帰）
        add_run(self.conn, "r-old", "snap-a1-p1", "p2_contract",
                {**suite_verdicts(C2_F2P, failed=C2_F2P[:1]), **suite_verdicts(C2_P2P)})
        add_run(self.conn, "r-new", "snap-a1-p2", "p2_contract",
                {**suite_verdicts(C2_F2P), **suite_verdicts(C2_P2P, failed=C2_P2P[:1])})
        raw = self.inputs()
        self.assertEqual(raw["maintenance"]["f2p"], {"achieved": 1, "already_satisfied": 2})
        self.assertEqual(raw["maintenance"]["p2p"], {"new_regression": 1, "kept": 4})
        # 点は P2 の充足だけで数える（元から成功も F2P の充足）
        self.assertEqual(raw["f2p"]["passed"], 3)
        self.assertEqual(raw["p2p"]["passed"], 4)


def sub_of(g, key):
    """compute_grade の結果から内訳の1項目を取り出す。"""
    for s in g["slots"].values():
        if key in s["sub"]:
            return s["sub"][key]
    raise KeyError(key)


def machine_score(test, key):
    return sub_of(grade.current_grade(test.conn, "a1")["grade"], key)


class GradeRecordTest(MachineBase):
    def with_trace(self, conn, attempt_id):
        """P1 追跡の供給元が未定なので、テストではそこだけ固定値を足す。"""
        return {**machine.runs_machine_inputs(conn, attempt_id), "p1_trace": {"passed": 9, "denominator": 10}}

    def add_all_runs(self, runner):
        add_run(self.conn, "r-p1", "snap-a1-p1", "p1_contract", p1_verdicts(failed=SCORED[:2]), runner=runner)
        add_run(self.conn, "r-f2p", "snap-a1-p2", "f2p", suite_verdicts(C2_F2P), runner=runner)
        add_run(self.conn, "r-p2p", "snap-a1-p2", "p2p", suite_verdicts(C2_P2P, failed=C2_P2P[:1]), runner=runner)

    def test_default_reads_runs_but_trace_is_pending(self):
        self.add_all_runs("podman")
        self.fill_all()
        self.ready(inputs=None)
        add_day4_rows(self.conn, "a1")
        with self.assertRaises(StateConflict) as cm:
            self.final(inputs=None)
        self.assertIn("P1 追跡 が未接続", str(cm.exception))
        self.assertNotIn("P1 契約", str(cm.exception))

    def test_fake_runner_recorded_in_grade(self):
        self.add_all_runs("fake")
        self.fill_all()
        self.ready(inputs=self.with_trace)
        add_day4_rows(self.conn, "a1")
        resp, _ = self.final(inputs=self.with_trace)
        row = self.conn.execute("SELECT * FROM grades WHERE grade_id=?", (resp["grade_id"],)).fetchone()
        self.assertEqual((row["p1_run_id"], row["p2_run_id"]), ("r-p1", None))
        comp = json.loads(row["components_json"])
        self.assertEqual(comp["run_ids"], {"p1": "r-p1", "p2": None, "f2p": "r-f2p", "p2p": "r-p2p"})
        self.assertTrue(comp["machine"]["fake_runner"])
        self.assertEqual({k: v["runner"] for k, v in comp["machine"]["runs"].items()},
                         {"p1_contract": "fake", "f2p": "fake", "p2p": "fake"})
        # 合計は固定値スタブ（20/22・9/10・3/3・4/5）と同じ
        self.assertEqual(resp["grade"], self.stub_total())

    def test_real_runner_not_flagged(self):
        self.add_all_runs("podman")
        self.fill_all()
        state = grade.current_grade(self.conn, "a1", machine_inputs=self.with_trace)
        self.assertFalse(state["machine"]["fake_runner"])
        self.assertEqual(grade.grade_view(state)["machine"]["runs"]["p1_contract"]["runner"], "podman")

    def stub_total(self):
        return grade_json(grade.current_grade(self.conn, "a1", machine_inputs=stub_machine_inputs)["grade"])

    def test_oral_and_prof_unchanged(self):
        # 機械の枠の変更は口頭・教授の枠に影響しない
        self.add_all_runs("podman")
        self.oral(oral_body("a1", "q1"))
        self.prof(PROF_INPUTS)
        g = self.sub()
        self.assertEqual(sub_of(g, "p1_contract"), F(20, 22) * 10)
        self.assertIsInstance(sub_of(g, "p1_trace"), Pending)


class P1TraceTest(MachineBase):
    """P1-TRACE は L3 の p1_trace を lazy import して confirmed/required×10 にする（stub で確かめる）。"""

    def use(self, result=None, *, raises=None):
        calls = []

        def fn(conn, attempt_id):
            calls.append(attempt_id)
            if raises is not None:
                raise raises
            return result

        self.trace_fn = fn
        return calls

    def trace(self, **kw):
        base = {"confirmed": 9, "required": 10, "pending": False, "snapshot_id": "snap-a1-p1", "items": []}
        return {**base, **kw}

    def test_confirmed_over_required(self):
        calls = self.use(self.trace())
        raw = self.inputs()
        self.assertEqual(calls, ["a1"])
        self.assertEqual(raw["p1_trace"], {"passed": 9, "denominator": 10, "snapshot_id": "snap-a1-p1"})
        self.assertEqual(machine_score(self, "p1_trace"), F(9))

    def test_snapshot_none_is_accepted(self):
        self.use(self.trace(confirmed=3, required=4, snapshot_id=None))
        self.assertEqual(machine_score(self, "p1_trace"), F(3, 4) * 10)

    def test_pending_is_pending(self):
        self.use(self.trace(pending=True))
        self.assertIn("未判定", self.inputs()["p1_trace"]["pending"])
        self.assertIsInstance(machine_score(self, "p1_trace"), Pending)

    def test_required_zero_is_pending(self):
        self.use(self.trace(confirmed=0, required=0))
        self.assertIn("required が 0", self.inputs()["p1_trace"]["pending"])
        self.assertIsInstance(machine_score(self, "p1_trace"), Pending)

    def test_invalid_counts_are_pending(self):
        for bad in ({"confirmed": 11}, {"confirmed": -1}, {"confirmed": "9"}, {"required": True}):
            with self.subTest(bad=bad):
                self.use(self.trace(**bad))
                self.assertIn("pending", self.inputs()["p1_trace"])

    def test_non_mapping_is_pending(self):
        self.use(None)
        self.assertIn("戻り値が不正", self.inputs()["p1_trace"]["pending"])

    def test_snapshot_mismatch_is_pending(self):
        self.use(self.trace(snapshot_id="snap-other"))
        self.assertIn("snapshot", self.inputs()["p1_trace"]["pending"])

    def test_state_conflict_is_pending(self):
        self.use(raises=StateConflict("凍結前"))
        self.assertIn("凍結前", self.inputs()["p1_trace"]["pending"])

    def test_store_errors_are_pending_not_crash(self):
        # 証拠の Git が無い・凍結した版を読めないときも、成績の計算は落とさず P1-TRACE だけ未判定にする
        for exc in (RuntimeError("証拠の Git が見つからない"), NotFound("版を読めない")):
            with self.subTest(exc=type(exc).__name__):
                self.use(raises=exc)
                self.assertIn(str(exc), self.inputs()["p1_trace"]["pending"])
                self.assertIsInstance(machine_score(self, "p1_trace"), Pending)

    def test_real_l3_without_evidence_git_is_pending(self):
        # 本物の L3 の p1_trace でも、証拠の Git が無い fixture では未判定になり、成績の計算は落ちない
        from n1.specgate import p1_trace
        self.trace_fn = p1_trace
        self.assertIn("pending", self.inputs()["p1_trace"])
        self.assertIsInstance(machine_score(self, "p1_trace"), Pending)

    def test_missing_function_is_unconnected(self):
        self.trace_fn = None
        self.assertNotIn("p1_trace", self.inputs())
        self.add_all()
        self.fill_all()
        self.ready(inputs=None)
        add_day4_rows(self.conn, "a1")
        with self.assertRaises(StateConflict) as cm:
            self.final(inputs=None)
        self.assertIn("P1 追跡 が未接続", str(cm.exception))

    def add_all(self):
        add_run(self.conn, "r-p1", "snap-a1-p1", "p1_contract", p1_verdicts(failed=SCORED[:2]))
        add_run(self.conn, "r-p2c", "snap-a1-p2", "p2_contract",
                {**suite_verdicts(C2_F2P), **suite_verdicts(C2_P2P, failed=C2_P2P[:1])})

    def test_final_with_default_inputs(self):
        # 既定の MachineInputs（inputs=None）で、契約 Run と P1 追跡の stub から FINAL まで進む
        self.use(self.trace())
        self.add_all()
        self.fill_all()
        self.ready(inputs=None)
        add_day4_rows(self.conn, "a1")
        resp, _ = self.final(inputs=None)
        row = self.conn.execute("SELECT * FROM grades WHERE grade_id=?", (resp["grade_id"],)).fetchone()
        self.assertEqual((row["p1_run_id"], row["p2_run_id"]), ("r-p1", "r-p2c"))
        # 合計は固定値スタブ（20/22・9/10・3/3・4/5）と同じ
        total = grade_json(grade.current_grade(self.conn, "a1", machine_inputs=stub_machine_inputs)["grade"])
        self.assertEqual(resp["grade"], total)


class ProviderTest(unittest.TestCase):
    """p1_trace_provider 自体（patch しない。DB を使わないので TempDirTest を継がない）。"""

    def test_absent_module_attribute(self):
        import types
        with mock.patch.dict("sys.modules", {"n1.specgate": types.SimpleNamespace()}):
            self.assertIsNone(machine.p1_trace_provider())

    def test_present_function(self):
        import types

        def fn(conn, attempt_id):
            return {}

        with mock.patch.dict("sys.modules", {"n1.specgate": types.SimpleNamespace(p1_trace=fn)}):
            self.assertIs(machine.p1_trace_provider(), fn)

    def test_not_callable(self):
        import types
        with mock.patch.dict("sys.modules", {"n1.specgate": types.SimpleNamespace(p1_trace=3)}):
            self.assertIsNone(machine.p1_trace_provider())
