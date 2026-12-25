"""仕様の版の比較（n1.web.spec_compare）の単体テスト。画面にも DB にも触れない。"""

import unittest

from n1.web import spec_compare as sc


def spec(requirements=(), checks=()):
    return {"requirements": list(requirements), "acceptance_criteria": list(checks)}


def req(ref, text, **extra):
    return {"id": ref, "text": text, "stability": "stable", "ops": ["borrow"], **extra}


class CompareSpecsTest(unittest.TestCase):
    def test_number_change_is_a_before_after_pair_with_unit(self):
        a = spec([req("R3", "The due date is set from the loan days (14 days).")])
        b = spec([req("R3", "The due date is set from the loan days (21 days).")])
        (change,) = sc.compare_specs(a, b).changes
        self.assertEqual((change.ref, change.status, change.kind), ("R3", sc.CHANGED, sc.RULE))
        self.assertEqual(change.segments, (sc.Segment(sc.REPLACE, "14 days", "21 days"),))

    def test_added_sentence_is_an_insert(self):
        a = spec([req("R3", "Due date (14 days).")])
        b = spec([req("R3", "Due date (14 days). Fixed dates do not change.")])
        (change,) = sc.compare_specs(a, b).changes
        self.assertEqual([s.kind for s in change.segments], [sc.INSERT])
        self.assertEqual(change.segments[0].after, "Fixed dates do not change.")

    def test_unchanged_are_counted_by_kind_and_not_listed_as_changes(self):
        a = spec([req("R1", "one"), req("R2", "two")], [{"id": "A1", "text": "x", "op": "borrow"}])
        result = sc.compare_specs(a, a)
        self.assertEqual(result.changes, ())
        self.assertEqual(len(result.unchanged_of(sc.RULE)), 2)
        self.assertEqual(len(result.unchanged_of(sc.CHECK)), 1)

    def test_added_and_removed_rules(self):
        a = spec([req("R1", "one"), req("R2", "two")])
        b = spec([req("R1", "one"), req("R9", "nine")])
        result = {c.ref: c for c in sc.compare_specs(a, b).changes}
        self.assertEqual(result["R9"].status, sc.ADDED)
        self.assertEqual(result["R9"].after_text, "nine")
        self.assertEqual(result["R2"].status, sc.REMOVED)
        self.assertEqual(result["R2"].before_text, "two")

    def test_stability_and_ops_changes_are_field_segments(self):
        a = spec([req("R1", "same")])
        b = spec([req("R1", "same", stability="volatile", ops=["borrow", "return_book"])])
        (change,) = sc.compare_specs(a, b).changes
        fields = {s.field: (s.before, s.after) for s in change.segments}
        self.assertEqual(fields, {"ops": ("borrow", "borrow, return_book"), "stability": ("stable", "volatile")})

    def test_check_with_only_non_text_change_is_reported(self):
        a = spec(checks=[{"id": "A2", "text": "t", "expected": {"days": 14}}])
        b = spec(checks=[{"id": "A2", "text": "t", "expected": {"days": 21}}])
        (change,) = sc.compare_specs(a, b).changes
        self.assertEqual(change.kind, sc.CHECK)
        self.assertEqual(change.segments[0].field, "details")

    def test_very_different_text_falls_back_to_whole_sentences(self):
        (change,) = sc.compare_specs(spec([req("R1", "alpha beta gamma delta")]),
                                     spec([req("R1", "one two three four five")])).changes
        self.assertEqual(change.segments, (sc.Segment(sc.REPLACE, "alpha beta gamma delta", "one two three four five"),))

    def test_unreadable_input_is_empty(self):
        for bad in (None, "text", {}, {"requirements": "x"}, {"requirements": [1, {"text": "no id"}]}):
            result = sc.compare_specs(bad, bad)
            self.assertEqual((result.changes, result.unchanged), ((), ()))

    def test_is_computed_from_data_not_fixed_text(self):
        (change,) = sc.compare_specs(spec([req("R7", "Fee is 100 yen.")]), spec([req("R7", "Fee is 250 yen.")])).changes
        self.assertEqual(change.segments, (sc.Segment(sc.REPLACE, "100 yen", "250 yen"),))


class HelpersTest(unittest.TestCase):
    def test_rule_texts_cover_rules_and_checks(self):
        texts = sc.rule_texts(spec([req("R1", " one ")], [{"id": "A1", "text": "check"}, {"id": "A2"}]))
        self.assertEqual(texts, {"R1": "one", "A1": "check"})

    def test_inline_parts_mark_only_changed_words(self):
        before, after = sc.inline_parts("limit 14 days.", "limit 21 days.")
        self.assertEqual([p for p in before if p[1]], [("14", True)])
        self.assertEqual([p for p in after if p[1]], [("21", True)])
        self.assertEqual("".join(p[0] for p in after), "limit 21 days.")


if __name__ == "__main__":
    unittest.main()
