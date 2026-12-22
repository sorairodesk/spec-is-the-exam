"""P1 対応（P1-TRACE）の採点に使う値。教員台帳の必須 R→AC→公開操作→テストを、P1 の凍結版で AST 突合する。"""

from __future__ import annotations

import ast
import copy
import unittest

from l3helpers import dev_spec
from test_matrix import CODE_OK
from test_routes_spec import RoutesTestBase

from n1.contracts import NotFound
from n1.core import db
from n1.specgate import load_ledger, p1_trace
from n1.specgate.p1trace import is_empty_test, required_pairs

LEDGER = load_ledger()

TESTS_FULL = '''\
import unittest


class LibraryTest(unittest.TestCase):
    def test_T_borrow_dup(self):
        self.assertRaises(Exception, lambda: None)

    def test_T_borrow_unknown(self):
        self.assertEqual(1, 1)

    def test_T_init_independent(self):
        assert True

    def test_T_due_new(self):
        """期限は貸出日＋14日。"""
        self.assertTrue(True)

    def test_T_init_negative(self):
        with self.assertRaises(ValueError):
            raise ValueError

    def test_T_return_ontime(self):
        self.assertEqual(0, 0)

    def test_T_return_again(self):
        self.assertIsNone(None)

    def test_T_active_order(self):
        self.assertEqual([], [])

    def test_T_due_fixed(self):
        assert 1 == 1
'''

FULL_TRACE = [
    ("R1", "A1", "borrow", "T_borrow_dup"),
    ("R1", "A6", "borrow", "T_borrow_unknown"),
    ("R2", "A9", "init_library", "T_init_independent"),
    ("R3", "A2", "due_date", "T_due_new"),
    ("R3", "A4", "init_library", "T_init_negative"),
    ("R4", "A3", "return_book", "T_return_ontime"),
    ("R4", "A7", "return_book", "T_return_again"),
    ("R5", "A5", "active_loans", "T_active_order"),
    ("R5", "A8", "due_date", "T_due_fixed"),
]

EXTRA_ACS = {  # dev の仕様に足す AC（台帳の R との対応に合わせる）
    "A6": ("R1", "borrow", "IO-borrow"),
    "A7": ("R4", "return_book", "IO-return"),
    "A8": ("R5", "due_date", "IO-due"),
    "A9": ("R2", "init_library", "IO-init"),
}


def ledger_spec(trace=FULL_TRACE) -> dict:
    """台帳と同じ R/AC の ID を持つ仕様（dev の spec-1 を元にする）。"""
    spec = copy.deepcopy(dev_spec(1))
    acs = [a for a in spec["acceptance_criteria"] if a["id"] not in EXTRA_ACS]
    template = next(a for a in spec["acceptance_criteria"] if a["id"] == "A3")
    io_refs = {io.get("id") for io in spec.get("io_defs", [])}
    for ac_id, (r_id, op, io_ref) in EXTRA_ACS.items():
        a = copy.deepcopy(template)
        a.update({"id": ac_id, "requirements": [r_id], "op": op,
                  "io_ref": io_ref if io_ref in io_refs else template["io_ref"],
                  "text": f"WHEN {op} を呼ぶ THE SYSTEM SHALL {ac_id} の振る舞いをする"})
        acs.append(a)
    spec["acceptance_criteria"] = acs
    spec["trace"] = [{"requirement": r, "ac": a, "symbol": f"library_submission.{s}", "test_id": t}
                     for r, a, s, t in trace]
    return spec


class P1TraceRoutesBase(RoutesTestBase):
    def freeze_with(self, spec, tests=TESTS_FULL, code=CODE_OK):
        self.draft()
        self.assertEqual(self.decide().status, 201)
        body = {"spec": spec, "code_files": {"library_submission.py": code},
                "test_files": {"test_lib.py": tests}}
        r = self.student.post(f"/attempts/{self.aid}/freeze", json_body=body, headers=self.h("f1", 1))
        self.assertEqual(r.status, 200, r.text)
        return r.json()

    def trace(self):
        conn = db.connect(self.app.ctx.db_path)
        try:
            return p1_trace(conn, self.aid)
        finally:
            conn.close()


class RequiredPairsTest(unittest.TestCase):
    def test_pairs_come_from_teacher_ledger(self):
        pairs = [(r, a) for r, a, _ in required_pairs(LEDGER)]
        self.assertEqual(pairs, [("R1", "A1"), ("R1", "A6"), ("R2", "A9"), ("R3", "A2"), ("R3", "A4"),
                                 ("R4", "A3"), ("R4", "A7"), ("R5", "A5"), ("R5", "A8")])
        ops = {a: o for _, a, o in required_pairs(LEDGER)}
        self.assertEqual(ops["A2"], frozenset({"borrow", "due_date"}))
        self.assertEqual(ops["A9"], frozenset({"init_library"}))


class EmptyTestRuleTest(unittest.TestCase):
    def fn(self, src):
        return ast.parse(src).body[0]

    def test_empty_bodies(self):
        for src in ("def test_a():\n    pass\n",
                    "def test_a():\n    '''説明だけ'''\n",
                    "def test_a():\n    '''説明'''\n    ...\n",
                    "def test_a(self):\n    x = 1\n    print(x)\n"):
            self.assertTrue(is_empty_test(self.fn(src)), src)

    def test_bodies_with_assert(self):
        for src in ("def test_a():\n    assert 1\n",
                    "def test_a(self):\n    self.assertEqual(1, 1)\n",
                    "def test_a(self):\n    with self.assertRaises(KeyError):\n        {}['x']\n"):
            self.assertFalse(is_empty_test(self.fn(src)), src)


class P1TraceTest(P1TraceRoutesBase):
    def test_all_required_pairs_confirmed(self):
        frozen = self.freeze_with(ledger_spec())
        out = self.trace()
        self.assertEqual(set(out), {"confirmed", "required", "pending", "snapshot_id", "items"})
        self.assertEqual((out["confirmed"], out["required"], out["pending"]), (9, 9, False))
        self.assertEqual(out["snapshot_id"], frozen["snapshot_id"])
        self.assertEqual(out["items"][0], {"r_id": "R1", "ac_id": "A1", "symbol": "library_submission.borrow",
                                           "test_id": "T_borrow_dup", "status": "confirmed"})
        self.assertTrue(all(set(i) == {"r_id", "ac_id", "symbol", "test_id", "status"} for i in out["items"]))

    def test_some_pairs_missing(self):
        trace = [t for t in FULL_TRACE if t[1] != "A7"]                      # A7: trace がない
        trace = [(r, a, "return_book" if a == "A8" else s, t) for r, a, s, t in trace]  # A8: 公開操作が違う
        trace = [(r, a, s, "T_nowhere" if a == "A9" else t) for r, a, s, t in trace]   # A9: テストがない
        tests = TESTS_FULL.replace("        self.assertEqual([], [])\n", "        pass\n")  # A5: 空のテスト
        tests = tests.replace("        self.assertEqual(1, 1)\n", "        print('no check')\n")  # A6: assert なし
        self.freeze_with(ledger_spec(trace), tests=tests)
        out = self.trace()
        self.assertEqual((out["confirmed"], out["required"], out["pending"]), (4, 9, False))
        status = {i["ac_id"]: i["status"] for i in out["items"]}
        self.assertEqual(status, {
            "A1": "confirmed", "A6": "test_empty", "A9": "test_not_found", "A2": "confirmed",
            "A4": "confirmed", "A3": "confirmed", "A7": "trace_absent", "A5": "test_empty",
            "A8": "symbol_not_operation",
        })
        a7 = next(i for i in out["items"] if i["ac_id"] == "A7")
        self.assertEqual((a7["symbol"], a7["test_id"]), (None, None))
        a8 = next(i for i in out["items"] if i["ac_id"] == "A8")
        self.assertEqual(a8["symbol"], "library_submission.return_book")

    def test_ids_must_match_ledger(self):
        spec = ledger_spec()
        # R4 の AC を別の要件に付け替えると、台帳の R4→A3 の対応は取れない
        for a in spec["acceptance_criteria"]:
            if a["id"] == "A3":
                a["requirements"] = ["R5"]
        self.freeze_with(spec)
        status = {i["ac_id"]: i["status"] for i in self.trace()["items"]}
        self.assertEqual(status["A3"], "ac_not_linked_to_requirement")
        self.assertEqual(sum(1 for s in status.values() if s == "confirmed"), 8)

    def test_not_frozen_is_pending(self):
        self.draft()
        out = self.trace()
        self.assertEqual((out["confirmed"], out["required"], out["pending"], out["snapshot_id"]), (0, 9, True, None))
        self.assertTrue(all(i["status"] == "pending" and i["symbol"] is None for i in out["items"]))

    def test_unknown_attempt_is_not_found(self):
        conn = db.connect(self.app.ctx.db_path)
        try:
            with self.assertRaises(NotFound):
                p1_trace(conn, "att_nope")
        finally:
            conn.close()

    def test_deterministic_and_read_only(self):
        self.freeze_with(ledger_spec())
        conn = db.connect(self.app.ctx.db_path)
        try:
            dump = list(conn.iterdump())
            before = conn.total_changes
            first = p1_trace(conn, self.aid)
            second = p1_trace(conn, self.aid)
            self.assertEqual(conn.total_changes, before)
            self.assertEqual(list(conn.iterdump()), dump)
        finally:
            conn.close()
        self.assertEqual(first, second)
        self.assertEqual(self.trace(), first)


if __name__ == "__main__":
    unittest.main()
