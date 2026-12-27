"""変異 Quiz の出題の書き込み・回答の受け付け（PREDICTING → ORAL_PENDING）・Q1–Q3 の機械採点。

P2 凍結（REVISING → PREDICTING）は L3 の担当なので、ここでは L3 の代わりに
`quiz_effects(...)` を `attempts.transition` に渡す。Run は偽の runner（学生コードは実行しない）。
quizzes.problem_json（NOT NULL）は L1 の 39d8dbc で入った。
"""

import json
import unittest

from n1.api.app import Config, make_app
from n1.api.deps import COOKIE_NAME, sign_session
from n1.api.testing import Client
from n1.change import prediction as prediction_mod
from n1.change import publication as release_mod
from n1.change import ticket as ticket_mod
from n1.contracts import Forbidden, IdempotencyConflict, InvalidRequest, NotFound, RevisionConflict, StateConflict
from n1.core import attempts, canonical
from n1.grading import quiz as grading_quiz
from n1.mutation import (build_quiz_pair, quiz_effects, quiz_views, score_machine, slot_order, student_quiz,
                         submit_answers)

from l4_helpers import GOOD_PREDICTION, GOOD_TICKET, TempDirTest, add_attempt, seed_course, state_of
from test_mutation_pair import setup as pair_setup

SECRET = b"k" * 32
LEAKS = ("-YES", "-NO", "MUT_", "WITNESS", "2026-12-15", "answer_key", "MUT-C2", "case_id")


class AnswerFlowBase(TempDirTest):
    def setUp(self):
        super().setUp()
        self.app = make_app(Config(data_dir=self.tmp / "data", secret=SECRET))
        self.conn = self.app.ctx.connect()
        self.addCleanup(self.conn.close)
        seed_course(self.conn)
        add_attempt(self.conn, "a1", "s1")
        add_attempt(self.conn, "a2", "s2")
        release_mod.release(self.conn, "ev1", "p1")
        prediction_mod.submit_prediction(
            self.conn, "a1", change_set=GOOD_PREDICTION["change_set"], keep_set=GOOD_PREDICTION["keep_set"],
            reasons=GOOD_PREDICTION["reasons"], actor_id="s1", request_id="pred-a1", expected_revision=3,
        )
        self.assertEqual(state_of(self.conn, "a1"), ("REVISING", 4))

    def freeze_p2(self, attempt_id="a1", actor="s1"):
        """L3 の P2 凍結の代わり：P2 snapshot と Quiz 2 問を、遷移と同じ取引で書く。"""
        ticket_mod.submit_ticket(self.conn, attempt_id, actor, GOOD_TICKET, request_id=f"tk-{attempt_id}",
                                 expected_revision=4)  # P2 の凍結の前に変更票（interfaces §9.10）
        t, files, runner = pair_setup()
        self.pair = build_quiz_pair(files, t, runner=runner)
        order = slot_order(t)
        p2 = f"snap-{attempt_id}-p2"
        sha = lambda part: canonical.sha256({"attempt": attempt_id, "p2": part})  # noqa: E731
        effects = [(
            "INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, code_sha, student_test_sha,"
            " parent_snapshot_id, git_ref) VALUES (?,?,'P2',?,?,?,?,?)",
            (p2, attempt_id, sha("spec"), sha("code"), sha("test"), f"snap-{attempt_id}-p1", "1" * 40),
        )]
        quiz_rows, self.views = quiz_effects(self.pair, t, order, attempt_id=attempt_id, p2_snapshot_id=p2,
                                             quiz_ids=(f"q-{attempt_id}-1", f"q-{attempt_id}-2"))
        attempts.transition(self.conn, attempt_id, to_state="PREDICTING", expected_revision=4,
                            request_id=f"p2-{attempt_id}", body_sha="x", actor_id=actor,
                            effects=effects + quiz_rows)
        self.assertEqual(state_of(self.conn, attempt_id), ("PREDICTING", 5))

    def key(self, slot):
        return json.loads(self.conn.execute("SELECT answer_key_json FROM quiz_keys WHERE quiz_id=?",
                                            (f"q-a1-{slot}",)).fetchone()[0])

    def correct_body(self):
        out = []
        for slot in (1, 2):
            k = self.key(slot)
            out.append({"quiz_id": f"q-a1-{slot}", "q1": k["q1"], "q2": k["q2"], "q3": k["q3"][0],
                        "q4": "変異で標準期間が 14 日になり、期限が変わる"})
        return {"answers": out}


class StudentQuizTest(AnswerFlowBase):
    """L6 の画面が呼ぶ n1.mutation.student_quiz。"""

    def test_before_freeze_is_conflict(self):
        with self.assertRaises(StateConflict):
            student_quiz(self.conn, "a1")

    def test_student_view_with_quiz_id(self):
        self.freeze_p2()
        got = student_quiz(self.conn, "a1")
        self.assertEqual([q["quiz_id"] for q in got], ["q-a1-1", "q-a1-2"])
        self.assertEqual([q["slot"] for q in got], [1, 2])
        for q, view in zip(got, self.views):
            self.assertEqual({k: v for k, v in q.items() if k != "quiz_id"}, view)
            # Q2 の入力欄の形（items）が入っている
            self.assertIsInstance(q["q2"]["format"]["items"], list)
            self.assertTrue(q["q2"]["format"]["items"])
            self.assertEqual(q["q1"]["choices"], ["YES", "NO"])
        text = json.dumps(got, ensure_ascii=False)
        for leak in LEAKS + ("\"key\"", "\"q1\": \"YES\"", "\"q1\": \"NO\"", "source", "template_id"):
            self.assertNotIn(leak, text)

    def test_superseded_quiz_is_hidden(self):
        self.freeze_p2()
        self.conn.execute("INSERT INTO quizzes(quiz_id, attempt_id, p2_snapshot_id, slot, source, fallback_reason,"
                          " template_id, ac_id, problem_sha, problem_json, original_run_id, mutant_run_id, key_ref)"
                          " SELECT 'q-a1-1b', attempt_id, p2_snapshot_id, slot, source, fallback_reason, template_id,"
                          " ac_id, problem_sha, problem_json, original_run_id, mutant_run_id, key_ref"
                          " FROM quizzes WHERE quiz_id='q-a1-1'")
        self.conn.execute("UPDATE quizzes SET superseded_by='q-a1-1b' WHERE quiz_id='q-a1-1'")
        self.conn.commit()
        self.assertEqual([q["quiz_id"] for q in student_quiz(self.conn, "a1")], ["q-a1-1b", "q-a1-2"])


class SubmitAnswersTest(AnswerFlowBase):
    def submit(self, body, *, actor="s1", req="ans-1", rev=5):
        return submit_answers(self.conn, "a1", body, actor_id=actor, request_id=req, expected_revision=rev)

    def test_problem_json_written(self):
        self.freeze_p2()
        rows = self.conn.execute("SELECT problem_json, problem_sha FROM quizzes WHERE attempt_id='a1' ORDER BY slot")
        for row, view in zip(rows, self.views):
            self.assertEqual(json.loads(row["problem_json"]), view)
            self.assertEqual(row["problem_sha"], canonical.sha256(view))

    def test_requires_predicting(self):
        with self.assertRaises(StateConflict):
            self.submit({"answers": []})

    def test_submit_correct_and_replay(self):
        self.freeze_p2()
        body = self.correct_body()
        res, replayed = self.submit(body)
        self.assertFalse(replayed)
        self.assertEqual((res["state"], res["revision"]), ("ORAL_PENDING", 6))
        self.assertEqual([a["slot"] for a in res["answers"]], [1, 2])
        text = json.dumps(res, ensure_ascii=False)
        for leak in ("YES", "NO\"", "2026-12-15", "O1", "key", "score"):
            self.assertNotIn(leak, text)
        self.assertEqual(state_of(self.conn, "a1"), ("ORAL_PENDING", 6))
        again, replayed = self.submit(body)
        self.assertTrue(replayed)
        self.assertEqual(again, res)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM quiz_answers").fetchone()[0], 2)
        # 同じ要求 ID で本文が違えば 409
        body2 = json.loads(json.dumps(body))
        body2["answers"][0]["q4"] = "別の文"
        with self.assertRaises(IdempotencyConflict):
            self.submit(body2)
        # Q1–Q3 は全問正解
        for a in res["answers"]:
            self.assertEqual(score_machine(self.conn, a["quiz_id"], a["answer_id"]), {"q1": 1, "q2": 1, "q3": 1})

    def test_wrong_answers_are_accepted_and_scored_zero(self):
        self.freeze_p2()
        body = self.correct_body()
        body["answers"][0].update({"q1": "NO", "q2": ["2099-01-01"], "q3": ["O9"]})
        body["answers"][1]["q1"] = "YES"
        res, _ = self.submit(body)
        s1 = score_machine(self.conn, "q-a1-1", res["answers"][0]["answer_id"])
        s2 = score_machine(self.conn, "q-a1-2", res["answers"][1]["answer_id"])
        self.assertEqual(s1, {"q1": 0, "q2": 0, "q3": 0})
        self.assertEqual(s2, {"q1": 0, "q2": 1, "q3": 1})
        for v in (*s1.values(), *s2.values()):
            self.assertIs(type(v), int)

    def test_score_machine_not_found(self):
        self.freeze_p2()
        res, _ = self.submit(self.correct_body())
        with self.assertRaises(NotFound):
            score_machine(self.conn, "nope", res["answers"][0]["answer_id"])
        with self.assertRaises(NotFound):
            score_machine(self.conn, "q-a1-1", "nope")
        with self.assertRaises(NotFound):  # 別の Quiz の回答
            score_machine(self.conn, "q-a1-1", res["answers"][1]["answer_id"])

    def test_bad_shapes_are_422(self):
        self.freeze_p2()
        good = self.correct_body()
        bad = []
        bad.append({"answers": good["answers"][:1]})
        bad.append({"answers": good["answers"], "extra": 1})
        bad.append({"answers": [good["answers"][0], good["answers"][0]]})
        for mutate in (
            lambda a: a.update(q2=[]),
            lambda a: a.update(q2="2026-12-15"),
            lambda a: a.update(q2=[True]),
            lambda a: a.update(q2=[1.5]),
            lambda a: a.update(q3=["O1", "O2"]),
            lambda a: a.update(q1=1),
            lambda a: a.update(q4="x" * 4001),
            lambda a: a.update(extra="x"),
            lambda a: a.pop("q4"),
            lambda a: a.update(quiz_id="q-a2-1"),
        ):
            b = json.loads(json.dumps(good))
            mutate(b["answers"][0])
            bad.append(b)
        for i, b in enumerate(bad):
            with self.subTest(i=i):
                with self.assertRaises(InvalidRequest):
                    self.submit(b, req=f"bad-{i}")
        self.assertEqual(state_of(self.conn, "a1"), ("PREDICTING", 5))

    def test_owner_and_revision(self):
        self.freeze_p2()
        with self.assertRaises(Forbidden):
            self.submit(self.correct_body(), actor="s2")
        with self.assertRaises(RevisionConflict):
            self.submit(self.correct_body(), rev=4)
        self.assertEqual(state_of(self.conn, "a1"), ("PREDICTING", 5))

    def test_superseded_quiz_is_not_active(self):
        self.freeze_p2()
        self.conn.execute("UPDATE quizzes SET superseded_by='q-a1-2' WHERE quiz_id='q-a1-1'")
        with self.assertRaises(StateConflict):
            self.submit(self.correct_body())

    def test_l5_record_q4_with_real_scorer(self):
        self.freeze_p2()
        body = self.correct_body()
        body["answers"][0]["q3"] = "O9"
        res, _ = self.submit(body)
        out, replayed = grading_quiz.record_q4(
            self.conn, "q-a1-1", {"q4_a": 1, "q4_b": 1}, scored_by="p1", request_id="q4-1",
            expected_revision=6, machine_scorer=score_machine,
        )
        self.assertFalse(replayed)
        self.assertEqual((out["q1"], out["q2"], out["q3"]), (1, 1, 0))
        row = self.conn.execute("SELECT q1, q2, q3 FROM quiz_scores WHERE quiz_id='q-a1-1'").fetchone()
        self.assertEqual(tuple(row), (1, 1, 0))
        self.assertIs(grading_quiz.default_machine_scorer(), score_machine)
        self.assertEqual(res["answers"][0]["answer_id"], out["answer_id"])


class QuizRoutesTest(AnswerFlowBase):
    def client(self, user_id):
        c = Client(self.app)
        c.cookies[COOKIE_NAME] = sign_session(SECRET, user_id)
        return c

    def post(self, body, *, user="s1", req="ans-1", rev="5", aid="a1"):
        return self.client(user).post(f"/attempts/{aid}/quiz_answers", json_body=body,
                                      headers={"X-Request-Id": req, "If-Match": rev})

    def test_get_before_quiz_is_409(self):
        self.assertEqual(self.client("s1").get("/attempts/a1/quizzes").status, 409)

    def test_student_view_hides_keys(self):
        self.freeze_p2()
        r = self.client("s1").get("/attempts/a1/quizzes")
        self.assertEqual(r.status, 200, r.text)
        body = r.json()
        self.assertEqual((body["state"], body["revision"]), ("PREDICTING", 5))
        self.assertEqual([q["slot"] for q in body["quizzes"]], [1, 2])
        self.assertEqual([q["problem"] for q in body["quizzes"]], self.views)
        text = json.dumps(body, ensure_ascii=False)
        for leak in LEAKS + ("source", "fallback_reason", "template_id", "run_id"):
            self.assertNotIn(leak, text)
        self.assertEqual(self.client("s2").get("/attempts/a1/quizzes").status, 403)
        self.assertEqual(self.client("p9").get("/attempts/a1/quizzes").status, 403)

    def test_professor_view_has_keys(self):
        self.freeze_p2()
        r = self.client("p1").get("/attempts/a1/quizzes")
        self.assertEqual(r.status, 200, r.text)
        q1 = r.json()["quizzes"][0]
        self.assertEqual(q1["answer_key"]["q1"], "YES")
        self.assertEqual(q1["source"], "student_revision")
        self.assertEqual(q1["template_id"], "MUT-C2-A2-01")

    def test_post_flow(self):
        self.freeze_p2()
        body = {"answers": []}
        for slot in (1, 2):
            k = self.key(slot)
            body["answers"].append({"quiz_id": f"q-a1-{slot}", "q1": k["q1"], "q2": k["q2"], "q3": k["q3"],
                                    "q4": "説明"})
        self.assertEqual(self.post(body, user="s2").status, 403)
        self.assertEqual(self.post(body, user="p1").status, 403)
        self.assertEqual(self.post(body, rev="4").status, 409)
        bad = json.loads(json.dumps(body))
        bad["answers"][0]["q2"] = []
        self.assertEqual(self.post(bad, req="bad").status, 422)
        self.assertEqual(self.client("s1").post("/attempts/a1/quiz_answers", json_body=body).status, 422)
        r = self.post(body)
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual((r.json()["state"], r.json()["revision"]), ("ORAL_PENDING", 6))
        self.assertNotIn("YES", r.text)
        again = self.post(body)
        self.assertEqual(again.status, 200)
        self.assertEqual(again.header("Idempotent-Replay"), "true")
        self.assertEqual(again.json(), r.json())
        # 回答後も学生は問題を見られる（鍵は見えない）
        g = self.client("s1").get("/attempts/a1/quizzes")
        self.assertEqual(g.status, 200)
        self.assertNotIn("answer_key", g.text)
        # 状態が違えば 409
        self.assertEqual(self.post(body, req="ans-2", rev="6").status, 409)


if __name__ == "__main__":
    unittest.main()
