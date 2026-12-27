"""仕様ゲートの単体テスト（解析、版、正規化と位置、形式率、draft 段階）。"""

from __future__ import annotations

import copy
import unittest

from l3helpers import MATERIALS, dev_spec, load_json
from n1.contracts import InvalidRequest
from n1.specgate import GATE_LABEL, format_rate, load_assets, parse, run_gate
from n1.specgate.textscan import scan_terms

ASSETS = load_assets()
RV, DV = ASSETS.ruleset_version, ASSETS.dictionary_version


def gate(spec_json, phase="p1"):
    return run_gate(parse(spec_json), phase=phase, ruleset_version=RV, dictionary_version=DV)


def rule(result, rid):
    return next(r for r in result["rules"] if r["rule_id"] == rid)


class AssetsTest(unittest.TestCase):
    def test_versions_come_from_l0_assets(self):
        ruleset = load_json(MATERIALS / "rules" / "ruleset.json")
        dictionary = load_json(MATERIALS / "rules" / "ambiguity-dict.json")
        self.assertEqual(RV, ruleset["ruleset_version"])
        self.assertEqual(DV, dictionary["dictionary_version"])

    def test_parameters_are_read_from_assets(self):
        # F02 の正規表現2つと合致率、F10 の ID 形式、形式率の分母を資産から読めている
        self.assertEqual(len(ASSETS.ears_patterns), 2)
        self.assertEqual((ASSETS.ears_min_rate.numerator, ASSETS.ears_min_rate.denominator), (4, 5))
        self.assertIn("(T|C)-[A-Za-z0-9_]+", ASSETS.id_pattern.pattern)
        m8 = load_json(MATERIALS / "rules" / "m8-rules.json")
        self.assertEqual(list(ASSETS.format_rate_rule_ids), m8["p2_3_resolution"]["denominator_rule_ids"])
        self.assertEqual(ASSETS.normalization_form, "NFKC")

    def test_rule_order_and_shape(self):
        result = gate(dev_spec(1))
        self.assertEqual([r["rule_id"] for r in result["rules"]], ["F%02d" % i for i in range(1, 15)])
        for r in result["rules"]:
            self.assertEqual(set(r), {"rule_id", "status", "locations", "evidence", "suggestion"})
            self.assertIn(r["status"], ("pass", "missing", "flag", "na"))
        self.assertEqual(set(result), {"rules", "ruleset_version", "dictionary_version", "format_rate"})
        self.assertEqual(GATE_LABEL, "Format gate, not a grade.")

    def test_no_total_score(self):
        result = gate(dev_spec(2))
        for key in ("score", "total", "grade", "total_score"):
            self.assertNotIn(key, result)

    def test_version_mismatch_is_rejected(self):
        with self.assertRaises(InvalidRequest):
            run_gate(parse(dev_spec(1)), phase="p1", ruleset_version="F-0", dictionary_version=DV)
        with self.assertRaises(InvalidRequest):
            run_gate(parse(dev_spec(1)), phase="p1", ruleset_version=RV, dictionary_version="D-0")
        with self.assertRaises(InvalidRequest):
            run_gate(parse(dev_spec(1)), phase="p9", ruleset_version=RV, dictionary_version=DV)


class ParseTest(unittest.TestCase):
    def test_missing_tables_default_to_empty(self):
        doc = parse({"schema": "n1.spec/v1", "fields": {"purpose": "x"}})
        self.assertEqual(doc.fields["io"], "")
        self.assertEqual(doc.requirements, [])
        self.assertEqual(doc["revision"], {"parent_spec_sha": None, "note": ""})

    def test_shape_errors_are_422(self):
        bad = [
            [],
            {"schema": "n1.spec/v2", "fields": {}},
            {"fields": {"purpose": "x", "extra": "y"}},
            {"fields": {"purpose": 1}},
            {"fields": {}, "requirements": {}},
            {"fields": {}, "requirements": [{"text": "no id"}]},
            {"fields": {}, "acceptance_criteria": [{"id": "A1", "requirements": "R1"}]},
            {"fields": {}, "unknown": []},
            {"fields": {}, "out_of_scope": [1]},
        ]
        for doc in bad:
            with self.subTest(doc=doc):
                with self.assertRaises(InvalidRequest):
                    parse(doc)

    def test_duplicate_ids_parse_and_flag_blocking(self):
        spec = dev_spec(1)
        spec["requirements"].append(dict(spec["requirements"][0]))
        result = gate(spec)
        f13 = rule(result, "F13")
        self.assertEqual(f13["status"], "flag")
        self.assertTrue(f13["evidence"]["blocking"])


class PhaseAndRateTest(unittest.TestCase):
    def test_draft_phase_marks_f01_f14_na(self):
        result = gate({"fields": {"purpose": "貸出を管理する"}}, phase="draft")
        self.assertEqual(rule(result, "F01")["status"], "na")
        self.assertEqual(rule(result, "F14")["status"], "na")

    def test_format_rate_counts_denominator_rules_without_na(self):
        result = gate(dev_spec(1))
        self.assertEqual(result["format_rate"], {"num": 10, "den": 10})
        result2 = gate(dev_spec(2))
        # dev-2: 分母の規則で pass なし、F11 は na
        statuses = {r["rule_id"]: r["status"] for r in result2["rules"]}
        den = [rid for rid in ASSETS.format_rate_rule_ids if statuses[rid] != "na"]
        num = [rid for rid in den if statuses[rid] == "pass"]
        self.assertEqual(result2["format_rate"], {"num": len(num), "den": len(den)})
        self.assertNotIn("F11", den)

    def test_format_rate_none_when_denominator_empty(self):
        rules = [{"rule_id": rid, "status": "na"} for rid in ASSETS.format_rate_rule_ids]
        self.assertIsNone(format_rate(rules, ASSETS))

    def test_ambiguity_alone_does_not_change_format_rate(self):
        spec = dev_spec(1)
        base = gate(spec)["format_rate"]
        spec2 = copy.deepcopy(spec)
        spec2["fields"]["purpose"] += " 必要に応じて適切に扱う。"
        result = gate(spec2)
        self.assertEqual(rule(result, "F06")["status"], "flag")
        self.assertEqual(result["format_rate"], base)


class PositionTest(unittest.TestCase):
    def test_positions_refer_to_original_text_after_nfkc(self):
        entries = [{"lang": "en", "term": "usually", "id": "x"}]
        text = "ab Ｕｓｕａｌｌｙ cd"
        hits = scan_terms(text, entries)
        self.assertEqual([(s, e) for s, e, _ in hits], [(3, 10)])
        self.assertEqual(text[3:10], "Ｕｓｕａｌｌｙ")

    def test_positions_survive_crlf_and_combining_marks(self):
        entries = [{"lang": "ja", "term": "適切に", "id": "x"}]
        text = "が\r\nを適切に"
        hits = scan_terms(text, entries)
        self.assertEqual(len(hits), 1)
        s, e, _ = hits[0]
        self.assertEqual(text[s:e], "適切に")

    def test_english_word_boundary_and_longest_match(self):
        entries = [{"lang": "en", "term": "it", "id": "a"}, {"lang": "en", "term": "the above", "id": "b"}]
        hits = scan_terms("Edit it; see The Above.", entries)
        self.assertEqual([("Edit it; see The Above."[s:e]) for s, e, _ in hits], ["it", "The Above"])

    def test_f06_suggestion_comes_from_dictionary(self):
        spec = dev_spec(1)
        spec["fields"]["purpose"] = "必要に応じて貸出を扱う。"
        f06 = rule(gate(spec), "F06")
        self.assertEqual(f06["status"], "flag")
        self.assertEqual(f06["locations"], [{"path": "fields.purpose", "start": 0, "end": 6}])
        entry = next(e for e in ASSETS.entries if e["term"] == "必要に応じて")
        self.assertIn(entry["suggestion"], f06["suggestion"])


if __name__ == "__main__":
    unittest.main()
