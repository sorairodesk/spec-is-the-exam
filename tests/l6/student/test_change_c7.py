"""C7（延滞料の導入）の変更の画面：3 つの条件と 2 つの貸出の図。カードは実物の JSON を使う。"""

from __future__ import annotations

import json
import re
from pathlib import Path

from n1.api.ui.student_change import public_card
from n1.core import attempts
from n1.web import services as svc
from n1.web import strings, views
from n1.web.spec_compare import ADDED, CHANGED, compare_specs
from n1.web.pages.attempts import version_compare

from l6_helpers import SECRET_MARKER, StubChange, UiTest, stub_freeze

CARDS = Path(__file__).resolve().parents[3] / "materials" / "cards"


def card_json(cid: str) -> dict:
    return json.loads((CARDS / f"{cid}.json").read_text(encoding="utf-8"))


def shown(card: dict) -> str:
    safe, _ = public_card(card)
    return str(views.change_card(safe))


def loan(page: str, loan_id: str) -> str:
    return re.search(rf'<figure[^>]*data-loan="{loan_id}">.*?</figure>', page, re.S).group(0)


def days(figure: str, kind: str) -> list[str]:
    return re.findall(rf'<span class="rule-day rule-day-{kind}">([^<]*)</span>', figure)


class C7CardTest(UiTest):
    def test_three_terms_and_two_loans_without_before_after_numbers(self):
        page = shown(card_json("C7"))
        self.assertEqual(re.findall(r'data-term="(\w+)"', page), ["grace", "rate", "cap"])
        self.assertEqual(re.findall(r'data-loan="(\w+)"', page), ["existing", "new"])
        for text in ("3 days", "100 yen a day", "1,000 yen", "Books already on loan",
                     "Books borrowed after the change", "Same promise as before. No late fee."):
            self.assertIn(text, page)
        self.assertNotIn("rule-numbers", page)
        self.assertNotIn("rule-arrow", page)
        self.assertNotRegex(page, "[ぁ-んァ-ン一-龠]")

    def test_both_loans_share_the_same_dates_and_differ_in_fee(self):
        page = shown(card_json("C7"))
        old, new = loan(page, "existing"), loan(page, "new")
        for figure in (old, new):
            self.assertIn("Due 12/15, returned 12/20", figure)
        self.assertEqual(days(old, "free"), ["12/16", "12/17", "12/18", "12/19", "12/20"])
        self.assertEqual(days(old, "charged"), [])
        self.assertEqual(days(new, "grace"), ["12/16", "12/17", "12/18"])
        self.assertEqual(days(new, "charged"), ["12/19", "12/20"])
        self.assertIn("<strong>0 yen</strong>", old)
        self.assertIn("<strong>200 yen</strong>", new)
        # 色だけに頼らない
        self.assertIn("Late, but no fee", old)
        self.assertIn("3-day grace: free", new)
        self.assertIn(">Charged<", new)

    def test_band_follows_the_card_not_the_code(self):
        card = card_json("C7")
        card["terms"][0]["value"] = "2日"
        card["loan_groups"][1].update(due="12/30", returned="1/3")
        new = loan(shown(card), "new")
        self.assertEqual(days(new, "grace"), ["12/31", "1/1"])
        self.assertEqual(days(new, "charged"), ["1/2", "1/3"])
        card["terms"] = card["terms"][1:]  # 猶予が取れなければ、区別を描かない
        new = loan(shown(card), "new")
        self.assertEqual(days(new, "grace") + days(new, "charged"), [])
        self.assertEqual(days(new, "late"), ["12/31", "1/1", "1/2", "1/3"])

    def test_only_allowed_fields_reach_the_student(self):
        card = card_json("C7")
        card.pop("options")
        card["terms"][0]["answer_key"] = SECRET_MARKER
        card["loan_groups"][0]["expected"] = SECRET_MARKER
        safe, _ = public_card(card)
        self.assertEqual(set(safe["terms"][0]), {"id", "label", "value", "note"})
        self.assertEqual(set(safe["loan_groups"][0]), {"id", "title", "rule", "due", "returned", "fee"})
        self.assertNotIn(SECRET_MARKER, json.dumps(safe, ensure_ascii=False))
        for key in ("affected_acs", "keep_acs", "eligibility"):
            self.assertNotIn(key, safe)

    def test_c2_is_shown_as_before(self):
        safe, _ = public_card(card_json("C2"))
        self.assertNotIn("terms", safe)
        self.assertNotIn("loan_groups", safe)
        page = str(views.change_card(safe))
        self.assertIn('<span class="rule-before">14', page)
        self.assertNotIn("rule-figure", page)
        self.assertNotIn("rule-loan", page)

    def test_screen_keeps_the_order_and_the_next_button(self):
        stub = StubChange()
        svc.install(self.app.ctx, svc.Services(
            spec=svc.SpecGateSlot(freeze=stub_freeze),
            change=svc.ChangeSlot(release=stub.release, card_for_attempt=lambda _conn, _aid: card_json("C7"),
                                  submit_prediction=stub.submit_prediction)))
        client = self.login("student")
        aid = self.student_attempt(client)
        self.assertEqual(self.save_draft(client, aid).status, 303)
        student_id = client.get("/demo/switch?role=student").json()["user_id"]
        conn = self.app.ctx.connect()
        self.addCleanup(conn.close)
        stub_freeze(conn, aid, actor_id=student_id, request_id="fz", expected_revision=1)
        att = attempts.get_attempt(conn, aid)
        prof = conn.execute("SELECT user_id FROM enrollments WHERE course_id=? AND role='professor'",
                            (att.course_id,)).fetchone()[0]
        stub.release(conn, att.exam_version_id, prof)
        response = client.get(f"/ui/attempts/{aid}/change")
        self.assertEqual(response.status, 200, response.text)
        page = response.text
        order = [page.index(mark) for mark in
                 ('class="stage-next', 'class="rule-terms"', 'class="rule-loans"', "rule-pair", "rule-examples")]
        self.assertEqual(order, sorted(order))
        self.assertIn('href="#prediction"', page)
        self.assertNotIn("rule-numbers", page)
        self.assertNotIn("eligibility", page)

    def test_lead_does_not_say_one_rule(self):
        self.assertNotIn("one rule", strings.t("student_rule_lead").lower())


class C7SpecCompareTest(UiTest):
    def test_changed_rule_and_four_added_checks(self):
        before = {"requirements": [{"id": "R4", "text": "Return keeps no fee."}],
                  "acceptance_criteria": [{"id": "A3", "text": "Returning costs 0 yen."}]}
        after = {"requirements": [{"id": "R4", "text": "A late return is charged 100 yen a day after 3 days."}],
                 "acceptance_criteria": before["acceptance_criteria"] + [
                     {"id": f"A{n}", "text": f"New check {n}."} for n in range(10, 14)]}
        result = compare_specs(before, after)
        self.assertEqual([(c.ref, c.status) for c in result.changes],
                         [("R4", CHANGED)] + [(f"A{n}", ADDED) for n in range(10, 14)])
        page = str(version_compare(result, before="P1", after="P2"))
        for n in range(10, 14):
            self.assertIn(f"New check {n}.", page)
