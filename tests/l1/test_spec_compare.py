"""仕様の版の比較（n1.web.spec_compare）の単体テスト。画面にも DB にも触れない。"""

import unittest
from unittest import mock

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


class MatchingTest(unittest.TestCase):
    def test_reorder_only_is_not_a_change(self):
        a = spec([req("R1", "one"), req("R2", "two")])
        b = spec([req("R2", "two"), req("R1", "one")])
        result = sc.compare_specs(a, b)
        self.assertEqual(result.changes, ())
        self.assertEqual(len(result.unchanged), 2)

    def test_renumbered_rule_is_matched_by_identical_text(self):
        a = spec([req("R1", "one a"), req("R2", "two b"), req("R3", "three c")])
        b = spec([req("R1", "zero"), req("R2", "one a"), req("R3", "two b"), req("R4", "three c")])
        by_ref = {c.ref: c for c in sc.compare_specs(a, b).changes}
        self.assertEqual({r: c.status for r, c in by_ref.items()},
                         {"R2": sc.RENUMBERED, "R3": sc.RENUMBERED, "R4": sc.RENUMBERED, "R1": sc.ADDED})
        self.assertEqual((by_ref["R2"].old_ref, by_ref["R2"].ref), ("R1", "R2"))
        self.assertEqual(by_ref["R2"].segments, ())

    def test_renumbered_rule_still_reports_other_field_changes(self):
        a = spec([req("R1", "same")])
        b = spec([req("R5", "same", stability="volatile")])
        (change,) = sc.compare_specs(a, b).changes
        self.assertEqual(change.status, sc.RENUMBERED)
        self.assertEqual([s.field for s in change.segments], ["stability"])

    def test_duplicate_ids_are_compared_one_by_one(self):
        a = spec([req("R1", "a"), req("R1", "b")])
        b = spec([req("R1", "a"), req("R1", "c")])
        result = sc.compare_specs(a, b)
        self.assertEqual([(c.ref, c.before_text, c.after_text) for c in result.changes], [("R1", "b", "c")])
        self.assertEqual([i.text for i in result.unchanged], ["a"])

    def test_text_none_is_empty_text(self):
        (change,) = sc.compare_specs(spec([{"id": "R1", "text": None}]), spec([req("R1", "now has")])).changes
        self.assertEqual((change.before_text, change.after_text), ("", "now has"))

    def test_more_than_four_changes_fall_back_to_whole_sentences(self):
        before = "a 1 b 2 c 3 d 4 e 5 f"
        after = "a 9 b 8 c 7 d 6 e 4 f"
        (change,) = sc.compare_specs(spec([req("R1", before)]), spec([req("R1", after)])).changes
        self.assertEqual(change.segments, (sc.Segment(sc.REPLACE, before, after),))

    def test_text_and_details_changes_are_both_reported(self):
        a = spec([req("R1", "due in 14 days", extra={"x": 1})])
        b = spec([req("R1", "due in 21 days", extra={"x": 2})])
        (change,) = sc.compare_specs(a, b).changes
        self.assertEqual([(s.kind, s.field) for s in change.segments], [(sc.REPLACE, ""), (sc.FIELD, "details")])

    def test_rule_field_outside_ops_and_stability_is_a_change(self):
        (change,) = sc.compare_specs(spec([req("R1", "t", note="x")]), spec([req("R1", "t", note="y")])).changes
        self.assertEqual([s.field for s in change.segments], ["details"])

    def test_ops_reorder_only_is_not_a_change(self):
        a = spec([req("R1", "t", ops=["a", "b"])])
        b = spec([req("R1", "t", ops=["b", "a"])])
        self.assertEqual(sc.compare_specs(a, b).changes, ())


class LimitTest(unittest.TestCase):
    def boom(self, *args, **kwargs):
        raise AssertionError("差分の計算が呼ばれた")

    def test_too_many_words_skip_the_diff_but_still_show_the_change(self):
        before = "a " * (sc.MAX_TOKENS + 1)
        after = before + "b"
        with mock.patch.object(sc.difflib, "SequenceMatcher", side_effect=self.boom):
            (change,) = sc.compare_specs(spec([req("R1", before)]), spec([req("R1", after)])).changes
        self.assertTrue(change.whole)
        self.assertEqual(change.segments, (sc.Segment(sc.REPLACE, before.strip(), after.strip()),))
        self.assertEqual((change.before_parts, change.after_parts), (((before.strip(), True),), ((after.strip(), True),)))

    def test_too_many_characters_are_cut_before_splitting_into_words(self):
        before = "x" * (sc.MAX_CHARS + 1)
        with mock.patch.object(sc.difflib, "SequenceMatcher", side_effect=self.boom), \
                mock.patch.object(sc, "_tokens", side_effect=self.boom):
            segments = sc.text_segments(before, before + "y")
            parts = sc.inline_parts(before, before + "y")
        self.assertEqual(segments, (sc.Segment(sc.REPLACE, before, before + "y"),))
        self.assertTrue(all(changed for _, changed in parts[0] + parts[1]))

    def test_whitespace_only_difference_is_not_a_change_even_when_long(self):
        long = "word " * 5000
        with mock.patch.object(sc.difflib, "SequenceMatcher", side_effect=self.boom):
            self.assertEqual(sc.text_segments(long, long + "  "), ())

    def test_screen_budget_stops_diffs_after_the_total_is_used(self):
        calls = []
        real = sc.difflib.SequenceMatcher

        def counting(*args, **kwargs):
            calls.append(1)
            return real(*args, **kwargs)

        text = "a " * 300
        n = 40
        a = spec([req(f"R{i}", text) for i in range(n)])
        b = spec([req(f"R{i}", text + "b") for i in range(n)])
        with mock.patch.object(sc.difflib, "SequenceMatcher", side_effect=counting):
            changes = sc.compare_specs(a, b).changes
        self.assertEqual(len(changes), n)   # 全部が変更として出る
        self.assertLess(len(calls), n)      # 計算したのは予算の分だけ
        self.assertEqual(sum(1 for c in changes if c.whole), n - len(calls))

    def test_the_diff_is_computed_once_per_changed_rule(self):
        calls = []
        real = sc.difflib.SequenceMatcher

        def counting(*args, **kwargs):
            calls.append(1)
            return real(*args, **kwargs)

        with mock.patch.object(sc.difflib, "SequenceMatcher", side_effect=counting):
            sc.compare_specs(spec([req("R1", "due in 14 days")]), spec([req("R1", "due in 21 days")]))
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
