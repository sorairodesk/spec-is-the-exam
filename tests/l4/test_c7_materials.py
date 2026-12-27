"""C7（延滞料の導入）の教材資産の検査。

期待値は materials/tools の教師モデルと手書きの表で確かめる。参照実装と学生テストは
バイト列・文字列として読むだけで、import も exec もしない。
"""

import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path

from n1.core import canonical
from n1.generation.provider import ReplayProvider
from n1.mutation import load_template, transforms as T
from n1.mutation.template import directory_reader
from n1.specgate import assets as gate_assets
from n1.specgate.gate import run_gate
from n1.specgate.spec import parse

ROOT = Path(__file__).resolve().parents[2]
MAT = ROOT / "materials"
sys.path.insert(0, str(MAT / "tools"))

import case_defs as cd  # noqa: E402
import case_defs_c7 as c7  # noqa: E402
from teacher_model import C7, P1, simulate  # noqa: E402

BASE = "d64db87"
KEY = "K-2026.12.27-1"
TEMPLATE_ID = "MUT-C7-A3-01"


def read(rel):
    return (MAT / rel).read_bytes()


def load(rel):
    return json.loads(read(rel).decode("utf-8"))


def c7_items(suite):
    return [e for e in load("cases/index.v3.json")["suites"][suite] if e["card"] == "C7"]


class IndexTest(unittest.TestCase):
    def test_v3_keeps_v2_and_adds_c7(self):
        v2, v3 = load("cases/index.v2.json"), load("cases/index.v3.json")
        for suite, items in v2["suites"].items():
            self.assertEqual(v3["suites"][suite][:len(items)], items, suite)
            self.assertFalse(any("expected" in e for e in items))
        self.assertEqual(set(v3["suites"]) - set(v2["suites"]), {"c7"})
        self.assertEqual([e["case_id"] for e in c7_items("c7")], [c[0] for c in c7.CASES])
        self.assertEqual([e["case_id"] for e in c7_items("mutation")],
                         ["%s-%s" % (TEMPLATE_ID, r) for r in ("YES", "NO", "WITNESS")])
        self.assertEqual(v3["total"], v2["total"] + 17)

    def test_case_and_expected_shape(self):
        for suite in ("c7", "mutation"):
            for e in c7_items(suite):
                with self.subTest(case=e["case_id"]):
                    script = load("cases/%s/%s.case.json" % (suite, e["case_id"]))
                    self.assertEqual(e["expected"], "c7/expected/cases/%s/%s.expected.json" % (suite, e["case_id"]))
                    expected = load(e["expected"])
                    self.assertEqual((script["case_id"], script["purpose"], script["card"], script["ac_ids"]),
                                     (e["case_id"], e["purpose"], "C7", e["ac_ids"]))
                    self.assertEqual((expected["case_id"], expected["answer_key_version"]), (e["case_id"], KEY))
                    self.assertEqual(len(expected["steps"]), len(script["steps"]))


class ModelTest(unittest.TestCase):
    def test_contract_table(self):
        counts = {"F2P": 0, "P2P": 0}
        for e in c7_items("c7"):
            with self.subTest(case=e["case_id"]):
                steps = load("cases/c7/%s.case.json" % e["case_id"])["steps"]
                expected = load(e["expected"])["steps"]
                self.assertEqual(simulate(steps, C7), expected)
                if e["purpose"] == "F2P":
                    self.assertNotEqual(simulate(steps, P1), expected)
                else:
                    self.assertEqual(simulate(steps, P1), expected)
                counts[e["purpose"]] += 1
        self.assertEqual(counts, {"F2P": 6, "P2P": 8})

    def test_fee_values(self):
        def fees(case_id):
            steps = load("c7/expected/cases/c7/%s.expected.json" % case_id)["steps"]
            return [s["value"]["fee_yen"] for s in steps
                    if s["kind"] == "return" and isinstance(s["value"], dict) and "fee_yen" in s["value"]]

        self.assertEqual({c: fees(c) for c in ("C7-F2P-01", "C7-F2P-02", "C7-F2P-03", "C7-F2P-04", "C7-F2P-05",
                                               "C7-F2P-06", "C7-P2P-01", "C7-P2P-02", "C7-P2P-03", "C7-P2P-04")},
                         {"C7-F2P-01": [200], "C7-F2P-02": [100], "C7-F2P-03": [1000], "C7-F2P-04": [900],
                          "C7-F2P-05": [0, 200], "C7-F2P-06": [0, 200], "C7-P2P-01": [0], "C7-P2P-02": [0],
                          "C7-P2P-03": [0], "C7-P2P-04": [0]})

    def test_p1_contract_is_unchanged_under_c7(self):
        for case_id, _, _, steps in cd.P1_CONTRACT:
            with self.subTest(case=case_id):
                self.assertEqual(simulate(steps, C7), simulate(steps, P1))


class MutationTest(unittest.TestCase):
    def setUp(self):
        self.doc = load("mutation/templates/%s.json" % TEMPLATE_ID)

    def test_template_is_valid(self):
        t = load_template(self.doc, directory_reader(MAT))
        self.assertEqual((t.card, t.ac_id, t.target_op, t.slot_order), ("C7", "A3", "return_book", ("YES", "NO")))
        self.assertEqual(t.q2["yes_key"], [200])
        self.assertEqual(t.q2["no_key"], [200])
        self.assertEqual(t.q3["accepted"], {"yes": ["O10"], "no": ["O10"]})

    def test_yes_no_witness(self):
        mutant = C7.with_mut("fee_initial")
        want = {"YES": (0, 200), "NO": (200, 200), "WITNESS": (0, 400)}
        for role, fees in want.items():
            with self.subTest(role=role):
                steps = load("cases/mutation/%s-%s.case.json" % (TEMPLATE_ID, role))["steps"]
                exp = load("c7/expected/cases/mutation/%s-%s.expected.json" % (TEMPLATE_ID, role))
                self.assertEqual(simulate(steps, C7), exp["steps"])
                self.assertEqual(simulate(steps, mutant), exp["x_mutant_steps"])
                self.assertEqual((exp["steps"][-1]["value"]["fee_yen"],
                                  exp["x_mutant_steps"][-1]["value"]["fee_yen"]), fees)

    def test_position_is_unique(self):
        tr = self.doc["ast_transform"]
        spec = T.compile_transform(tr["kind"], tr["from"], tr["to"])
        files = {"library_submission.py": read("reference/c7/library_submission.py")}
        found = T.locate(spec, files)
        self.assertEqual([m.qualname for m in found.matches], ["init_library"])
        self.assertIsNotNone(T.mutate_files(spec, files))

    def test_shared_templates_apply_to_c7_reference(self):
        files = {"library_submission.py": read("reference/c7/library_submission.py")}
        for tid in ("MUT-SH-A1-01", "MUT-SH-A5-01", "MUT-SH-A7-01"):
            with self.subTest(template=tid):
                tr = load("mutation/templates/%s.v3.json" % tid)["ast_transform"]
                spec = T.compile_transform(tr["kind"], tr["from"], tr["to"])
                self.assertEqual(len(T.locate(spec, files).matches), 1)

    def test_q3_pool_extends_v2(self):
        v2, pool = load("mutation/q3-pool.v2.json"), load("mutation/q3-pool-c7.json")
        self.assertEqual(pool["options"][:-1], v2["options"])
        self.assertEqual(pool["options"][-1], c7.Q3_NEW_OPTION)


class StaffAndDemoTest(unittest.TestCase):
    def test_ledger_and_oral(self):
        ledger = load("ledger/c7.json")
        base = load("ledger/teacher-ledger.json")
        self.assertEqual(ledger["base"]["sha256"], canonical.sha256(base))
        self.assertEqual(ledger["cards"]["C7"], {
            "change_keys": ["R4", "A3"], "keep_keys": ["A2", "A7", "A8"],
            "options_presented": base["cards"]["C1"]["options_presented"]})
        v2, v3 = load("oral/oral-bank.v2.json"), load("oral/oral-bank.v3.json")
        for card, body in v2["cards"].items():
            self.assertEqual(v3["cards"][card], body)
        self.assertEqual(v3["cards"]["C7"]["clause_id"], "C7-A3")

    def test_demo_spec_and_replay(self):
        spec = load("fixtures/demo/spec-c7-p2.json")
        a = gate_assets.default()
        gate = run_gate(parse(spec), phase="p2", ruleset_version=a.ruleset_version,
                        dictionary_version=a.dictionary_version)
        self.assertEqual([r["rule_id"] for r in gate["rules"] if r["status"] != "pass"], [])
        got = ReplayProvider(MAT / "generation" / "replay").generate(spec, attempt_id="a", phase="P2", request_id="r")
        self.assertEqual((got.replay_id, got.match), ("replay-demo-c7-p2", "spec_sha"))
        self.assertEqual(got.files["library_submission.py"].encode("utf-8"),
                         read("reference/c7/library_submission.py"))
        test = got.test_files["test_library_submission.py"]
        for row in spec["trace"]:
            self.assertIn("def test_%s(self)" % row["test_id"], test)

    def test_manifest_lists_c7_as_staff(self):
        manifest = load("MANIFEST-ASSETS.json")
        self.assertEqual(manifest["answer_key_version"], KEY)
        entries = {e["path"]: e for e in manifest["entries"]}
        paths = ["cards/C7.json", "reference/c7/library_submission.py", "ledger/c7.json",
                 "cases/index.v3.json", "oral/oral-bank.v3.json", "mutation/templates/%s.json" % TEMPLATE_ID]
        paths += [e["expected"] for s in ("c7", "mutation") for e in c7_items(s)]
        for path in paths:
            with self.subTest(path=path):
                e = entries[path]
                self.assertEqual(e["visibility"], "staff")
                sha = (canonical.sha256(load(path)) if e["x_hash_basis"] == "canonical_json"
                       else hashlib.sha256(read(path)).hexdigest())
                self.assertEqual(e["sha256"], sha)
        self.assertEqual(entries["cases/index.v3.json"]["version"], "3")


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT)] + list(args), capture_output=True, text=True)


@unittest.skipUnless(git("cat-file", "-e", BASE + "^{commit}").returncode == 0, "分岐元の commit がない")
class FrozenAssetsTest(unittest.TestCase):
    def test_existing_assets_are_unchanged(self):
        """分岐元にあった教材のうち、凍結した資産は1バイトも変わらない。expected/ には何も足さない。"""
        old = git("ls-tree", "-r", "--name-only", BASE, "--", "materials/expected", "materials/cases",
                  "materials/ledger", "materials/mutation", "materials/oral", "materials/reference",
                  "materials/cards", "materials/fixtures", "materials/generation").stdout.split()
        self.assertGreater(len(old), 100)
        self.assertEqual(git("diff", "--name-only", BASE, "--", *old).stdout, "")
        self.assertEqual(git("diff", "--name-only", BASE, "--", "materials/expected").stdout, "")
        self.assertEqual(git("status", "--porcelain", "--", "materials/expected").stdout, "")


if __name__ == "__main__":
    unittest.main()
