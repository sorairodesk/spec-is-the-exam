"""M3 行列（設計 §4）と traceability.md の再生成。学生コードは AST で読むだけで実行しない。"""

from __future__ import annotations

import copy
import os
import unittest
from unittest import mock

from l3helpers import MATERIALS, TempDirTest, dev_spec, load_json
from n1.core import canonical
from n1.generation import (
    DEFAULT_REPLAY_DIR,
    REPLAY_DIR_ENV,
    GenerationUnavailable,
    ReplayProvider,
    default_provider,
    resolve_replay_dir,
)
from n1.specgate import STATUSES, load_ledger, matrix, parse, render_traceability
from n1.specgate.trace_matrix import PRESENTATION

LEDGER = load_ledger()

CODE_OK = '''\
from library_contract import LibraryState, UnknownLoan


class LoanPolicy:
    def due(self, borrowed_on):
        return borrowed_on


def _check(state):
    return state


def init_library(copies, borrowers, *, initial_loans=()):
    return LibraryState()


def borrow(state, copy_id, borrower_id, *, on):
    _check(state)
    return LoanPolicy().due(on)


def compute_fee(days):
    return max(days, 0) * 10


def return_book(state, loan_id, *, on):
    return compute_fee(0)


def due_date(state, loan_id):
    raise UnknownLoan(loan_id)


def active_loans(state, *, borrower_id=None):
    return ()
'''

TESTS_OK = '''\
import unittest


def test_T_borrow_dup():
    pass


def T_due_new():
    pass


class LibraryTest(unittest.TestCase):
    def test_return_ontime(self):
        pass

    def test_T_init_negative(self):
        pass

    def test_T_active_order(self):
        pass

    def test_T_init_independent(self):
        pass

    def helper(self):
        pass
'''


def spec1():
    return dev_spec(1)


def by_key(m):
    return {c.key: c for c in m.cells}


def statuses(m):
    return [c.status for c in m.cells]


class LinkedTest(unittest.TestCase):
    def test_all_traces_linked_and_nothing_else(self):
        m = matrix(parse(spec1()), {"library_submission.py": CODE_OK}, {"test_lib.py": TESTS_OK}, LEDGER)
        self.assertEqual(statuses(m), ["linked"] * 6, [c.reason for c in m.cells])
        cell = by_key(m)["trace[1]"]
        self.assertEqual((cell.requirement, cell.ac, cell.symbol, cell.test_id),
                         ("R3", "A2", "library_submission.due_date", "T_due_new"))
        kinds = [e["kind"] for e in cell.evidence]
        self.assertEqual(kinds, ["spec", "spec", "spec", "code", "test"])
        code_ev = cell.evidence[3]
        self.assertEqual((code_ev["file"], code_ev["symbol"]), ("library_submission.py", "due_date"))
        self.assertEqual(CODE_OK.splitlines()[code_ev["start_line"] - 1], "def due_date(state, loan_id):")
        test_ev = cell.evidence[4]
        self.assertEqual((test_ev["file"], test_ev["name"]), ("test_lib.py", "T_due_new"))
        # test_return_ontime も T_return_ontime と対応する（test_・T_ の接頭辞を外して比べる）
        self.assertEqual(by_key(m)["trace[2]"].evidence[-1]["name"], "LibraryTest.test_return_ontime")
        self.assertEqual(m.summary()["linked"], 6)

    def test_paths_inside_commit_are_kept(self):
        m = matrix(parse(spec1()), {"code/library_submission.py": CODE_OK}, {"tests/test_lib.py": TESTS_OK}, LEDGER)
        ev = by_key(m)["trace[0]"].evidence
        self.assertIn({"kind": "code", "file": "code/library_submission.py", "symbol": "borrow",
                       "start_line": 17, "end_line": 19}, ev)
        self.assertEqual(m.sources["code"], {"file": "code/library_submission.py", "status": "parsed", "error": None})


class RedPlusRedMinusTest(unittest.TestCase):
    """赤＋（仕様にない実装）と赤−（課題にあって仕様にない要件）が、異なる例で出る。"""

    def test_missing_requirement(self):
        spec = spec1()
        spec["requirements"] = [r for r in spec["requirements"] if r["id"] != "R4"]
        spec["acceptance_criteria"] = [a for a in spec["acceptance_criteria"] if a["id"] != "A3"]
        spec["trace"] = [t for t in spec["trace"] if t["requirement"] != "R4"]
        m = matrix(parse(spec), {"library_submission.py": CODE_OK}, {"t.py": TESTS_OK}, LEDGER)
        cell = by_key(m)["missing[R4]"]
        self.assertEqual(cell.status, "missing_requirement")
        self.assertEqual(cell.to_dict()["label"], "Missing requirement")
        self.assertEqual(cell.to_dict()["icon"], "-")
        self.assertIn("R4", cell.reason)
        self.assertEqual(cell.evidence, ({"kind": "spec", "file": "spec.json", "path": "requirements",
                                          "start": 0, "end": 0},))
        # 台帳の題名（staff）は出さない
        self.assertNotIn("返却", canonical.dumps(m.to_dict()).decode())
        # return_book は要件 ops・io_defs から仕様に名前が残るので赤＋にしない
        self.assertNotIn("unspecified_implementation", statuses(m))

    def test_unspecified_implementation(self):
        code = CODE_OK + "\n\ndef renew(state, loan_id):\n    return loan_id\n\n\nRENEW_DAYS = 7\n"
        m = matrix(parse(spec1()), {"library_submission.py": code}, {"t.py": TESTS_OK}, LEDGER)
        extra = [c for c in m.cells if c.status == "unspecified_implementation"]
        self.assertEqual([c.symbol for c in extra], ["library_submission.renew"])
        d = extra[0].to_dict()
        self.assertEqual((d["label"], d["icon"], d["color"]), ("Unspecified implementation", "+", "red"))
        self.assertEqual(d["reason_code"], "public_function_not_in_spec")
        self.assertEqual(d["evidence"][0]["kind"], "code")
        self.assertNotIn("missing_requirement", statuses(m))

    def test_helpers_classes_imports_and_private_are_not_features(self):
        m = matrix(parse(spec1()), {"library_submission.py": CODE_OK}, {"t.py": TESTS_OK}, LEDGER)
        symbols = {c.symbol for c in m.cells}
        for name in ("compute_fee", "LoanPolicy", "_check", "LibraryState", "UnknownLoan"):
            self.assertNotIn(f"library_submission.{name}", symbols)

    def test_contract_operation_absent_from_spec_is_red_plus(self):
        spec = spec1()
        spec["requirements"] = [dict(r, ops=[o for o in r["ops"] if o != "active_loans"]) for r in spec["requirements"]]
        spec["acceptance_criteria"] = [a for a in spec["acceptance_criteria"] if a["op"] != "active_loans"]
        spec["io_defs"] = [d for d in spec["io_defs"] if d["op"] != "active_loans"]
        spec["trace"] = [t for t in spec["trace"] if not t["symbol"].endswith("active_loans")]
        m = matrix(parse(spec), {"library_submission.py": CODE_OK}, {"t.py": TESTS_OK}, LEDGER)
        cell = by_key(m)["code[active_loans]"]
        self.assertEqual((cell.status, cell.reason_code), ("unspecified_implementation", "operation_not_in_spec"))


class PartialTest(unittest.TestCase):
    def test_symbol_or_test_missing_is_partial(self):
        code = CODE_OK.replace("def due_date(state, loan_id):\n    raise UnknownLoan(loan_id)\n", "")
        tests = TESTS_OK.replace("def T_due_new():\n    pass\n", "").replace("test_T_active_order", "test_other")
        m = matrix(parse(spec1()), {"library_submission.py": code}, {"t.py": tests}, LEDGER)
        due = by_key(m)["trace[1]"]
        self.assertEqual(due.status, "partial")
        self.assertIn("library_submission.due_date", due.reason)
        self.assertIn("T_due_new", due.reason)
        act = by_key(m)["trace[4]"]
        self.assertEqual((act.status, act.reason_code), ("partial", "test_not_found"))

    def test_ac_without_trace_and_requirement_without_ac(self):
        spec = spec1()
        spec["trace"] = spec["trace"][:5]  # A6 の trace を外す
        spec["requirements"].append({"id": "R6", "text": "予約を扱う", "stability": "volatile", "ops": []})
        m = matrix(parse(spec), {"library_submission.py": CODE_OK}, {"t.py": TESTS_OK}, LEDGER)
        a6 = by_key(m)["acceptance_criteria[A6]"]
        self.assertEqual((a6.status, a6.reason_code, a6.requirement), ("partial", "trace_absent", "R2"))
        r6 = by_key(m)["requirements[R6]"]
        self.assertEqual((r6.status, r6.reason_code), ("partial", "ac_absent"))
        self.assertEqual(r6.evidence[0]["path"], "requirements[R6].text")
        self.assertEqual(r6.evidence[0]["end"], len("予約を扱う"))

    def test_no_submission_file_is_partial(self):
        m = matrix(parse(spec1()), {"other.py": "x = 1\n"}, {"t.py": TESTS_OK}, LEDGER)
        self.assertEqual(set(statuses(m)), {"partial"})
        self.assertEqual(m.sources["code"]["status"], "absent")


class UnknownTest(unittest.TestCase):
    def test_undeclared_ids_and_bad_symbol(self):
        spec = spec1()
        spec["trace"] = [
            {"requirement": "R9", "ac": "A1", "symbol": "library_submission.borrow", "test_id": "T_borrow_dup"},
            {"requirement": "R1", "ac": "A9", "symbol": "library_submission.borrow", "test_id": "T_borrow_dup"},
            {"requirement": "R3", "ac": "A1", "symbol": "library_submission.borrow", "test_id": "T_borrow_dup"},
            {"requirement": "R1", "ac": "A1", "symbol": "service.borrow()", "test_id": "T_borrow_dup"},
        ]
        m = matrix(parse(spec), {"library_submission.py": CODE_OK}, {"t.py": TESTS_OK}, LEDGER)
        cells = by_key(m)
        self.assertEqual([cells[f"trace[{i}]"].reason_code for i in range(4)],
                         ["requirement_not_declared", "ac_not_declared", "ac_not_linked_to_requirement",
                          "symbol_not_resolvable"])
        self.assertTrue(all(cells[f"trace[{i}]"].status == "unknown" for i in range(4)))
        self.assertEqual(cells["trace[0]"].to_dict()["label"], "Unknown")

    def test_unparsable_code_is_unknown_and_never_red_plus(self):
        m = matrix(parse(spec1()), {"library_submission.py": "def borrow(:\n"}, {"t.py": TESTS_OK}, LEDGER)
        self.assertEqual(statuses(m), ["unknown"] * 6)
        self.assertEqual(m.sources["code"]["status"], "unparsed")
        self.assertNotIn("unspecified_implementation", statuses(m))

    def test_unparsable_test_file_makes_unfound_tests_unknown(self):
        tests = {"a.py": "def test_T_borrow_dup():\n    pass\n", "b.py": "def (:\n"}
        m = matrix(parse(spec1()), {"library_submission.py": CODE_OK}, tests, LEDGER)
        cells = by_key(m)
        self.assertEqual(cells["trace[0]"].status, "linked")
        self.assertEqual((cells["trace[1]"].status, cells["trace[1]"].reason_code), ("unknown", "tests_unparsed"))


class NoExecutionTest(TempDirTest):
    def test_student_code_is_not_executed(self):
        marker = self.tmp / "executed"
        code = f"open({str(marker)!r}, 'w').write('x')\n" + CODE_OK
        tests = f"open({str(marker)!r}, 'w').write('y')\n" + TESTS_OK
        m = matrix(parse(spec1()), {"library_submission.py": code}, {"t.py": tests}, LEDGER)
        self.assertFalse(marker.exists())
        self.assertEqual(statuses(m), ["linked"] * 6)


class PresentationTest(unittest.TestCase):
    def test_every_status_has_label_icon_and_color(self):
        self.assertEqual(STATUSES, ("linked", "partial", "missing_requirement", "unspecified_implementation", "unknown"))
        labels = {s: PRESENTATION[s]["label"] for s in STATUSES}
        self.assertEqual(labels["unspecified_implementation"], "Unspecified implementation")
        self.assertEqual(labels["missing_requirement"], "Missing requirement")
        self.assertEqual(len({PRESENTATION[s]["icon"] for s in STATUSES}), 5)
        m = matrix(parse(spec1()), {"library_submission.py": CODE_OK}, {"t.py": TESTS_OK}, LEDGER)
        d = m.to_dict()
        self.assertEqual(d["schema"], "n1.matrix/v1")
        self.assertEqual([s["status"] for s in d["statuses"]], list(STATUSES))
        for cell in d["cells"]:
            self.assertTrue(cell["reason"])
            self.assertIn(cell["status"], STATUSES)


class LedgerTest(unittest.TestCase):
    def test_ledger_is_read_from_materials(self):
        raw = load_json(MATERIALS / "ledger" / "teacher-ledger.json")
        self.assertEqual(LEDGER, raw)
        self.assertEqual([r["id"] for r in LEDGER["requirements"]], ["R1", "R2", "R3", "R4", "R5"])


DECISIONS = [
    {"decision_id": "d_b", "phase": "P1", "reason": "期間を|一箇所に\n寄せる", "requirement_refs": ["R3", "A2"],
     "rejected_alternative": "直書き", "cost": "クラスが増える", "server_time_utc": "2026-12-22T01:00:00Z"},
    {"decision_id": "d_a", "phase": "P1", "reason": "返却料の方針", "requirement_refs": ["R4"],
     "rejected_alternative": "式を直書き", "cost": "経路が深い", "server_time_utc": "2026-12-22T00:00:00Z"},
]


class TraceabilityTest(unittest.TestCase):
    def render(self, decisions):
        m = matrix(parse(spec1()), {"code/library_submission.py": CODE_OK}, {"tests/t.py": TESTS_OK}, LEDGER)
        return render_traceability(m, attempt_id="a_1", phase="P1", snapshot_id="s_1",
                                   git_commit="c" * 40, decisions=decisions)

    def test_same_input_same_bytes(self):
        first = self.render(DECISIONS).encode("utf-8")
        again = self.render(copy.deepcopy(list(reversed(DECISIONS)))).encode("utf-8")
        self.assertEqual(first, again)
        self.assertTrue(first.endswith(b"\n") and not first.endswith(b"\n\n"))
        self.assertNotIn(b"\r", first)

    def test_content(self):
        text = self.render(DECISIONS)
        self.assertIn("- commit: `" + "c" * 40 + "`", text)
        row = next(l for l in text.splitlines() if "| R3 | A2 |" in l)
        self.assertIn("library_submission.due_date (code/library_submission.py:", row)
        self.assertIn("T_due_new (tests/t.py:", row)
        self.assertIn("d_b", row)
        self.assertIn("[=] Linked", row)
        self.assertIn("cccccccccccc", row)
        # 判断は時刻順、改行と | は表を壊さない
        self.assertLess(text.index("### d_a"), text.index("### d_b"))
        self.assertIn("期間を\\|一箇所に 寄せる", text)

    def test_without_decisions(self):
        self.assertIn("記録された判断はない。", self.render([]))


class ReplayDirSettingTest(TempDirTest):
    def test_order_argument_env_default(self):
        with mock.patch.dict(os.environ, {REPLAY_DIR_ENV: str(self.tmp / "env")}):
            self.assertEqual(resolve_replay_dir(self.tmp / "arg"), self.tmp / "arg")
            self.assertEqual(resolve_replay_dir(), self.tmp / "env")
            self.assertEqual(default_provider().replay_dir, self.tmp / "env")
        with mock.patch.dict(os.environ, {REPLAY_DIR_ENV: "  "}):
            self.assertEqual(resolve_replay_dir(), DEFAULT_REPLAY_DIR)
        env = dict(os.environ)
        env.pop(REPLAY_DIR_ENV, None)
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(ReplayProvider().replay_dir, DEFAULT_REPLAY_DIR)

    def test_env_dir_without_data_is_503(self):
        with mock.patch.dict(os.environ, {REPLAY_DIR_ENV: str(self.tmp / "nothing")}):
            provider = default_provider()
        self.assertFalse(provider.available)
        with self.assertRaises(GenerationUnavailable) as ctx:
            provider.generate(spec1(), attempt_id="a", phase="P1", request_id="r")
        self.assertEqual(ctx.exception.status, 503)


if __name__ == "__main__":
    unittest.main()
