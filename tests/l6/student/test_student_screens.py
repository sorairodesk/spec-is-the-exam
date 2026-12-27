"""学生の 3 画面目（Why <stack>?）と 4 画面目（The rule changes）。"""

from __future__ import annotations

import json
import re
from pathlib import Path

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
        # 何も終わっていない Attempt では、3 の前の 1・2 も完了にしない
        self.assertEqual(bar.count("stage done"), 0)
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

    def test_page_links_back_to_step_one_and_save_is_labelled_as_save(self):
        """#41：保存しても同じ画面に戻るので、ボタンは Save にし、次の操作として第1段階への戻りリンクを置く。"""
        page = self.client.get(self.url + "?saved=1").text
        self.assertIn(f'href="/ui/attempts/{self.aid}/submit"', page)
        self.assertIn(">Save<", page)
        self.assertNotIn("Save and continue", page)

    def test_step_one_links_to_the_stack_screen(self):
        self.assertIn(f'href="/ui/attempts/{self.aid}/stack"', self.client.get(f"/ui/attempts/{self.aid}/submit").text)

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
        self.assertEqual(change_numbers("1,000円から2,000円に変更"), ("1,000", "2,000"))
        self.assertEqual(change_numbers("Raise from 1,000 to 12,500.5."), ("1,000", "12,500.5"))

    def test_real_cards_c1_c6_show_text_only_and_c2_shows_the_pair(self):
        """#41：C1（1日につき100円）と C6（0日・1日の条件）は前後の対にしない。C2 だけ 14→21。"""
        root = Path(__file__).resolve().parents[3] / "materials" / "cards"
        variants = {cid: json.loads((root / f"{cid}.json").read_text(encoding="utf-8"))["variant"]
                    for cid in ("C1", "C2", "C6")}
        self.assertIsNone(change_numbers(variants["C1"]))
        self.assertIsNone(change_numbers(variants["C6"]))
        self.assertEqual(change_numbers(variants["C2"]), ("14", "21"))
        for cid in ("C1", "C6"):
            self.assertNotIn("rule-numbers", str(rule_headline({"variant": variants[cid]})), cid)
        self.assertIn("rule-numbers", str(rule_headline({"variant": variants["C2"]})))

    def test_arrow_and_loose_numbers(self):
        self.assertEqual(change_numbers("Limit 14→21"), ("14", "21"))
        self.assertIsNone(change_numbers("Reject 0 days. 1 day is allowed."))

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
