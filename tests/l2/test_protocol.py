"""podman を使わない回帰試験。識別子（P1-7）、構造化チャネルの検査（P1-8、P1-9）、台本の符号化（P1-14）。

ハーネス（runner/harness/main.py）はホストのコードで、学生コードではない。台本の符号化の純粋関数だけを
ここで呼ぶ。
"""
import base64
import importlib.util
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, os.path.join(ROOT, "src"))

from n1.runner import run_cases, supervisor  # noqa: E402
from n1.runner._types import RunMeta  # noqa: E402


def _load_harness():
    sys.dont_write_bytecode = True  # runner/harness/ に __pycache__ を作らない（イメージに入るため）
    spec = importlib.util.spec_from_file_location("n1_harness_main", os.path.join(ROOT, "runner", "harness", "main.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


harness = _load_harness()

B64 = base64.b64encode(b"").decode()
RUN, RN = "run-1", "rn"
NONCES = {"C1": "n1", "C2": "n2"}


def case_line(cid="C1", run_id=RUN, nonce=None, result=None, typ="case"):
    r = result if result is not None else {
        "outcome": "completed", "wall_ms": 5, "stdout_b64": B64, "stderr_b64": B64,
        "steps": [{"index": 0, "kind": "return", "value": 1, "exception": None}]}
    return json.dumps({"type": typ, "run_id": run_id, "case_id": cid,
                       "request_nonce": NONCES.get(cid, "x") if nonce is None else nonce, "result": r})


def summary_line(run_id=RUN, run_nonce=RN, **kw):
    s = {"type": "summary", "run_id": run_id, "run_nonce": run_nonce, "cases_run": 1, "oom_kill": 0,
         "cgroup_cpu_usage_usec": 1000, "children_cpu_ms": 1, "self_cpu_ms": 1}
    s.update(kw)
    return json.dumps(s)


def chan(*lines):
    return ("\n".join(lines) + "\n").encode()


class SafeIdTest(unittest.TestCase):
    """P1-7。"""

    def test_is_safe_id(self):
        for ok in ("C-1", "a.b_c", "x" * 128):
            self.assertTrue(supervisor.is_safe_id(ok), ok)
        for bad in ("../evil", "..", ".", "a/b", "a\\b", "", "x" * 129, "a b", "é", None, 3, "a..b"):
            self.assertFalse(supervisor.is_safe_id(bad), bad)

    def test_safe_join(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(supervisor.safe_join(d, "C1.stdout").startswith(os.path.realpath(d)))
            for bad in ("../x", "/etc/passwd", "a/../../x"):
                with self.assertRaises(ValueError):
                    supervisor.safe_join(d, bad)

    def test_run_cases_rejects_unsafe_ids_before_launch(self):
        old = supervisor.IMAGE
        supervisor.IMAGE = "localhost/n1-must-not-be-used:none"
        try:
            sc = {"schema": "n1.case/v1", "purpose": "F2P", "card": None, "ac_ids": [], "steps": []}
            with self.assertRaises(ValueError):
                run_cases(code_files={}, case_scripts=[dict(sc, case_id="../../escape")],
                          limits_id="L-2026.12.22-2", run_meta=RunMeta("ok-run"))
            with self.assertRaises(ValueError):
                run_cases(code_files={}, case_scripts=[dict(sc, case_id="C1")],
                          limits_id="L-2026.12.22-2", run_meta=RunMeta("../run"))
            with self.assertRaises(ValueError):
                run_cases(code_files={}, case_scripts=[dict(sc, case_id="C1"), dict(sc, case_id="C1")],
                          limits_id="L-2026.12.22-2", run_meta=RunMeta("ok-run"))
        finally:
            supervisor.IMAGE = old


class ParseChannelTest(unittest.TestCase):
    """P1-8（run_id・case_id・nonce の照合）、P1-9（スキーマ検証、監督は落ちない）。"""

    def parse(self, data):
        return supervisor.parse_channel(data, RUN, NONCES, RN)

    def test_good(self):
        p = self.parse(chan(case_line(), summary_line()))
        self.assertIn("C1", p["results"])
        self.assertEqual(p["malformed"], set())
        self.assertIsNotNone(p["summary"])

    def test_other_run_id_is_malformed(self):
        p = self.parse(chan(case_line(run_id="run-OTHER"), summary_line()))
        self.assertIn("C1", p["malformed"])
        self.assertNotIn("C1", p["results"])

    def test_wrong_nonce_is_malformed(self):
        p = self.parse(chan(case_line(nonce="n2"), summary_line()))
        self.assertIn("C1", p["malformed"])

    def test_unknown_case_id_ignored(self):
        p = self.parse(chan(case_line(cid="C9"), summary_line()))
        self.assertEqual(p["results"], {})
        self.assertIn("unknown case_id", p["problems"])

    def test_duplicate_is_malformed(self):
        p = self.parse(chan(case_line(), case_line(), summary_line()))
        self.assertIn("C1", p["malformed"])
        self.assertNotIn("C1", p["results"])

    def test_bad_shapes_are_malformed(self):
        base = {"outcome": "completed", "wall_ms": 1, "stdout_b64": B64, "stderr_b64": B64}
        bad_results = [
            dict(base, steps=[{}]),                                                    # steps: [{}]
            dict(base, steps=[{"index": 1, "kind": "return", "value": 1, "exception": None}]),
            dict(base, steps=[{"index": 0, "kind": "return", "value": 1.5, "exception": None}]),
            dict(base, steps=[{"index": 0, "kind": "raise", "value": None, "exception": ""}]),
            dict(base, steps=[{"index": 0, "kind": "state", "value": 1, "exception": None}]),
            dict(base, steps=[{"index": 0, "kind": "teleport", "value": None, "exception": None}]),
            dict(base, steps="nope"),
            dict(base, steps=[], outcome="passed"),
            dict(base, steps=[], wall_ms=-1),
            dict(base, steps=[], stdout_b64="***"),
            dict(base, steps=[], extra_key=1),
            {"outcome": "case_timeout", "wall_ms": 1, "stdout_b64": B64, "stderr_b64": B64,
             "steps": [{"index": 0, "kind": "return", "value": 1, "exception": None}]},
            [],
        ]
        for r in bad_results:
            p = self.parse(chan(case_line(result=r), summary_line()))
            self.assertIn("C1", p["malformed"], r)

    def test_garbage_does_not_raise(self):
        data = b"\xff\xfe\n[1,2]\n{\"type\":\"case\",\"case_id\":5}\nnull\n" + b"{" * 5000 + b"\n" + \
            chan(case_line(cid="C2"), summary_line())
        p = self.parse(data)
        self.assertIn("C2", p["results"])
        self.assertIsNotNone(p["summary"])

    def test_bad_or_duplicate_summary(self):
        self.assertIsNone(self.parse(chan(case_line(), summary_line(run_nonce="zz")))["summary"])
        self.assertIsNone(self.parse(chan(case_line(), summary_line(run_id="r2")))["summary"])
        self.assertIsNone(self.parse(chan(case_line(), summary_line(cases_run="1")))["summary"])
        self.assertIsNone(self.parse(chan(case_line(), summary_line(), summary_line()))["summary"])
        self.assertIsNone(self.parse(chan(case_line()))["summary"])


class EncodeStepTest(unittest.TestCase):
    """P1-14（要素ごとの $raw）と、台本の不正の扱い。"""

    def test_raw_element_in_copies_is_passed_as_is(self):
        step = {"call": "init_library", "args": {"copies": [{"$raw": "bad"}, {"copy_id": "B1", "period_days": None}],
                                                 "borrowers": [], "initial_loans": [{"$raw": 7}]}}
        call, wire, bind = harness.encode_step(step, {})
        self.assertEqual(wire["copies"], ["list", [["v", "bad"], ["new", "CopySpec",
                                                                   {"copy_id": ["v", "B1"], "period_days": ["v", None]}]]])
        self.assertEqual(wire["initial_loans"], ["list", [["v", 7]]])

    def test_whole_raw(self):
        _, wire, _ = harness.encode_step({"call": "f", "args": {"copies": {"$raw": "x"}}}, {})
        self.assertEqual(wire["copies"], ["v", "x"])

    def test_dates_and_refs(self):
        _, wire, _ = harness.encode_step({"call": "f", "args": {"on": "2026-12-01", "s": "$S", "l": "$L.loan_id"}},
                                         {"S": 0, "L": 1})
        self.assertEqual(wire, {"on": ["date", "2026-12-01"], "s": ["ref", 0, None], "l": ["ref", 1, "loan_id"]})

    def test_script_errors(self):
        for step in ({"call": "f", "args": {"s": "$NOPE"}}, {"call": "f", "args": {"d": "2026-02-30"}},
                     {"call": "f", "args": {"s": "$../x"}}, {"call": "__import__", "args": {}},
                     {"call": "f", "args": {"a b": 1}}, {"call": "f", "bind": "x y"}, {}, []):
            with self.assertRaises(harness.ScriptError, msg=step):
                harness.encode_step(step, {})

    def test_observation_shape(self):
        ok = {"t": "x", "kind": "return", "value": [1, "a"], "exception": None}
        self.assertEqual(harness.observation(0, ok)["value"], [1, "a"])
        for bad in ({"t": "x", "kind": "return", "value": 1.5, "exception": None},
                    {"t": "x", "kind": "raise", "value": None, "exception": "a b"},
                    {"t": "x", "kind": "state", "value": 1, "exception": None},
                    {"t": "x", "kind": "return", "value": 1, "exception": None, "extra": 1}):
            with self.assertRaises(harness.ProtocolError):
                harness.observation(0, bad)


if __name__ == "__main__":
    unittest.main()
