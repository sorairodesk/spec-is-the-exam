"""C7 の教材の読み方（カード・台帳の追補・鍵の版・期待値の場所）と、学生に出す欄。C2・古い版は変わらないこと。"""

import json
import unittest

from n1.api.demo import DemoMaterials
from n1.change import eligibility
from n1.change import prediction
from n1.change import publication
from n1.change.materials import CARD_IDS, SELECTABLE_CARDS, ExamMaterials
from n1.contracts import StateConflict
from n1.core import canonical
from n1.runner import suite

from l4_helpers import REPO_ROOT


class C7MaterialsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.demo = DemoMaterials(REPO_ROOT, card="C7")
        cls.mats = ExamMaterials(cls.demo.manifest, cls.demo.resolver)
        old = DemoMaterials(REPO_ROOT)
        cls.old = ExamMaterials(old.manifest, old.resolver)

    def test_c7_is_selectable_but_not_in_the_automatic_order(self):
        self.assertEqual(CARD_IDS, ("C2", "C1", "C6"))
        self.assertIn("C7", SELECTABLE_CARDS)
        self.assertEqual(list(self.mats.cards()), ["C2", "C1", "C6"])
        self.assertEqual(self.mats.card("C7")["card_id"], "C7")
        self.assertNotIn("C7", eligibility.selection_order(self.mats.cards()))

    def test_ledger_addendum_and_key_versions(self):
        ledger = self.mats.ledger()
        keys = eligibility.ledger_keys(ledger, "C7")
        self.assertEqual((keys["change_keys"], keys["keep_keys"]), (["R4", "A3"], ["A2", "A7", "A8"]))
        self.assertEqual(ledger["answer_key_version"], self.old.ledger()["answer_key_version"])
        self.assertEqual(self.mats.key_version("C7"), "K-2026.12.27-1")
        self.assertEqual(self.mats.key_version("C2"), ledger["answer_key_version"])
        self.assertNotIn("C7", self.old.ledger()["cards"])
        self.assertEqual(self.old.key_version("C2"), self.old.ledger()["answer_key_version"])

    def test_addendum_for_another_ledger_is_refused(self):
        mats = ExamMaterials(self.demo.manifest, self.demo.resolver)
        doc = dict(mats._get("ledger/c7.json"))
        doc["base"] = {**doc["base"], "sha256": canonical.sha256({"other": 1})}
        mats._cache["ledger/c7.json"] = doc
        with self.assertRaises(StateConflict):
            mats.ledger()

    def test_c7_is_releasable_with_its_own_card(self):
        import types

        ev = types.SimpleNamespace(approved_by="p1", manifest=self.demo.manifest, selected_card="C7")
        self.assertEqual(publication.check_releasable(ev, self.demo.resolver)["card_id"], "C7")

    def test_prediction_scoring_for_c7(self):
        keys = eligibility.ledger_keys(self.mats.ledger(), "C7")
        full = prediction.score_prediction(["R4", "A3"], ["A2", "A7", "A8"], keys["change_keys"], keys["keep_keys"])
        self.assertEqual(sum(full), 10)
        self.assertLess(sum(prediction.score_prediction(["A2"], ["A9"], keys["change_keys"], keys["keep_keys"])), 10)

    def test_student_card_lists_only_allowed_keys(self):
        card = json.loads(json.dumps(self.mats.card("C7")))
        card["terms"][0]["staff_note"] = "x"
        card["loan_groups"][0]["answer"] = "x"
        out = publication.student_card(card, options_visible=False)
        self.assertEqual({k for t in out["terms"] for k in t}, {"id", "label", "value", "note"})
        self.assertEqual({k for g in out["loan_groups"] for k in g},
                         {"id", "title", "rule", "due", "returned", "fee"})
        self.assertEqual(set(out), {"card_id", "title", "variant", "invariant", "examples", "terms", "loan_groups"})
        c2 = publication.student_card(self.mats.card("C2"), options_visible=False)
        self.assertEqual(set(c2), {"card_id", "title", "variant", "invariant", "examples"})


class C7SuiteTest(unittest.TestCase):
    def test_c7_suite_reads_expected_from_the_indexed_place(self):
        cases = suite.load_suite("c7")
        self.assertEqual(sorted(c.case_id for c in cases),
                         ["C7-F2P-%02d" % i for i in range(1, 7)] + ["C7-P2P-%02d" % i for i in range(1, 9)])
        self.assertEqual({c.expected["answer_key_version"] for c in cases}, {"K-2026.12.27-1"})
        self.assertEqual(len(suite.load_suite("c2")), 8)

    def test_expected_path_stays_inside_materials(self):
        self.assertEqual(suite.expected_ref({}, "c2", "X"), "expected/cases/c2/X.expected.json")
        for bad in ("/etc/passwd", "../x.json", "c7/../../x.json", "c7//x.json", "c7\\x.json", "", None, 1):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                suite.expected_ref({"expected": bad}, "c7", "X")


if __name__ == "__main__":
    unittest.main()
