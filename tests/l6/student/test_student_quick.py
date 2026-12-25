"""学生の6画面目 Quick check（/ui/attempts/{id}/quick）。スタブの L4（student_quiz・submit_answers）を使う。"""

from __future__ import annotations

import re

from n1.contracts import AttemptState
from n1.core import attempts
from n1.web import services as svc

from l6_helpers import SECRET_MARKER, StubChange, UiTest, form_post, hidden_value, stub_freeze
from test_ui_day3 import StubQuizFlow


class QuickCheckTest(UiTest):
    def setUp(self):
        super().setUp()
        self.flow = StubQuizFlow()
        self.change = StubChange()
        self.install(quiz=True)
        self.student = self.login("student")
        self.aid = self.student_attempt(self.student)
        self.student_id = self.student.get("/demo/switch?role=student").json()["user_id"]
        self.assertEqual(self.save_draft(self.student, self.aid).status, 303)
        conn = self.app.ctx.connect()
        self.addCleanup(conn.close)
        self.conn = conn
        stub_freeze(conn, self.aid, actor_id=self.student_id, request_id="fz", expected_revision=1)
        att = attempts.get_attempt(conn, self.aid)
        prof = conn.execute("SELECT user_id FROM enrollments WHERE course_id=? AND role='professor'", (att.course_id,)).fetchone()[0]
        self.change.release(conn, att.exam_version_id, prof)
        self.change.submit_prediction(conn, self.aid, change_set=["A2"], keep_set=["A8"], reasons={"change": "x"},
                                      actor_id=self.student_id, request_id="pr", expected_revision=3)
        self.change.add_ticket(conn, self.aid, self.student_id)
        self.url = f"/ui/attempts/{self.aid}/quick"

    def install(self, *, quiz: bool):
        svc.install(self.app.ctx, svc.Services(
            spec=svc.SpecGateSlot(freeze=stub_freeze, freeze_p2=self.flow.freeze_p2),
            change=svc.ChangeSlot(release=self.change.release, card_for_attempt=self.change.card_for_attempt,
                                  submit_prediction=self.change.submit_prediction),
            quiz=svc.QuizSlot(student_quiz=self.flow.student_quiz, submit_answers=self.flow.submit_answers) if quiz else svc.QuizSlot(),
        ))

    def freeze_p2(self):
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        r = form_post(self.student, f"/ui/attempts/{self.aid}/freeze_p2",
                      {"request_id": hidden_value(page, "request_id"), "revision": hidden_value(page, "revision"),
                       "use_stored_artifact": "1"})
        self.assertEqual(r.status, 303, r.text)

    def test_not_ready_before_the_quiz_exists(self):
        page = self.student.get(self.url).text
        self.assertIn("Not ready", page)
        self.assertNotIn('<form method="post"', page)

    def test_not_ready_when_no_problems(self):
        self.freeze_p2()
        self.flow.student_quiz = lambda conn, attempt_id: []
        self.install(quiz=True)
        self.assertIn("Not ready", self.student.get(self.url).text)

    def test_not_connected_is_not_shown_as_ready(self):
        self.freeze_p2()
        self.install(quiz=False)
        page = self.student.get(self.url).text
        self.assertIn("Not connected", page)
        self.assertNotIn("Submit answers", page)

    def test_one_question_per_screen_and_stage_bar(self):
        self.freeze_p2()
        page = self.student.get(self.url).text
        self.assertIn("Question 1 of 2", page)
        self.assertIn("days = 21", page)
        self.assertIn("days = 21", page)
        self.assertIn('name="p1_q1"', page)
        self.assertNotIn('name="p2_q1"', page)
        self.assertNotIn(SECRET_MARKER, page)
        self.assertEqual(page.count("btn-advance"), 1)
        bar = re.search(r'<ol class="stage-bar".*?</ol>', page, re.S).group(0)
        # 完了印は「今の番号より前」ではなく、実際に終わった段階だけ（ここでは 1・4・5。2 と 3 は確認も保存もしていない）
        self.assertEqual(bar.count("stage done"), 3)
        self.assertEqual(bar.count("stage current"), 1)

    def test_two_steps_then_submit_to_l4(self):
        self.freeze_p2()
        page = self.student.get(self.url).text
        r = form_post(self.student, self.url, {
            "request_id": hidden_value(page, "request_id"), "revision": hidden_value(page, "revision"), "step": "1",
            "p1_q1": "YES", "p1_q2_0": "success", "p1_q2_1": "2", "p1_q3": "O1", "p1_q4": "reason 1",
        })
        self.assertEqual(r.status, 200, r.text)
        self.assertIn("Question 2 of 2", r.text)
        self.assertIn("Submit answers", r.text)
        self.assertIn('name="p1_q4" value="reason 1"', r.text)  # 前の答えを持ち回る
        self.assertEqual(self.flow.submissions, [])
        r = form_post(self.student, self.url, {
            "request_id": hidden_value(r.text, "request_id"), "revision": hidden_value(r.text, "revision"), "step": "2",
            "p1_q1": "YES", "p1_q2_0": "success", "p1_q2_1": "2", "p1_q3": "O1", "p1_q4": "reason 1",
            "p2_q1": "NO", "p2_q2_0": "success", "p2_q2_1": "3", "p2_q3": "O2", "p2_q4": "reason 2",
        })
        self.assertEqual(r.status, 303, r.text)
        answers = self.flow.submissions[0]["body"]["answers"]
        self.assertEqual([a["quiz_id"] for a in answers], [f"quiz-{self.aid}-1", f"quiz-{self.aid}-2"])
        self.assertEqual(answers[1]["q1"], "NO")
        self.assertEqual(attempts.get_attempt(self.conn, self.aid).state, AttemptState.ORAL_PENDING)
        done = self.student.get(self.url).text
        self.assertIn("Submitted.", done)
        # 提出済みの画面：件数・提出の時刻・出した答え（読むだけ）。入力欄は出さない
        self.assertIn("8 of 8 answered", done)
        self.assertIn("2026-12-24", done)
        self.assertIn("reason 1", done)
        self.assertIn("reason 2", done)
        self.assertNotIn("<textarea", done)
        self.assertNotIn(f'action="/ui/attempts/{self.aid}/quick"', done)  # 上のメニューの form は除く

    def _final_fields(self, page):
        return {
            "request_id": hidden_value(page, "request_id"), "revision": hidden_value(page, "revision"), "step": "2",
            "p1_q1": "YES", "p1_q2_0": "success", "p1_q2_1": "2", "p1_q3": "O1", "p1_q4": "reason 1",
            "p2_q1": "NO", "p2_q2_0": "success", "p2_q2_1": "3", "p2_q3": "O2", "p2_q4": "reason 2",
        }

    def test_final_resend_after_success_is_replayed_not_409(self):
        """#45: 初回の送信が成功して ORAL_PENDING になったあと、同じ request_id・本文の再送は 409 にならない。"""
        self.freeze_p2()
        page = self.student.get(self.url).text
        fields = self._final_fields(page)
        self.assertEqual(form_post(self.student, self.url, fields).status, 303)
        self.assertEqual(attempts.get_attempt(self.conn, self.aid).state, AttemptState.ORAL_PENDING)
        again = form_post(self.student, self.url, fields)
        self.assertEqual(again.status, 303, again.text)
        self.assertEqual(len(self.flow.submissions), 2)  # 再送が L4 の再送判定まで届いた

    def test_new_final_submit_after_success_is_still_409(self):
        self.freeze_p2()
        page = self.student.get(self.url).text
        fields = self._final_fields(page)
        self.assertEqual(form_post(self.student, self.url, fields).status, 303)
        fields["request_id"] = "another-request-id-1"
        fields["revision"] = str(attempts.get_attempt(self.conn, self.aid).revision)
        self.assertEqual(form_post(self.student, self.url, fields).status, 409)

    def test_stale_revision_on_first_step_is_409(self):
        """#45: 古い版のフォームから1問目を送っても、次の問題へは進めない。"""
        self.freeze_p2()
        page = self.student.get(self.url).text
        r = form_post(self.student, self.url, {
            "request_id": hidden_value(page, "request_id"), "revision": str(int(hidden_value(page, "revision")) - 1),
            "step": "1", "p1_q1": "YES",
        })
        self.assertEqual(r.status, 409, r.text)
        self.assertNotIn("Question 2 of 2", r.text)

    def test_points_are_shown_per_question(self):
        self.freeze_p2()
        page = self.student.get(self.url).text
        self.assertIn("(1 pt)", page)
        self.assertIn("(2 pt)", page)

    def test_quick_link_from_home_resolves(self):
        """#46: ホームの Continue: Quick check の行き先 GET が 404 にならない。"""
        self.freeze_p2()
        self.assertEqual(self.student.get(self.url).status, 200)

    def test_unknown_step_is_422(self):
        self.freeze_p2()
        page = self.student.get(self.url).text
        r = form_post(self.student, self.url, {
            "request_id": hidden_value(page, "request_id"), "revision": hidden_value(page, "revision"), "step": "9",
        })
        self.assertEqual(r.status, 422, r.text)
