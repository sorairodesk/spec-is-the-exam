"""L5 の HTTP：401/403/409/422、再送、ORAL_PENDING → READY → FINAL、学生への応答に内訳を入れないこと。"""

from n1.api.app import Config, make_app
from n1.api.deps import COOKIE_NAME, sign_session
from n1.api.testing import Client

from l5_helpers import (
    TempDirTest,
    add_day4_rows,
    add_frozen_attempt,
    oral_body,
    seed_course,
    setup_oral_pending,
    state_of,
    stub_machine_inputs,
    stub_machine_scorer,
)

SECRET = b"k" * 32


class RoutesGradingTest(TempDirTest):
    def setUp(self):
        super().setUp()
        config = Config(data_dir=self.tmp / "data", secret=SECRET)
        config.grading_machine_inputs = stub_machine_inputs
        config.quiz_machine_scorer = stub_machine_scorer
        self.app = make_app(config)
        self.conn = self.app.ctx.connect()
        self.addCleanup(self.conn.close)
        seed_course(self.conn)
        add_frozen_attempt(self.conn, "a1", "s1")
        add_frozen_attempt(self.conn, "a2", "s2")
        setup_oral_pending(self.conn, "a1", "s1")

    def client(self, user_id):
        c = Client(self.app)
        c.cookies[COOKIE_NAME] = sign_session(SECRET, user_id)
        return c

    def post(self, user, path, body, *, req, rev):
        return self.client(user).post(path, json_body=body, headers={"X-Request-Id": req, "If-Match": str(rev)})

    def test_auth_and_headers(self):
        anon = Client(self.app)
        self.assertEqual(anon.get("/attempts/a1/grade").status, 401)
        self.assertEqual(anon.post("/attempts/a1/orals", json_body=oral_body("a1"), headers={"X-Request-Id": "x", "If-Match": "6"}).status, 401)
        for user in ("s1", "s2", "p9"):
            with self.subTest(user=user):
                self.assertEqual(self.client(user).get("/attempts/a1/orals").status, 403)
                self.assertEqual(self.client(user).get("/attempts/a1/quiz_scores").status, 403)
                self.assertEqual(self.post(user, "/attempts/a1/orals", oral_body("a1"), req="x", rev=6).status, 403)
                self.assertEqual(self.post(user, "/quizzes/quiz-a1-1/q4", {"q4_a": 1, "q4_b": 1}, req="x", rev=6).status, 403)
                self.assertEqual(self.post(user, "/attempts/a1/grade/professor_inputs", {"p2_turn_decision": 10}, req="x", rev=6).status, 403)
                self.assertEqual(self.post(user, "/attempts/a1/ready", {}, req="x", rev=6).status, 403)
        self.assertEqual(self.client("s2").get("/attempts/a1/grade").status, 403)
        self.assertEqual(self.client("p9").get("/attempts/a1/grade").status, 403)
        # ヘッダ欠落は 422、float は 422
        self.assertEqual(self.client("p1").post("/attempts/a1/orals", json_body=oral_body("a1")).status, 422)
        self.assertEqual(self.post("p1", "/quizzes/quiz-a1-1/q4", {"q4_a": 0.5, "q4_b": 1}, req="f", rev=6).status, 422)
        self.assertEqual(self.post("p1", "/quizzes/nope/q4", {"q4_a": 1, "q4_b": 1}, req="n", rev=6).status, 404)
        self.assertEqual(self.client("p1").get("/attempts/nope/grade").status, 404)

    def test_end_to_end(self):
        p1 = "p1"
        view = self.client(p1).get("/attempts/a1/orals")
        self.assertEqual(view.status, 200, view.text)
        self.assertEqual(view.json()["clause_id"], "C2-A2")

        # 三点照合の不一致は 409、版違いは 422
        self.assertEqual(self.post(p1, "/attempts/a1/orals", oral_body("a1", target_code_sha="0" * 64), req="o0", rev=6).status, 409)
        self.assertEqual(self.post(p1, "/attempts/a1/orals", oral_body("a1", question_variant_id="C2-Q9-v1"), req="o0b", rev=6).status, 422)

        r = self.post(p1, "/attempts/a1/orals", oral_body("a1", "q1"), req="o1", rev=6)
        self.assertEqual(r.status, 201, r.text)
        again = self.post(p1, "/attempts/a1/orals", oral_body("a1", "q1"), req="o1", rev=6)
        self.assertEqual(again.status, 200)
        self.assertEqual(again.header("Idempotent-Replay"), "true")
        self.assertEqual(again.json(), r.json())
        self.assertEqual(self.post(p1, "/attempts/a1/orals", oral_body("a1", "q1", memo="x"), req="o1", rev=6).status, 409)
        self.assertEqual(self.post(p1, "/attempts/a1/orals", oral_body("a1", "q2"), req="o2", rev=6).status, 201)

        # READY は足りないと 409
        self.assertEqual(self.post(p1, "/attempts/a1/ready", {}, req="r0", rev=6).status, 409)

        self.assertEqual(self.post(p1, "/quizzes/quiz-a1-1/q4", {"q4_a": 1, "q4_b": {"num": 1, "den": 2}}, req="q1", rev=6).status, 201)
        self.assertEqual(self.post(p1, "/quizzes/quiz-a1-2/q4", {"q4_a": 0, "q4_b": "1/2"}, req="q2", rev=6).status, 201)
        qs = self.client(p1).get("/attempts/a1/quiz_scores").json()
        self.assertEqual(qs["quizzes"]["1"]["score"]["display"], "3.50")

        inputs = {
            "p1_judgment.reason_alternative": 10,
            "p1_judgment.cost_responsibility": 5,
            "p2_revision.spec_revision": {"num": 5, "den": 2},
            "p2_turn_decision": 10,
        }
        self.assertEqual(self.post(p1, "/attempts/a1/grade/professor_inputs", inputs, req="g1", rev=6).status, 201)

        g = self.client(p1).get("/attempts/a1/grade")
        self.assertEqual(g.status, 200, g.text)
        cur = g.json()["current"]
        self.assertEqual(cur["pending"], [])
        self.assertEqual(cur["total"]["display"], "81.59")  # 100/11 + 24 + 97/2 = 1795/22 = 81.5909…

        # 学生には FINAL 前は何も出さない
        s = self.client("s1").get("/attempts/a1/grade")
        self.assertEqual(s.status, 200)
        self.assertEqual(s.json()["final"], None)
        self.assertNotIn("current", s.json())

        r = self.post(p1, "/attempts/a1/ready", {}, req="r1", rev=6)
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual(r.header("ETag"), '"7"')
        self.assertEqual(r.json()["attempt"]["state"], "READY")
        again = self.post(p1, "/attempts/a1/ready", {}, req="r1", rev=6)
        self.assertEqual(again.status, 200)
        self.assertEqual(again.header("Idempotent-Replay"), "true")
        self.assertEqual(again.json()["grade_id"], r.json()["grade_id"])
        # 順序違反・版違い
        self.assertEqual(self.post(p1, "/attempts/a1/ready", {}, req="r2", rev=7).status, 409)
        self.assertEqual(self.post(p1, "/attempts/a1/finalize", {}, req="f0", rev=6).status, 409)
        self.assertEqual(self.post("s1", "/attempts/a1/finalize", {}, req="f0s", rev=7).status, 403)
        # M8・M9（Day 4）の行が無いと 409
        self.assertEqual(self.post(p1, "/attempts/a1/finalize", {}, req="f1", rev=7).status, 409)
        add_day4_rows(self.conn, "a1")
        f = self.post(p1, "/attempts/a1/finalize", {}, req="f2", rev=7)
        self.assertEqual(f.status, 200, f.text)
        self.assertEqual(f.header("ETag"), '"8"')
        self.assertEqual(state_of(self.conn, "a1"), ("FINAL", 8))

        s = self.client("s1").get("/attempts/a1/grade").json()
        self.assertEqual(s["state"], "FINAL")
        self.assertEqual(s["final"]["total"]["display"], "81.59")
        self.assertEqual(s["final"]["total"]["num"], 1795)
        self.assertEqual(s["final"]["total"]["den"], 22)
        # 学生の応答に内訳・口頭・Quiz の記録・鍵を入れない
        text = self.client("s1").get("/attempts/a1/grade").text
        for word in ("sub", "oral", "quiz", "professor_inputs", "answer_key", "C2-Q1", "YES"):
            with self.subTest(word=word):
                self.assertNotIn(word, text)
        self.assertEqual(self.client("s2").get("/attempts/a1/grade").status, 403)
