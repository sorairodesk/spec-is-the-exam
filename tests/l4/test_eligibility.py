"""G2-ELIG-C2/C1/C6：適格＋影響集合の 3 件を、固定した期待値（index.v2.json）と照合する。

期待値は読み取り専用。まず期待値ファイルの正規 JSON の SHA が index.v2.json と一致することを確かめ、
次に、マニフェストの entry から SHA を照合して読んだカード・台帳・テンプレートで計算した結果全体と比べる。
"""

import copy
import json
import unittest

from n1.change import eligibility
from n1.change.materials import CARD_IDS, ExamMaterials, MaterialsResolver
from n1.contracts import StateConflict
from n1.core import canonical

from l4_helpers import MATERIALS, l4_manifest, read_json


def g2_index_entries(kind: str) -> list[dict]:
    index = read_json("expected/g2/index.v2.json")
    return [c for c in index["cases"] if c["kind"] == kind]


class EligibilityG2Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        mats = ExamMaterials(l4_manifest(), MaterialsResolver())
        cls.cards = mats.cards()
        cls.ledger = mats.ledger()
        cls.templates = mats.templates()

    def test_index_has_three_elig_cases(self):
        cases = g2_index_entries("eligibility_change_set")
        self.assertEqual(sorted(c["case_id"] for c in cases), ["G2-ELIG-C1", "G2-ELIG-C2", "G2-ELIG-C6"])

    def test_g2_elig_cases_match_expected(self):
        matched = []
        for case in g2_index_entries("eligibility_change_set"):
            with self.subTest(case=case["case_id"]):
                expected = json.loads((MATERIALS / case["path"]).read_text(encoding="utf-8"))
                self.assertEqual(canonical.sha256(expected), case["sha256"], "期待値ファイルが index と一致しない")
                actual = eligibility.eligibility_case(expected["card"], self.cards, self.ledger, self.templates)
                self.assertEqual(actual, expected)
                matched.append(case["case_id"])
        self.assertEqual(len(matched), 3)

    def test_selection_is_first_eligible_in_fixed_order(self):
        self.assertEqual(eligibility.selection_order(self.cards), ["C2", "C1", "C6"])
        self.assertEqual(eligibility.select_card(self.cards, self.ledger, self.templates), "C2")

    def test_ineligible_card_is_skipped(self):
        cards = copy.deepcopy(self.cards)
        cards["C2"]["eligibility"]["i_in_announced_area"] = False
        self.assertFalse(eligibility.evaluate(cards["C2"], self.ledger, self.templates)["eligible"])
        self.assertEqual(eligibility.select_card(cards, self.ledger, self.templates), "C1")

    def test_ledger_edge_must_match_change_keys(self):
        cards = copy.deepcopy(self.cards)
        cards["C1"]["eligibility"]["ii_ledger_edge"]["edges"] = ["R4"]  # AC がない
        self.assertFalse(eligibility.evaluate(cards["C1"], self.ledger, self.templates)["ii"])
        cards["C1"]["eligibility"]["ii_ledger_edge"]["edges"] = ["R4", "A9"]  # A9 は R4 の AC ではない
        self.assertFalse(eligibility.evaluate(cards["C1"], self.ledger, self.templates)["ii"])

    def test_responsibilities_must_be_one_or_two(self):
        cards = copy.deepcopy(self.cards)
        flag = cards["C6"]["eligibility"]["iii_public_api_kept_responsibilities"]
        flag["responsibilities"] = ["A", "B", "C"]
        flag["count"] = 3
        self.assertFalse(eligibility.evaluate(cards["C6"], self.ledger, self.templates)["iii"])

    def test_missing_yes_no_template_fails_iv(self):
        templates = {k: v for k, v in self.templates.items() if k != "MUT-C6-A4-01"}
        self.assertFalse(eligibility.evaluate(self.cards["C6"], self.ledger, templates)["iv"])

    def test_no_eligible_card_returns_none(self):
        cards = copy.deepcopy(self.cards)
        for c in CARD_IDS:
            cards[c]["eligibility"]["eligible"] = False
        self.assertIsNone(eligibility.select_card(cards, self.ledger, self.templates))


class MaterialsTest(unittest.TestCase):
    def test_tampered_asset_is_rejected(self):
        resolver = MaterialsResolver()

        def tampered(ref):
            data = resolver(ref)
            if ref.endswith("cards/C2.json"):
                doc = json.loads(data)
                doc["affected_acs"] = ["A1"]
                return json.dumps(doc).encode()
            return data

        with self.assertRaises(StateConflict):
            ExamMaterials(l4_manifest(), tampered).card("C2")

    def test_missing_entry_is_rejected(self):
        body = l4_manifest()
        body["entries"] = [e for e in body["entries"] if e["item_id"] != "ledger/teacher-ledger.json"]
        with self.assertRaises(StateConflict):
            ExamMaterials(body, MaterialsResolver()).ledger()

    def test_path_outside_materials_is_not_read(self):
        resolver = MaterialsResolver()
        self.assertIsNone(resolver("path:materials/../src/n1/__init__.py"))
        self.assertIsNone(resolver("path:docs/plan/interfaces.md"))


if __name__ == "__main__":
    unittest.main()
