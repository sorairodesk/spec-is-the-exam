"""版の比較と、予測の画面の学生の仕様の文。保存済みの仕様は read_spec を差し替えて渡す。"""

from __future__ import annotations

import unittest
from unittest import mock

from n1.core import attempts
from n1.core.db import new_id
from n1.web import services as svc

from l6_helpers import StubChange, UiTest, form_post, stub_freeze

P1 = {"requirements": [{"id": "A2", "text": '<script>alert("p1")</script> \'quote\'', "ops": ["borrow"]},
                       {"id": "R2", "text": "Student's rule two", "ops": ["borrow"]}],
      "acceptance_criteria": [{"id": "A8", "text": "Student's check eight"}]}
P2 = {"requirements": [{"id": "A2", "text": "PART-TWO-ONLY-SENTENCE", "ops": ["borrow"]}], "acceptance_criteria": []}


class VersionCompareUiTest(UiTest):
    def setUp(self):
        super().setUp()
        self.change = StubChange()
        svc.install(self.app.ctx, svc.Services(
            spec=svc.SpecGateSlot(freeze=stub_freeze),
            change=svc.ChangeSlot(release=self.change.release, card_for_attempt=self.change.card_for_attempt,
                                  submit_prediction=self.change.submit_prediction,
                                  submit_ticket=self.change.submit_ticket, get_ticket=self.change.get_ticket)))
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
        self.change_url = f"/ui/attempts/{self.aid}/change"
        # P2 の版も 1 行足す（git_ref は読み替え用の別の値）
        conn.execute("INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, code_sha, student_test_sha, git_ref)"
                     " VALUES (?,?,?,?,?,?,?)", (new_id("s_"), self.aid, "P2", "4" * 64, "5" * 64, "6" * 64, "p2-ref"))
        conn.commit()
        p1_ref = conn.execute("SELECT git_ref FROM snapshots WHERE attempt_id=? AND phase='P1'", (self.aid,)).fetchone()[0]
        self.specs = {p1_ref: P1, "p2-ref": P2}
        patcher = mock.patch("n1.api.ui._detail.read_spec", side_effect=lambda req, ref: self.specs.get(ref, "unreadable"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_prediction_form_shows_ledger_numbers_with_labelled_student_sentences(self):
        page = self.student.get(self.change_url).text
        self.assertEqual(self.student.get(self.change_url).status, 200)
        self.assertIn('data-choice-id="A2"', page)
        self.assertIn("Your Part 1 spec&#x27;s A2:", page)
        self.assertNotIn("<script>alert", page)              # 学生の文の <script> はエスケープされる
        self.assertIn("&lt;script&gt;alert(&quot;p1&quot;)&lt;/script&gt;", page)
        self.assertNotIn("PART-TWO-ONLY-SENTENCE", page)     # Part 2 の文は予測の画面に出ない
        self.assertNotIn("Student&#x27;s rule two", page)    # 選択肢にない番号の文は出ない
        a8 = page.split('data-choice-id="A8"')[1].split("</td>")[0]
        self.assertIn("Student&#x27;s check eight", a8)
        a9 = page.split('data-choice-id="A9"')[1].split("</td>")[0]
        self.assertNotIn("data-rule-text", a9)               # 仕様にない番号には文を付けない
        self.assertNotIn("Not in your saved", page)

    def test_detail_page_compares_versions_and_summarises_prediction(self):
        self.change.submit_prediction(self.conn, self.aid, change_set=["A2"], keep_set=["A9"], reasons={"change": "x"},
                                      actor_id=self.student_id, request_id="pr", expected_revision=3)
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        self.assertIn('data-vc-state="changed"', page)
        self.assertIn("data-prediction-summary", page)
        summary = page.split("data-prediction-summary")[1].split("</table>")[0]
        self.assertIn("Your Part 1 spec&#x27;s A2:", summary)
        self.assertNotIn("PART-TWO-ONLY-SENTENCE", summary)
        self.assertNotIn("<script>alert", page)

    def test_professor_detail_says_student_spec(self):
        self.change.submit_prediction(self.conn, self.aid, change_set=["A2"], keep_set=["A9"], reasons={"change": "x"},
                                      actor_id=self.student_id, request_id="pr", expected_revision=3)
        form_post(self.student, "/ui/switch", {"role": "professor"})
        page = self.student.get(f"/ui/attempts/{self.aid}")
        self.assertEqual(page.status, 200)
        summary = page.text.split("data-prediction-summary")[1].split("</table>")[0]
        self.assertIn("Student&#x27;s Part 1 spec&#x27;s A2:", summary)
        self.assertNotIn("Your Part 1", summary)

    def test_other_students_attempt_is_403(self):
        other = self.login("student")
        self.assertEqual(other.get(self.change_url).status, 403)
        self.assertEqual(other.get(f"/ui/attempts/{self.aid}").status, 403)


if __name__ == "__main__":
    unittest.main()
