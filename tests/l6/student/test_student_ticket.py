"""学生の変更票の画面（/ui/attempts/{id}/ticket）と、対応案が変更票の後にだけ出ること（interfaces §9.10）。"""

from __future__ import annotations

import unittest

from n1.core import attempts
from n1.web import services as svc
from n1.web.pages import prof_review

from l6_helpers import STUB_TICKET, StubChange, UiTest, form_post, hidden_value, stub_freeze


class TicketPageTest(UiTest):
    def setUp(self):
        super().setUp()
        self.change = StubChange()
        svc.install(self.app.ctx, svc.Services(
            spec=svc.SpecGateSlot(freeze=stub_freeze),
            change=svc.ChangeSlot(release=self.change.release, card_for_attempt=self.change.card_for_attempt,
                                  submit_prediction=self.change.submit_prediction,
                                  submit_ticket=self.change.submit_ticket, get_ticket=self.change.get_ticket),
        ))
        self.student = self.login("student")
        self.aid = self.student_attempt(self.student)
        self.student_id = self.student.get("/demo/switch?role=student").json()["user_id"]
        self.assertEqual(self.save_draft(self.student, self.aid).status, 303)
        conn = self.app.ctx.connect()
        self.addCleanup(conn.close)
        self.conn = conn
        stub_freeze(conn, self.aid, actor_id=self.student_id, request_id="fz", expected_revision=1)
        att = attempts.get_attempt(conn, self.aid)
        prof = conn.execute("SELECT user_id FROM enrollments WHERE course_id=? AND role='professor'",
                            (att.course_id,)).fetchone()[0]
        self.change.release(conn, att.exam_version_id, prof)
        self.ticket_url = f"/ui/attempts/{self.aid}/ticket"
        self.change_url = f"/ui/attempts/{self.aid}/change"

    def predict(self):
        self.change.submit_prediction(self.conn, self.aid, change_set=["A2"], keep_set=["A8"], reasons={"change": "x"},
                                      actor_id=self.student_id, request_id="pr", expected_revision=3)

    def form_fields(self, **over) -> dict:
        page = self.student.get(self.ticket_url).text
        fields = {"request_id": hidden_value(page, "request_id"), "revision": hidden_value(page, "revision"),
                  "variant": STUB_TICKET["variant"], "invariant": STUB_TICKET["invariant"],
                  "affected": "R2, A2", "recommendation": "2", "reason": STUB_TICKET["reason"],
                  "cost": STUB_TICKET["cost"]}
        for n, option in enumerate(STUB_TICKET["options"], 1):
            fields[f"option_title_{n}"] = option["title"]
            fields[f"option_cost_{n}"] = option["cost"]
        fields.update(over)
        return fields

    def test_form_has_three_options_and_no_model_answer(self):
        self.predict()
        r = self.student.get(self.ticket_url)
        self.assertEqual(r.status, 200, r.text)
        for n in (1, 2, 3):
            self.assertIn(f'name="option_title_{n}"', r.text)
            self.assertIn(f'name="option_cost_{n}"', r.text)
        self.assertIn('name="recommendation"', r.text)
        self.assertNotIn("Recommended", r.text)
        self.assertNotIn("定数を1か所で変える", r.text)  # カードの対応案は、変更票の前には出さない

    def test_options_hidden_on_change_page_before_the_ticket(self):
        self.predict()
        page = self.student.get(self.change_url).text
        self.assertNotIn("定数を1か所で変える", page)
        self.assertNotIn("Recommended", page)

    def test_submit_ticket_redirects_and_shows_options_after(self):
        self.predict()
        r = form_post(self.student, self.ticket_url, self.form_fields())
        self.assertEqual(r.status, 303, r.text[:300])
        self.assertEqual(dict(r.headers).get("Location"), f"/ui/attempts/{self.aid}/again")
        sent = self.change.tickets[-1]
        self.assertEqual(sent["affected"], ["R2", "A2"])
        self.assertEqual(sent["recommendation"], 2)
        self.assertEqual(len(sent["options"]), 3)
        after = self.student.get(self.change_url).text
        self.assertIn("定数を1か所で変える", after)
        self.assertIn("Recommended", after)

    def test_submitted_ticket_is_shown_read_only(self):
        self.predict()
        self.assertEqual(form_post(self.student, self.ticket_url, self.form_fields()).status, 303)
        page = self.student.get(self.ticket_url).text
        self.assertIn(STUB_TICKET["reason"], page)
        self.assertNotIn('<form method="post"', page)

    def test_missing_choice_is_422(self):
        self.predict()
        r = form_post(self.student, self.ticket_url, self.form_fields(recommendation=""))
        self.assertEqual(r.status, 422, r.text[:300])
        self.assertEqual(self.change.tickets, [])

    def test_before_the_prediction_the_ticket_page_is_409(self):
        self.assertEqual(self.student.get(self.ticket_url).status, 409)

    def test_professor_cannot_submit(self):
        self.predict()
        fields = self.form_fields()
        prof = self.login("professor")
        r = form_post(prof, self.ticket_url, fields)
        self.assertEqual(r.status, 403, r.text[:300])

    def test_not_connected_ticket_post_is_503(self):
        self.predict()
        fields = self.form_fields()
        svc.install(self.app.ctx, svc.Services(spec=svc.SpecGateSlot(freeze=stub_freeze)))
        self.assertEqual(form_post(self.student, self.ticket_url, fields).status, 503)


class ProfessorTicketRowsTest(unittest.TestCase):
    def test_ticket_is_listed_with_the_chosen_option_marked(self):
        html = prof_review.ticket_rows({**STUB_TICKET})
        self.assertIn(STUB_TICKET["reason"], html)
        self.assertIn("Option 2 ✓", html)
        self.assertNotIn("Option 1 ✓", html)

    def test_ticket_text_is_html_escaped(self):
        evil = "<script>alert(1)</script>"
        html = prof_review.ticket_rows({**STUB_TICKET, "variant": evil, "reason": evil,
                                        "options": [{"title": evil, "cost": evil}] * 3})
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_missing_ticket_says_so(self):
        self.assertIn("No change ticket.", prof_review.ticket_rows(None))


if __name__ == "__main__":
    unittest.main()
