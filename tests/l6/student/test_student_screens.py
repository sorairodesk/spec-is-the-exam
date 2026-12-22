"""学生の 3 画面目（Why <stack>?）と 4 画面目（The rule changes）。"""

from __future__ import annotations

import re

from n1.web import strings
from n1.web.pages.student_change import change_card, change_numbers, rule_headline

from l6_helpers import UiTest, form_post, hidden_value


class StackScreenTest(UiTest):
    def setUp(self):
        super().setUp()
        self.client = self.login("student")
        self.aid = self.student_attempt(self.client)
        self.url = f"/ui/attempts/{self.aid}/stack"

    def test_title_names_the_stack_and_escapes_it(self):
        self.assertIn("Why this stack?", self.client.get(self.url).text)
        page = self.client.get(self.url + "?stack=Flask").text
        self.assertIn("Why Flask?", page)
        evil = self.client.get(self.url + "?stack=%3Cscript%3Ex%3C/script%3E").text
        self.assertNotIn("<script>x", evil)

    def test_stage_bar_has_eight_lines_and_marks_stage_three(self):
        page = self.client.get(self.url).text
        bar = re.search(r'<ol class="stage-bar".*?</ol>', page, re.S).group(0)
        self.assertEqual(bar.count("<li"), 8)
        self.assertEqual(bar.count("stage done"), 2)
        self.assertEqual(bar.count("stage current"), 1)

    def test_save_then_show(self):
        page = self.client.get(self.url).text
        r = form_post(self.client, self.url, {
            "request_id": hidden_value(page, "request_id"), "revision": hidden_value(page, "revision"),
            "stack": "Flask", "body": "Small and I know it.",
        })
        self.assertEqual(r.status, 303, r.text)
        self.assertIn("stack=Flask", dict(r.headers).get("Location", ""))
        shown = self.client.get(dict(r.headers)["Location"]).text
        self.assertIn("Small and I know it.", shown)
        self.assertIn("Saved", shown)

    def test_empty_answer_is_rejected(self):
        page = self.client.get(self.url).text
        r = form_post(self.client, self.url, {
            "request_id": hidden_value(page, "request_id"), "revision": hidden_value(page, "revision"),
            "stack": "Flask", "body": "   ",
        })
        self.assertEqual(r.status, 422, r.text)


class RuleScreenTest(UiTest):
    def test_numbers_come_from_the_card(self):
        self.assertEqual(change_numbers("新規貸出の標準期間を14日から21日にする。"), ("14", "21"))
        self.assertEqual(change_numbers("Raise the limit from 3 to 5."), ("3", "5"))
        self.assertIsNone(change_numbers("No numbers here."))
        self.assertIsNone(change_numbers("1, 2 and 3"))
        self.assertIsNone(change_numbers(None))

    def test_headline_shows_big_numbers_of_the_given_card_only(self):
        html = str(rule_headline({"variant": "Raise the limit from 3 to 5."}))
        self.assertIn('<span class="rule-before">3</span>', html)
        self.assertIn('<span class="rule-after">5</span>', html)
        self.assertNotIn("21", html)
        plain = str(rule_headline({"variant": "Rename it."}))
        self.assertNotIn("rule-numbers", plain)
        self.assertIn("Rename it.", plain)

    def test_card_includes_headline(self):
        card = {"card_id": "C9", "title": "T", "variant": "from 7 to 9", "invariant": "same"}
        self.assertIn("rule-numbers", str(change_card(card)))

    def test_72px_token_and_strings(self):
        css = (strings.__file__ and __import__("pathlib").Path(strings.__file__).parent / "static/parts/student.css").read_text()
        self.assertIn("var(--text-change)", css)
        self.assertEqual(strings.t("student_stack_title_named", stack="Flask"), "Why Flask?")
