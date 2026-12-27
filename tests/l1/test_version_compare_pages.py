"""版の比較の画面（n1.web.pages.attempts.version_compare）、予測の画面と要約、教授の変更票の番号の出し方。DB には触れない。"""

import html as html_lib
import json
import re
import unittest

from n1.api.ui import _detail
from n1.web import spec_compare, views
from n1.web.pages import prof_review


def spec(requirements=(), checks=()):
    return {"requirements": list(requirements), "acceptance_criteria": list(checks)}


def req(ref, text, **extra):
    return {"id": ref, "text": text, "stability": "stable", "ops": ["borrow"], **extra}


def compare_html(p1, p2) -> str:
    return str(_detail.version_compare_view({"P1": p1, "P2": p2}))


class Att:
    attempt_id = "att1"
    revision = 3


class VersionCompareViewBranchesTest(unittest.TestCase):
    def state(self, stored) -> tuple[str, str]:
        html = str(_detail.version_compare_view(stored))
        return re.search(r'data-vc-state="(\w+)"', html).group(1), html

    def test_no_versions_has_its_own_sentence(self):
        state, html = self.state({})
        self.assertEqual(state, "none")
        self.assertIn("No spec version is saved yet", html)
        self.assertNotIn("Only one version", html)
        self.assertNotIn("(—)", html)

    def test_draft_only(self):
        state, html = self.state({"DRAFT0": spec()})
        self.assertEqual(state, "single")
        self.assertIn("Saved so far: First draft", html)

    def test_part_1_only(self):
        state, html = self.state({"P1": spec()})
        self.assertEqual((state, "Saved so far: Part 1 (frozen)" in html), ("single", True))

    def test_part_2_only(self):
        state, html = self.state({"P2": spec()})
        self.assertEqual((state, "Saved so far: Part 2 (frozen)" in html), ("single", True))

    def test_unreadable_version(self):
        for stored in ({"P1": "could not read", "P2": spec()}, {"P1": spec(), "P2": "could not read"}):
            state, html = self.state(stored)
            self.assertEqual(state, "unreadable")
            self.assertIn("could not be read", html)

    def test_same_and_changed(self):
        a = spec([req("R1", "Due in 14 days.")])
        self.assertEqual(self.state({"P1": a, "P2": a})[0], "same")
        state, html = self.state({"P1": a, "P2": spec([req("R1", "Due in 21 days.")])})
        self.assertEqual(state, "changed")
        self.assertRegex(html, r'data-vc-before><del>14 days</del>')
        self.assertRegex(html, r'data-vc-after><ins>21 days</ins>')


class VersionCompareContentTest(unittest.TestCase):
    def test_script_and_quotes_are_escaped_everywhere(self):
        evil = '<script>alert("x")</script> \'q\' & 14 days'
        a = spec([req('R"<1>', evil, stability="<script>")], [{"id": "A<1>", "text": evil, "k": 1}])
        b = spec([req('R"<1>', evil.replace("14", "21"), stability="<img src=x>")], [{"id": "A<1>", "text": evil, "k": 2}])
        html = compare_html(a, b)
        self.assertNotIn("<script", html)
        self.assertNotIn("<img", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn('"<1>', html)
        self.assertIn("&quot;", html)

    def test_renumbered_rule_is_shown_as_number_only(self):
        html = compare_html(spec([req("R1", "one a"), req("R2", "two b")]), spec([req("R2", "one a"), req("R3", "two b")]))
        self.assertEqual(html.count('data-vc-status-value="renumbered"'), 2)
        self.assertIn("Number only changed", html)
        self.assertRegex(html, r'data-vc-renumber>.*<del>R1</del>.*<ins>R2</ins>')
        self.assertNotIn('data-vc-status-value="added"', html)

    def test_details_notice_stays_when_text_changes_too(self):
        html = compare_html(spec([req("R1", "due in 14 days", extra=1)]), spec([req("R1", "due in 21 days", extra=2)]))
        self.assertIn("The details of this check changed", html)
        self.assertIn("data-vc-before", html)

    def test_other_field_change_is_not_counted_as_unchanged(self):
        html = compare_html(spec([req("R1", "t", note="x")]), spec([req("R1", "t", note="y")]))
        self.assertIn('data-vc-state="changed"', html)
        self.assertIn("The details of this check changed", html)

    def test_ops_reorder_only_is_same(self):
        html = compare_html(spec([req("R1", "t", ops=["a", "b"])]), spec([req("R1", "t", ops=["b", "a"])]))
        self.assertIn('data-vc-state="same"', html)

    def test_more_than_four_changes_show_whole_sentences_with_the_large_pair(self):
        html = compare_html(spec([req("R1", "a 1 b 2 c 3 d 4 e 5 f")]), spec([req("R1", "a 9 b 8 c 7 d 6 e 4 f")]))
        self.assertEqual(html.count("data-vc-pair"), 1)
        self.assertIn("a 1 b 2 c 3 d 4 e 5 f", html)

    def test_too_long_text_is_shown_without_a_large_pair_but_as_changed(self):
        long = "word " * 600
        html = compare_html(spec([req("R1", long)]), spec([req("R1", long + "more")]))
        self.assertIn('data-vc-state="changed"', html)
        self.assertNotIn("data-vc-pair", html)
        self.assertIn("data-vc-text-before", html)
        self.assertIn("data-vc-text-after", html)

    def test_long_replacement_is_shown_as_readable_sentences_without_the_large_pair(self):
        after = "Return the late fee. " + "A new loan is free up to 3 days after the due date. " * 3
        html = compare_html(spec([req("R4", "Return the late fee")]), spec([req("R4", after.strip())]))
        self.assertNotIn("data-vc-pair", html)
        self.assertIn("vc-text-large", html)
        self.assertIn("data-vc-text-after", html)

    def test_big_number_pair_is_kept(self):
        html = compare_html(spec([req("R3", "Loan period is 14 days.")]), spec([req("R3", "Loan period is 21 days.")]))
        self.assertIn('data-vc-before><del>14 days</del>', html)
        self.assertIn('data-vc-after><ins>21 days</ins>', html)


class PredictionNumbersTest(unittest.TestCase):
    """A6 の番号は教員の台帳のもの。学生の仕様の A6 は別の意味でありうるので、番号が主で、文は出どころつきの従。"""

    TEXTS = {"A6": "Own idea of A6", "R1": "Another rule"}

    def test_form_puts_the_number_first_and_labels_the_student_sentence(self):
        html = str(views.prediction_form(Att(), ["A6", "A7"], "r", connected=True, texts=self.TEXTS))
        cell = re.search(r'<td data-choice-id="A6">(.*?)</td>', html, re.S).group(1)
        text = html_lib.unescape(cell)
        self.assertLess(text.index("data-rule-ref"), text.index("Own idea of A6"))
        self.assertIn("Your Part 1 spec's A6:", text)
        self.assertIn("data-rule-text", cell)
        other = re.search(r'<td data-choice-id="A7">(.*?)</td>', html, re.S).group(1)
        self.assertNotIn("data-rule-text", other)
        self.assertIn("data-rule-absent>Not in your Part 1 spec<", other)
        self.assertNotIn("data-rule-absent", cell)
        self.assertNotIn("Not in your saved", html)
        self.assertNotIn("rule-missing", html)

    def test_form_without_texts_shows_numbers_only(self):
        html = str(views.prediction_form(Att(), ["A6"], "r", connected=True, texts=None))
        self.assertNotIn("data-rule-text", html)
        self.assertNotIn("data-rule-absent", html)   # 仕様が読めないときは「ない」と言わない
        self.assertIn('data-choice-id="A6"', html)

    def test_number_with_an_empty_sentence_is_not_called_absent(self):
        for empty in ({"id": "A7", "text": " "}, {"id": "A7"}):
            texts = spec_compare.rule_texts({"acceptance_criteria": [{"id": "A6", "text": "x"}, empty]})
            html = str(views.prediction_form(Att(), ["A7"], "r", connected=True, texts=texts))
            self.assertNotIn("data-rule-text", html)
            self.assertNotIn("data-rule-absent", html)

    def test_form_does_not_claim_numbers_mean_the_same(self):
        html = str(views.prediction_form(Att(), ["A6"], "r", connected=True, texts=self.TEXTS))
        self.assertIn("can mean something else", html)

    def test_summary_lists_numbers_first_with_labelled_sentences(self):
        row = {"change_set_json": json.dumps(["A6"]), "keep_set_json": json.dumps(["R1", "A7"]),
               "submitted_at_utc": "2026-12-01T00:00:00Z"}
        html = str(views.prediction_summary(row, self.TEXTS))
        change = re.search(r"data-pred-change>(.*?)</td>", html, re.S).group(1)
        keep = re.search(r"data-pred-keep>(.*?)</td>", html, re.S).group(1)
        self.assertLess(change.index("data-rule-ref"), change.index("data-rule-text"))
        self.assertIn("A6", change)
        self.assertEqual(keep.count("data-rule-text"), 1)
        self.assertEqual(keep.count("data-rule-absent"), 1)   # A7 は仕様にない
        self.assertNotIn("Student", html)

    def test_summary_for_professor_says_student_spec(self):
        row = {"change_set_json": json.dumps(["A6"]), "keep_set_json": "[]", "submitted_at_utc": "2026-12-01T00:00:00Z"}
        html = str(views.prediction_summary(row, self.TEXTS, own=False))
        self.assertIn("Student&#x27;s Part 1 spec&#x27;s A6:", html)
        self.assertNotIn("Your Part 1", html)

    def test_sentences_are_escaped(self):
        evil = {"A6": '<script>alert("x")</script>'}
        html = str(views.prediction_form(Att(), ["A6"], "r", connected=True, texts=evil))
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_ticket_affected_for_professor_names_the_student_spec(self):
        ticket = {"variant": "v", "invariant": "i", "affected": ["A6", "A9"], "options": [], "recommendation": 1,
                  "reason": "r", "cost": "c"}
        html = prof_review.ticket_rows(ticket, self.TEXTS)
        self.assertIn("A6", html)
        self.assertIn("Student&#x27;s Part 1 spec&#x27;s A6:", html)
        self.assertEqual(html.count("data-rule-text"), 1)
        self.assertIn("Not in the student&#x27;s Part 1 spec", html)   # A9
        self.assertNotIn("Not in your", html)
        plain = prof_review.ticket_rows(ticket, None)
        self.assertNotIn("data-rule-text", plain)
        self.assertIn("A6 A9", plain)


if __name__ == "__main__":
    unittest.main()
