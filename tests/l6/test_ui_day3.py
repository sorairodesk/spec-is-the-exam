"""L6 の Day 3 分：REVISING の先（P2 の凍結、変異の問題、口頭、Q4、教授の枠、READY・FINAL）と、
公開の冪等・If-Match、Fake run（fake Run）の明示。

- スタブの流れ（StubDay3FlowTest）：合成デモの Attempt を L3・L4 のスタブで進め、画面の配線と、
  学生に鍵・YES/NO の区別・case_id・AC を出さないことを確かめる。
- 本物の L4・L5（RealL4L5UiTest）：L5 のテストと同じ教材の ExamVersion（MANIFEST-ASSETS の entry、
  GitResolver で HEAD に固定）を作り、UI から本物の release・record_oral・record_q4・record_professor_inputs・
  mark_ready・finalize を呼ぶ。UI は値を判定せず、L4・L5 の結果をそのまま表示することを確かめる。
"""

from __future__ import annotations

import dataclasses
import datetime
import importlib.util
import json
import re
import time
from pathlib import Path

from n1.api.app import Config, make_app
from n1.api.deps import COOKIE_NAME, sign_session
from n1.api.testing import Client
from n1.contracts import AttemptState, NotFound
from n1.core import attempts
from n1.core.db import new_id
from n1.web import services as svc
from n1.web import views

from l6_helpers import (
    SECRET_MARKER,
    StubChange,
    UiTest,
    form_post,
    hidden_value,
    stub_freeze,
)


def hidden_cutoff(html: str) -> str:
    """M9 バッチのフォームの締切の欄（既定値）。"""
    m = re.search(r'name="cutoff_jst" value="([^"]*)"', html)
    if not m:
        raise AssertionError("M9 バッチの締切の欄がない")
    return m.group(1)


def _load_l5_helpers():
    """L5 のテスト部品（教材の ExamVersion と ORAL_PENDING までの fixture）を、写さずにそのまま使う。

    run_tests.py は tests/<層> だけを sys.path に入れるので、ファイルの場所から読み込む。
    読むのはテストの部品だけで、学生コードではない。
    """
    path = Path(__file__).resolve().parents[1] / "l5" / "l5_helpers.py"
    spec = importlib.util.spec_from_file_location("l5_helpers_for_l6", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------- スタブ（L3 の freeze_p2、L4 の student_quiz・submit_answers）

class StubQuizFlow:
    """L3 の freeze_p2 と、L4 の student_quiz・submit_answers の提案の形のスタブ。

    student_quiz は prepare.student_view の形に quiz_id を足したもの。学生に出してはいけない項目
    （鍵・YES/NO の区別・case_id・AC・purpose）を混ぜ、UI の許可リストを試す。
    """

    def __init__(self):
        self.freezes = []
        self.submissions = []

    def freeze_p2(self, conn, attempt_id, *, actor_id, request_id, expected_revision, use_stored_artifact=False):
        self.freezes.append({"attempt_id": attempt_id, "request_id": request_id, "expected_revision": expected_revision})
        p1 = conn.execute("SELECT snapshot_id, git_ref FROM snapshots WHERE attempt_id=? AND phase='P1'", (attempt_id,)).fetchone()
        p2 = new_id("s_")
        effects = [(
            "INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, code_sha, student_test_sha, parent_snapshot_id, git_ref)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (p2, attempt_id, "P2", "6" * 64, "7" * 64, "8" * 64, p1["snapshot_id"], p1["git_ref"]),
        )]
        for slot in (1, 2):
            qid = f"quiz-{attempt_id}-{slot}"
            # problem_json は schema で NOT NULL（学生に見せる問題の本体。鍵は入れない）
            effects.append(("INSERT INTO quizzes(quiz_id, attempt_id, p2_snapshot_id, slot, source, template_id, ac_id, problem_json)"
                            " VALUES (?,?,?,?,?,?,?,?)",
                            (qid, attempt_id, p2, slot, "student_revision", "MUT-C2-A2-01", "A2",
                             json.dumps({"slot": slot, "stub": True}, sort_keys=True))))
            effects.append(("INSERT INTO quiz_keys(quiz_id, answer_key_json) VALUES (?,?)", (qid, json.dumps({"kind": "YES"}))))
        return attempts.transition(conn, attempt_id, to_state=AttemptState.PREDICTING, expected_revision=expected_revision,
                                   request_id=request_id, body_sha="freeze_p2", actor_id=actor_id, effects=effects)

    def student_quiz(self, conn, attempt_id):
        out = []
        for slot in (1, 2):
            out.append({
                "slot": slot,
                "quiz_id": f"quiz-{attempt_id}-{slot}",
                "points": {"q1": 1, "q2": 1, "q3": 1, "q4": 2},
                "mutation": {"file": "library_submission.py", "line": 40 + slot, "before": "days = 21", "after": f"days = {20 + slot}"},
                "input": [{"call": "borrow", "args": {"copy_id": "c1", "borrower_id": "b1", "on": "2026-12-01"}, "bind": "r"}],
                "q1": {"prompt": "変異で結果が変わるか", "choices": ["YES", "NO"]},
                "q2": {"prompt": "変異後の結果", "format": {"kind": "outcome_count", "step": 0,
                                                      "items": ["指定の手順の結果（success か例外の型名）", "最後の一覧の件数"]}},
                "q3": {"prompt": "どの検査で捕まるか", "options": [{"id": "O1", "op": "borrow", "text": "期限の検査"},
                                                                {"id": "O2", "op": None, "text": "捕まらない"}]},
                "q4": {"prompt": "理由を説明する"},
                # 以下は UI が出してはいけない項目
                "answer_key": SECRET_MARKER + "-key",
                "kind": SECRET_MARKER + "-yesno",
                "case_id": SECRET_MARKER + "-case",
                "ac_id": SECRET_MARKER + "-ac",
                "purpose": SECRET_MARKER + "-purpose",
            })
        return out

    def submit_answers(self, conn, attempt_id, body, *, actor_id, request_id, expected_revision):
        """L4 の n1.mutation.submit_answers と同じ形：body は {"answers": [...]}、戻り値は (応答, 再送か)。"""
        self.submissions.append({"body": body, "request_id": request_id, "expected_revision": expected_revision})
        effects = [
            ("INSERT INTO quiz_answers(answer_id, quiz_id, q1, q2_json, q3_json, q4_text, submitted_at_utc) VALUES (?,?,?,?,?,?,?)",
             (new_id("ans_"), a["quiz_id"], a["q1"], json.dumps(a["q2"], ensure_ascii=False), json.dumps(a["q3"]), a["q4"],
              "2026-12-24T01:00:00Z"))
            for a in body["answers"]
        ]
        attempts.transition(conn, attempt_id, to_state=AttemptState.ORAL_PENDING, expected_revision=expected_revision,
                            request_id=request_id, body_sha="answers", actor_id=actor_id, effects=effects)
        return {"attempt_id": attempt_id, "state": AttemptState.ORAL_PENDING.value}, False


class StubDay3FlowTest(UiTest):
    def setUp(self):
        super().setUp()
        self.flow = StubQuizFlow()
        self.change = StubChange()
        self.install(quiz=True)
        self.student = self.login("student")
        self.aid = self.student_attempt(self.student)
        self.student_id = self.student.get("/demo/switch?role=student").json()["user_id"]
        self.assertEqual(self.save_draft(self.student, self.aid).status, 303)
        self._to_revising()

    def install(self, *, quiz: bool, freeze_p2: bool = True):
        svc.install(self.app.ctx, svc.Services(
            spec=svc.SpecGateSlot(freeze=stub_freeze, freeze_p2=self.flow.freeze_p2 if freeze_p2 else None),
            change=svc.ChangeSlot(release=self.change.release, card_for_attempt=self.change.card_for_attempt,
                                  submit_prediction=self.change.submit_prediction),
            quiz=svc.QuizSlot(student_quiz=self.flow.student_quiz, submit_answers=self.flow.submit_answers) if quiz else svc.QuizSlot(),
        ))

    def _to_revising(self):
        """AUTHORING（revision 1）から REVISING（revision 4）まで、スタブを直接呼んで進める。"""
        conn = self.app.ctx.connect()
        self.addCleanup(conn.close)
        self.conn = conn
        stub_freeze(conn, self.aid, actor_id=self.student_id, request_id="fz", expected_revision=1)
        att = attempts.get_attempt(conn, self.aid)
        self.ev = att.exam_version_id
        prof = conn.execute("SELECT user_id FROM enrollments WHERE course_id=? AND role='professor'", (att.course_id,)).fetchone()[0]
        self.change.release(conn, self.ev, prof)
        self.change.submit_prediction(conn, self.aid, change_set=["A2"], keep_set=["A8"], reasons={"change": "期間"},
                                      actor_id=self.student_id, request_id="pr", expected_revision=3)
        self.change.add_ticket(conn, self.aid, self.student_id)
        self.assertEqual(attempts.get_attempt(conn, self.aid).state, AttemptState.REVISING)

    def page(self, client=None) -> str:
        r = (client or self.student).get(f"/ui/attempts/{self.aid}")
        self.assertEqual(r.status, 200, r.text)
        return r.text

    def answer_fields(self, page: str) -> dict:
        fields = {"request_id": hidden_value(page, "request_id"), "revision": hidden_value(page, "revision")}
        for slot in (1, 2):
            fields.update({f"p{slot}_q1": "YES", f"p{slot}_q2_0": " success ", f"p{slot}_q2_1": "2",
                           f"p{slot}_q3": "O1", f"p{slot}_q4": f"問題 {slot} の理由"})
        return fields

    def test_freeze_p2_quiz_and_answers(self):
        page = self.page()
        self.assertIn("Submit the revision and freeze Part 2", page)
        r = form_post(self.student, f"/ui/attempts/{self.aid}/freeze_p2",
                      {"request_id": hidden_value(page, "request_id"), "revision": hidden_value(page, "revision"),
                       "use_stored_artifact": "1"})
        self.assertEqual(r.status, 303, r.text)
        self.assertEqual(self.flow.freezes[0]["expected_revision"], 4)

        # PREDICTING：2 問を表示する。鍵・YES/NO の区別・case_id・AC・purpose は出さない
        page = self.page()
        self.assertIn("mutation quiz (current)", page)
        for text in ("Problem 1", "Problem 2", "library_submission.py", "days = 21", "days = 22", "borrow", "変異で結果が変わるか",
                     "Number of items in the last list", "期限の検査", "捕まらない", "理由を説明する", 'name="p1_q2_1"', 'name="p2_q3"'):
            self.assertIn(text, page)
        self.assertNotIn(SECRET_MARKER, page)
        self.assertNotIn("MUT-C2-A2-01", page)

        # 教授には解答中とだけ出す
        prof = Client(self.app)
        prof.cookies = dict(self.student.cookies)
        prof.get("/demo/switch?role=professor")
        self.assertIn("The student is answering the mutation quiz", self.page(prof))
        r = form_post(prof, f"/ui/attempts/{self.aid}/quiz", self.answer_fields(page))
        self.assertEqual(r.status, 403)  # 解答は本人だけ

        r = form_post(self.student, f"/ui/attempts/{self.aid}/quiz", self.answer_fields(page))
        self.assertEqual(r.status, 303, r.text)
        sub = self.flow.submissions[0]
        self.assertEqual(sub["expected_revision"], 5)
        # L4 の本文の形：{"answers": [...]}、slot 順に 2 件
        self.assertEqual(set(sub["body"]), {"answers"})
        self.assertEqual([a["quiz_id"] for a in sub["body"]["answers"]], [f"quiz-{self.aid}-1", f"quiz-{self.aid}-2"])
        self.assertEqual(sub["body"]["answers"][0],
                         {"quiz_id": f"quiz-{self.aid}-1", "q1": "YES", "q2": ["success", "2"], "q3": "O1", "q4": "問題 1 の理由"})
        # 本物の L4 の検査も通る形であること
        from n1.mutation.answers import validate_answers
        self.assertEqual(len(validate_answers(sub["body"])), 2)

        # ORAL_PENDING：学生には提出済みと成績の待ちだけ（点・正誤・答えの中身は出さない）
        page = self.page()
        self.assertIn("waiting for oral (current)", page)
        self.assertIn("submitted", page)
        self.assertIn("After the professor finalizes the grade, only the total is shown", page)
        self.assertNotIn("問題 1 の理由", page)
        self.assertNotIn("Oral exam", page)
        self.assertNotIn(SECRET_MARKER, page)

        # PREDICTING を過ぎた後の解答は 409（解答のフォームはもう出さない）
        self.assertNotIn('action="/ui/attempts/' + self.aid + '/quiz"', page)
        again = form_post(self.student, f"/ui/attempts/{self.aid}/quiz", {"request_id": "ui-late", "revision": "6"})
        self.assertEqual(again.status, 409)

    def test_professor_cannot_freeze_p2_and_wrong_state_is_409(self):
        prof = Client(self.app)
        prof.cookies = dict(self.student.cookies)
        prof.get("/demo/switch?role=professor")
        r = form_post(prof, f"/ui/attempts/{self.aid}/freeze_p2", {"request_id": "ui-x", "revision": "4"})
        self.assertEqual(r.status, 403)
        r = form_post(self.student, f"/ui/attempts/{self.aid}/quiz", {"request_id": "ui-y", "revision": "4"})
        self.assertEqual(r.status, 409)  # REVISING では解答できない
        self.assertEqual(self.flow.freezes, [])
        self.assertEqual(self.flow.submissions, [])

    def test_not_connected_freeze_p2_quiz_and_grading_are_503(self):
        self.install(quiz=False, freeze_p2=False)
        page = self.page()
        self.assertIn("Part 2 submission: Not connected", page)
        r = form_post(self.student, f"/ui/attempts/{self.aid}/freeze_p2",
                      {"request_id": hidden_value(page, "request_id"), "revision": "4"})
        self.assertEqual(r.status, 503)
        self.assertIn("Not connected", r.text)

        self.flow.freeze_p2(self.conn, self.aid, actor_id=self.student_id, request_id="fz2", expected_revision=4)
        page = self.page()
        self.assertIn("Showing the mutation quiz: Not connected", page)
        r = form_post(self.student, f"/ui/attempts/{self.aid}/quiz", {"request_id": "ui-q", "revision": "5"})
        self.assertEqual(r.status, 503)

        # 教授：L5 が未接続なら成績・口頭・教授の枠は「未接続」、POST は 503
        prof = Client(self.app)
        prof.cookies = dict(self.student.cookies)
        prof.get("/demo/switch?role=professor")
        page = self.page(prof)
        self.assertIn("Showing the grade: Not connected", page)
        self.assertIn("Recording the professor slots: Not connected", page)
        for action in ("oral", "professor_inputs", "ready", "finalize", "refresh_ready"):
            r = form_post(prof, f"/ui/attempts/{self.aid}/{action}", {"request_id": "ui-" + action, "revision": "5"})
            self.assertEqual(r.status, 503, action)
        # M9：一覧は「未接続」、バッチの POST は教授なら 503、学生なら 403
        home = prof.get("/ui/").text
        self.assertIn("Reading sample view: Not connected", home)
        batch = {"request_id": "ui-m9", "revision": "0", "cutoff_jst": "2026-12-22T00:00:00+09:00"}
        self.assertEqual(form_post(prof, f"/ui/exam_versions/{self.ev}/m9/batches", batch).status, 503)
        self.assertEqual(form_post(self.student, f"/ui/exam_versions/{self.ev}/m9/batches", batch).status, 403)

    def test_freeze_p2_pending_shows_notice(self):
        """L3 の freeze_p2 が REVISING のまま返したら（出題の準備が保留）、「Quiz preparation on hold」を出す。"""
        calls = []

        def pending_freeze_p2(conn, attempt_id, *, actor_id, request_id, expected_revision, use_stored_artifact=False):
            # L3 と同じく、P2 は凍結して残し、状態は変えない
            calls.append(expected_revision)
            p1 = conn.execute("SELECT snapshot_id, git_ref FROM snapshots WHERE attempt_id=? AND phase='P1'", (attempt_id,)).fetchone()
            conn.execute(
                "INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, code_sha, student_test_sha, parent_snapshot_id, git_ref)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (new_id("s_"), attempt_id, "P2", "6" * 64, "7" * 64, "8" * 64, p1["snapshot_id"], p1["git_ref"]),
            )
            return attempts.get_attempt(conn, attempt_id)

        svc.install(self.app.ctx, svc.Services(spec=svc.SpecGateSlot(freeze_p2=pending_freeze_p2)))
        page = self.page()
        self.assertNotIn("Quiz preparation on hold", page)
        r = form_post(self.student, f"/ui/attempts/{self.aid}/freeze_p2",
                      {"request_id": hidden_value(page, "request_id"), "revision": hidden_value(page, "revision"),
                       "use_stored_artifact": "1"})
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual(calls, [4])
        self.assertIn("Quiz preparation on hold", r.text)
        self.assertIn("revising (Part 2) (current)", r.text)
        # 読み直しても出す（P2 は凍結済みで REVISING のまま）
        self.assertIn("Quiz preparation on hold", self.page())

    def test_detect_wires_l3_freeze_p2(self):
        """自動検出は UI 向けの n1.specgate.freeze_p2（-> Attempt）をつなぐ。HTTP 向けの service.freeze_p2 ではない。"""
        import n1.specgate as specgate

        detected = svc.Services.detect()
        self.assertIs(detected.spec.freeze_p2, specgate.freeze_p2)
        self.assertIsNot(detected.spec.freeze_p2, specgate.service.freeze_p2)

    def test_fake_run_is_labelled(self):
        # Run がなければ出さない。setUp の stub_freeze は P1 の契約 Run（fake）を書くので、Run のない別の訪問者で確かめる
        other = self.login("student")
        other_aid = self.student_attempt(other)
        fresh = other.get(f"/ui/attempts/{other_aid}")
        self.assertEqual(fresh.status, 200, fresh.text)
        self.assertNotIn("Fake run", fresh.text)
        self.conn.execute(
            "INSERT INTO runs(run_id, exam_version_id, attempt_id, purpose, phase, status, result_json) VALUES (?,?,?,?,?,?,?)",
            ("run-fake", self.ev, self.aid, "p1_contract", "P1", "ok",
             json.dumps({"runner": "fake", "cases": [{"case_id": SECRET_MARKER, "expected": SECRET_MARKER}]})),
        )
        self.conn.execute(
            "INSERT INTO runs(run_id, exam_version_id, attempt_id, purpose, phase, status, result_json) VALUES (?,?,?,?,?,?,?)",
            ("run-real", self.ev, self.aid, "p2_contract", "P2", "ok", json.dumps({"runner": "worker"})),
        )
        page = self.page()
        self.assertIn("Fake run (fake)", page)
        self.assertIn("does not execute the student", page)
        self.assertIn("Part 1 required checks", page)
        self.assertIn("worker", page)
        self.assertNotIn(SECRET_MARKER, page)  # 結果の中身（ケース・期待値）は出さない


# ---------------------------------------------------------------- 本物の L4・L5

L5 = _load_l5_helpers()
SECRET = b"k" * 32


class RealL4L5UiTest(L5.TempDirTest):
    def setUp(self):
        super().setUp()
        config = Config(data_dir=self.tmp / "data", secret=SECRET)
        config.grading_machine_inputs = L5.stub_machine_inputs
        config.quiz_machine_scorer = L5.stub_machine_scorer
        self.app = make_app(config)
        self.conn = self.app.ctx.connect()
        self.addCleanup(self.conn.close)
        L5.seed_course(self.conn)
        if self._testMethodName != "test_release_with_no_frozen_attempt":
            L5.add_frozen_attempt(self.conn, "a1", "s1")
        svc.install(self.app.ctx, svc.Services.detect())

    def client(self, user_id: str) -> Client:
        c = Client(self.app)
        c.cookies[COOKIE_NAME] = sign_session(SECRET, user_id)
        return c

    def page(self, user_id: str, path: str = "/ui/attempts/a1") -> str:
        r = self.client(user_id).get(path)
        self.assertEqual(r.status, 200, r.text)
        return r.text

    def releases(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM change_releases WHERE exam_version_id='ev1'").fetchone()[0]

    def test_release_is_idempotent_and_checks_count(self):
        home = self.page("p1", "/ui/")
        fields = {"request_id": hidden_value(home, "request_id"), "revision": hidden_value(home, "revision")}
        self.assertEqual(fields["revision"], "0")
        self.assertEqual(form_post(self.client("s1"), "/ui/exam_versions/ev1/release", fields).status, 403)
        self.assertEqual(form_post(self.client("p9"), "/ui/exam_versions/ev1/release", fields).status, 403)

        r = form_post(self.client("p1"), "/ui/exam_versions/ev1/release", fields)
        self.assertEqual(r.status, 303, r.text)
        self.assertEqual(self.releases(), 1)
        self.assertEqual(L5.state_of(self.conn, "a1"), ("CHANGE_OPEN", 3))
        # 同じフォームの再送：元の公開を返し、行も遷移も増やさない
        again = form_post(self.client("p1"), "/ui/exam_versions/ev1/release", fields)
        self.assertEqual(again.status, 303, again.text)
        self.assertEqual(self.releases(), 1)
        self.assertEqual(L5.state_of(self.conn, "a1"), ("CHANGE_OPEN", 3))
        # 新しい要求で古い件数（0）を送ると、L4 が件数違いで断る
        stale = form_post(self.client("p1"), "/ui/exam_versions/ev1/release", {"request_id": "ui-new", "revision": "0"})
        self.assertEqual(stale.status, 409, stale.text)
        home = self.page("p1", "/ui/")
        self.assertIn("Released", home)
        self.assertNotIn(" to the class", home)  # Releasedの行にはボタンを出さない

    def test_release_with_no_frozen_attempt(self):
        # setUp はこの試験だけ Attempt を作らない（凍結済み 0 件）
        home = self.page("p1", "/ui/")
        self.assertIn("No attempt is frozen yet, but you can still release", home)
        fields = {"request_id": hidden_value(home, "request_id"), "revision": hidden_value(home, "revision")}
        r = form_post(self.client("p1"), "/ui/exam_versions/ev1/release", fields)
        self.assertEqual(r.status, 303, r.text)
        self.assertEqual(self.releases(), 1)

    def oral_fields(self, question: str, request_id: str, **over) -> dict:
        body = L5.oral_body("a1", question)
        fields = {
            "request_id": request_id, "revision": "6", "question_id": question,
            "clause_id": body["clause_id"], "question_variant_id": body["question_variant_id"],
            "target_spec_sha": body["target_spec_sha"], "target_code_sha": body["target_code_sha"],
            "target_student_test_sha": body["target_student_test_sha"], "memo": body["memo"], "mode": "in_person",
        }
        fields.update({"part_score": "5/2"} if question == "q1" else {"part_result": "5", "part_basis": "5/2"})
        fields.update(over)
        return fields

    def test_professor_grades_through_ui_and_student_sees_total_only(self):
        L5.setup_oral_pending(self.conn, "a1", "s1")
        p1 = self.client("p1")
        page = self.page("p1")
        for text in ("waiting for oral (current)", "Oral exam", "C2-A2", "C2-Q1-v1", "C2-Q2-v1", "Quiz answers and Q4 scoring",
                     "説明", "Grade (professor)", "pending", "Professor slots", "Finish grading and mark it ready"):
            self.assertIn(text, page)
        # 学生の画面には口頭・Quiz の記録・鍵・内訳を出さない
        student_page = self.page("s1")
        for word in ("Oral exam", "C2-Q1", "Score Q4", "Grade (professor)", "answer_key", "Professor slots"):
            self.assertNotIn(word, student_page)
        self.assertIn("After the professor finalizes the grade, only the total is shown", student_page)
        self.assertEqual(self.client("s2").get("/ui/attempts/a1").status, 403)

        # 口頭：三点照合の不一致は L5 が 409、学生は 403、This is a resend of the same requestは記録を増やさない
        bad = form_post(p1, "/ui/attempts/a1/oral", self.oral_fields("q1", "ui-o0", target_code_sha="0" * 64))
        self.assertEqual(bad.status, 409, bad.text)
        self.assertEqual(form_post(self.client("s1"), "/ui/attempts/a1/oral", self.oral_fields("q1", "ui-os")).status, 403)
        self.assertEqual(form_post(p1, "/ui/attempts/a1/oral", self.oral_fields("q1", "ui-o1")).status, 303)
        self.assertEqual(form_post(p1, "/ui/attempts/a1/oral", self.oral_fields("q1", "ui-o1")).status, 303)
        self.assertEqual(form_post(p1, "/ui/attempts/a1/oral", self.oral_fields("q2", "ui-o2")).status, 303)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM orals").fetchone()[0], 2)  # 口頭の記録は a1 だけ

        # READY は足りないと L5 が 409
        self.assertEqual(form_post(p1, "/ui/attempts/a1/ready", {"request_id": "ui-r0", "revision": "6"}).status, 409)

        # Q4：他の Attempt の Quiz は 404
        q4 = {"request_id": "ui-q1", "revision": "6", "q4_a": "1", "q4_b": "1/2", "answer_id": "ans-a1-1"}
        self.assertEqual(form_post(p1, "/ui/attempts/a1/quizzes/quiz-a2-1/q4", q4).status, 404)
        self.assertEqual(form_post(p1, "/ui/attempts/a1/quizzes/quiz-a1-1/q4", q4).status, 303)
        q4b = {"request_id": "ui-q2", "revision": "6", "q4_a": "0", "q4_b": "1/2", "answer_id": "ans-a1-2"}
        self.assertEqual(form_post(p1, "/ui/attempts/a1/quizzes/quiz-a1-2/q4", q4b).status, 303)

        # 教授の枠：選んだ欄だけを送る。値の検査は L5（範囲外は 422）
        self.assertEqual(form_post(p1, "/ui/attempts/a1/professor_inputs",
                                   {"request_id": "ui-g0", "revision": "6", "p2_turn_decision": "7"}).status, 422)
        inputs = {"request_id": "ui-g1", "revision": "6", "p1_judgment.reason_alternative": "10",
                  "p1_judgment.cost_responsibility": "5", "p2_revision.spec_revision": "5/2", "p2_turn_decision": "10"}
        self.assertEqual(form_post(p1, "/ui/attempts/a1/professor_inputs", inputs).status, 303)

        page = self.page("p1")
        self.assertIn("81.59", page)  # L5 の計算結果（L5 のテストと同じ入力）を表示する
        self.assertIn("Scored:", page)

        self.assertEqual(form_post(p1, "/ui/attempts/a1/ready", {"request_id": "ui-r1", "revision": "6"}).status, 303)
        self.assertEqual(L5.state_of(self.conn, "a1"), ("READY", 7))
        page = self.page("p1")
        for text in ("Finalize the grade", "Refresh the grade", "Run reading sample",
                     "This answer is not in any reading sample yet"):
            self.assertIn(text, page)
        # M9 の分類がなければ L5 が 409
        self.assertEqual(form_post(p1, "/ui/attempts/a1/finalize", {"request_id": "ui-f1", "revision": "7"}).status, 409)

        # 成績の取り直し：READY のまま（revision は進まない）。学生は 403
        self.assertEqual(form_post(self.client("s1"), "/ui/attempts/a1/refresh_ready", {"request_id": "ui-rs", "revision": "7"}).status, 403)
        self.assertEqual(form_post(p1, "/ui/attempts/a1/refresh_ready", {"request_id": "ui-rr", "revision": "7"}).status, 303)
        self.assertEqual(L5.state_of(self.conn, "a1"), ("READY", 7))

        # M9 バッチ：フォームの締切の既定値は現在の JST（ミリ秒まで）。ここでは READY（M8 の記録、追記のみで
        # 時刻を戻せない）より後の締切が要るので、1 秒待って現在の時刻（秒まで）を締切にする
        page = self.page("p1")
        default = datetime.datetime.fromisoformat(hidden_cutoff(page))
        now = datetime.datetime.now(datetime.timezone.utc)
        self.assertTrue(datetime.timedelta(0) < now - default <= datetime.timedelta(minutes=2), default)
        time.sleep(1.1)
        cutoff = datetime.datetime.now(views.JST).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%S+09:00")
        batch = {"request_id": hidden_value(page, "request_id"), "revision": "0", "back": "/ui/attempts/a1",
                 "cutoff_jst": cutoff}
        self.assertEqual(form_post(self.client("s1"), "/ui/exam_versions/ev1/m9/batches", batch).status, 403)
        self.assertEqual(form_post(self.client("p9"), "/ui/exam_versions/ev1/m9/batches", batch).status, 403)
        r = form_post(p1, "/ui/exam_versions/ev1/m9/batches", batch)
        self.assertEqual(r.status, 303, r.text)
        self.assertEqual(r.header("Location"), "/ui/attempts/a1")
        self.assertEqual(form_post(p1, "/ui/exam_versions/ev1/m9/batches", batch).status, 303)  # 同じフォームの再送
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM m9_batches").fetchone()[0], 1)
        # 古いバッチの数（0）で新しい要求を送ると L5 が 409。未来の締切も 409
        stale = dict(batch, request_id="ui-m9-stale", cutoff_jst="2026-01-02T00:00:00+09:00")
        self.assertEqual(form_post(p1, "/ui/exam_versions/ev1/m9/batches", stale).status, 409)
        future = dict(batch, request_id="ui-m9-future", revision="1", cutoff_jst="2999-01-01T00:00:00+09:00")
        self.assertEqual(form_post(p1, "/ui/exam_versions/ev1/m9/batches", future).status, 409)

        page = self.page("p1")
        for text in ("2. Draw population", "Nothing flagged", "Initial draw", "The cutoff of the second and later samples is 00:00 JST"):
            self.assertIn(text, page)
        self.assertIn(batch["cutoff_jst"], page)
        # バッチが 1 件あるので、次のバッチの締切の既定値は直前の 00:00 JST
        today_midnight = datetime.datetime.now(views.JST).strftime("%Y-%m-%dT00:00:00+09:00")
        self.assertEqual(hidden_cutoff(page), today_midnight)
        home = self.page("p1", "/ui/")
        self.assertEqual(hidden_cutoff(home), today_midnight)
        self.assertIn("Reading sample", home)
        self.assertIn(batch["cutoff_jst"], home)
        # 学生には M9 も取り直しも出さない
        student_page = self.page("s1")
        for word in ("M9", "Draw", "refresh_ready", "Refresh the grade"):
            self.assertNotIn(word, student_page)
        self.assertNotIn("M9", self.page("s1", "/ui/"))

        self.assertEqual(form_post(self.client("s1"), "/ui/attempts/a1/finalize", {"request_id": "ui-fs", "revision": "7"}).status, 403)
        self.assertEqual(form_post(p1, "/ui/attempts/a1/finalize", {"request_id": "ui-f2", "revision": "7"}).status, 303)
        self.assertEqual(L5.state_of(self.conn, "a1"), ("FINAL", 8))

        page = self.page("p1")
        self.assertIn("Finalized", page)
        self.assertNotIn("Record the professor slots", page)  # FINAL の後は教授の枠を出さない

        # 学生：FINAL の後は合計だけ
        student_page = self.page("s1")
        self.assertIn("81.59", student_page)
        for word in ("Oral exam", "C2-Q1", "P1 judgment", "Cost and responsibility", "Grade (professor)", "Pending slots", "1795", "M9"):
            self.assertNotIn(word, student_page)
        # FINAL の後も、教授には M9 の区分を出す（取り直しのボタンは出さない）
        page = self.page("p1")
        self.assertIn("2. Draw population", page)
        self.assertNotIn("Refresh the grade", page)

    # ---------------------------------------------------------------- P1-TRACE・P1 contract on hold

    def install_p1_trace(self, func):
        detected = svc.Services.detect()
        svc.install(self.app.ctx, dataclasses.replace(
            detected, grading=dataclasses.replace(detected.grading, p1_trace=func)))

    def test_p1_trace_is_shown_in_professor_breakdown(self):
        calls = []

        def trace(conn, attempt_id):
            calls.append(attempt_id)
            return {"confirmed": 7, "required": 9, "pending": False, "snapshot_id": "snap-a1-p1", "items": [
                {"r_id": "R1", "ac_id": "A1", "symbol": "borrow", "test_id": "t1", "status": "confirmed"},
                {"r_id": "R3", "ac_id": "A7", "symbol": None, "test_id": None, "status": "no_test"},
            ]}

        self.install_p1_trace(trace)
        page = self.page("p1")
        self.assertIn("Trace matrix", page)
        self.assertIn("confirmed 7 / required 9", page)
        self.assertIn("Trace matrix: required pairs that were not confirmed", page)
        self.assertIn("A7", page)
        self.assertIn("no_test", page)
        self.assertEqual(calls, ["a1"])
        # 学生には内訳を出さない（p1_trace も呼ばない）
        student_page = self.page("s1")
        for word in ("P1-TRACE", "確認 7", "no_test"):
            self.assertNotIn(word, student_page)
        self.assertEqual(calls, ["a1"])

        self.install_p1_trace(lambda conn, attempt_id: {"confirmed": 0, "required": 9, "pending": True,
                                                        "snapshot_id": None, "items": []})
        self.assertIn("pending (P1 not frozen; required 9)", self.page("p1"))

        def unreadable(conn, attempt_id):
            raise NotFound("凍結した仕様を読めない")

        self.install_p1_trace(unreadable)
        page = self.page("p1")
        self.assertIn("Trace matrix could not be read: 凍結した仕様を読めない (not_found)", page)
        self.assertIn("Grade (professor)", page)  # 成績の表は落とさない

    def test_p1_contract_infra_error_shows_preparation_pending(self):
        page = self.page("p1")
        self.assertNotIn("P1 contract on hold", page)
        # runs は追記のみなので、障害の Run は時刻を明示して入れる（後で足す ok の Run より前）
        self.conn.execute(
            "INSERT INTO runs(run_id, exam_version_id, attempt_id, snapshot_id, purpose, phase, status, result_json,"
            " created_at_utc) VALUES (?,?,?,?,?,?,?,?,?)",
            ("run-p1-infra", "ev1", "a1", "snap-a1-p1", "p1_contract", "P1", "infra_error",
             json.dumps({"runner": "podman", "infra_reason": "worker_timeout", "scoring": None}), "2026-01-01T00:00:00.000Z"),
        )
        page = self.page("p1")
        self.assertIn("P1 contract on hold", page)
        self.assertIn("The Part 1 contract tests could not run because of a system failure", page)
        self.assertIn("worker_timeout", page)  # 障害の理由は教授にだけ
        student_page = self.page("s1")
        self.assertIn("P1 contract on hold", student_page)
        self.assertIn("those points are on hold", student_page)
        self.assertNotIn("worker_timeout", student_page)
        self.assertEqual(L5.state_of(self.conn, "a1"), ("FROZEN", 2))  # 凍結は済んだまま

        # 後で動かし直して ok になれば、準備保留は消える
        L5.add_run(self.conn, "run-p1-ok", "snap-a1-p1", "p1_contract", {})
        self.assertNotIn("P1 contract on hold", self.page("p1"))


class M9ViewTest(UiTest):
    def test_default_cutoff_is_now_in_jst_to_the_millisecond(self):
        # READY の直後に実行しても、READY の時刻より前にならない（以前は 1 分前を分に切り捨てていた）
        now = datetime.datetime(2026, 12, 22, 3, 0, 30, 123987, tzinfo=datetime.timezone.utc)
        self.assertEqual(views.default_cutoff_jst(now), "2026-12-22T12:00:30.123+09:00")
        midnight = datetime.datetime(2026, 12, 21, 15, 0, 10, tzinfo=datetime.timezone.utc)
        self.assertEqual(views.default_cutoff_jst(midnight), "2026-12-22T00:00:10.000+09:00")

    def test_default_cutoff_includes_attempt_that_became_ready_just_before(self):
        from n1.grading import m9 as m9_mod
        ready = datetime.datetime(2026, 12, 22, 3, 0, 30, 456000, tzinfo=datetime.timezone.utc)
        just_after = ready + datetime.timedelta(milliseconds=2)
        cutoff = m9_mod.parse_cutoff(views.default_cutoff_jst(just_after))
        self.assertGreaterEqual(cutoff, ready)
        self.assertLessEqual(cutoff, just_after)

    def test_later_batch_default_cutoff_is_previous_midnight_in_jst(self):
        # バッチが 1 件以上あれば、直前の 00:00 JST（UTC では前日の 15:00）
        now = datetime.datetime(2026, 12, 22, 3, 0, 30, tzinfo=datetime.timezone.utc)  # 12:00:30 JST
        self.assertEqual(views.default_cutoff_jst(now, batch_count=1), "2026-12-22T00:00:00+09:00")
        self.assertEqual(views.default_cutoff_jst(now, batch_count=3), "2026-12-22T00:00:00+09:00")
        before_utc_midnight = datetime.datetime(2026, 12, 21, 16, 5, tzinfo=datetime.timezone.utc)  # 01:05 JST
        self.assertEqual(views.default_cutoff_jst(before_utc_midnight, batch_count=1), "2026-12-22T00:00:00+09:00")
        just_before = datetime.datetime(2026, 12, 21, 14, 59, 59, tzinfo=datetime.timezone.utc)  # 23:59:59 JST
        self.assertEqual(views.default_cutoff_jst(just_before, batch_count=1), "2026-12-21T00:00:00+09:00")
        exactly = datetime.datetime(2026, 12, 21, 15, 0, 0, tzinfo=datetime.timezone.utc)  # 00:00:00 JST
        self.assertEqual(views.default_cutoff_jst(exactly, batch_count=1), "2026-12-22T00:00:00+09:00")

    def test_auto_detect_binds_real_l5_m9_and_refresh(self):
        import n1.grading.grade as grade_mod
        import n1.grading.m9 as m9_mod
        import n1.specgate as specgate

        detected = svc.Services.detect().grading
        self.assertIs(detected.refresh_ready_request, grade_mod.refresh_ready_request)
        for name in ("run_batch", "list_batches", "batch_count", "classification"):
            self.assertIs(getattr(detected, name), getattr(m9_mod, name), name)
        self.assertIs(detected.p1_trace, specgate.p1_trace)
