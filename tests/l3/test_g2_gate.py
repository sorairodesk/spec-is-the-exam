"""G2 の gate_rule 42件（F01–F14 × dev fixture 3）を L0 の期待値と比べる。

期待値（materials/expected/）は読むだけで書き換えない。合わない件は失敗として出す。
"""

from __future__ import annotations

import unittest

from l3helpers import MATERIALS, load_json
from n1.core import canonical
from n1.specgate import parse, run_gate

INDEX = MATERIALS / "expected" / "g2" / "index.v2.json"


def _gate_cases():
    index = load_json(INDEX)
    return [c for c in index["cases"] if c["kind"] == "gate_rule"]


class G2GateTest(unittest.TestCase):
    def test_index_has_42_gate_cases(self):
        self.assertEqual(len(_gate_cases()), 42)

    def test_case_files_match_index_sha(self):
        for c in _gate_cases():
            with self.subTest(case=c["case_id"]):
                self.assertEqual(canonical.sha256(load_json(MATERIALS / c["path"])), c["sha256"])

    def test_gate_matches_expected(self):
        cases = _gate_cases()
        results = {}
        matched, mismatches = 0, []
        for c in cases:
            case = load_json(MATERIALS / c["path"])
            key = (case["fixture_path"], case["phase"], case["ruleset_version"], case["dictionary_version"])
            if key not in results:
                spec_json = load_json(MATERIALS / case["fixture_path"])
                self.assertEqual(canonical.sha256(spec_json), case["fixture_spec_sha"], case["case_id"])
                results[key] = run_gate(parse(spec_json), phase=case["phase"],
                                        ruleset_version=case["ruleset_version"],
                                        dictionary_version=case["dictionary_version"])
            rule = next(r for r in results[key]["rules"] if r["rule_id"] == case["rule_id"])
            got = {k: rule[k] for k in case["compare"]}
            want = {k: case["expected"][k] for k in case["compare"]}
            if got == want:
                matched += 1
            else:
                mismatches.append((case["case_id"], want, got))
        print(f"\nG2 gate_rule: {matched}/{len(cases)} 一致")
        for case_id, want, got in mismatches:
            print(f"  不一致 {case_id}: 期待 {want} / 実際 {got}")
        self.assertEqual(mismatches, [])
        self.assertEqual(matched, 42)


if __name__ == "__main__":
    unittest.main()
