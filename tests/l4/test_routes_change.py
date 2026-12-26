"""L4 の HTTP（interfaces §8）：401/403/404/409/422、再送、初回閲覧、学生への応答に鍵を入れないこと。"""

import json

from n1.api.app import Config, make_app
from n1.api.deps import COOKIE_NAME, sign_session
from n1.api.testing import Client

from l4_helpers import GOOD_PREDICTION, GOOD_TICKET, MATERIALS, TempDirTest, add_attempt, seed_course, state_of

SECRET = b"k" * 32


class RoutesChangeTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.app = make_app(Config(data_dir=self.tmp / "data", secret=SECRET))
        self.conn = self.app.ctx.connect()
        self.addCleanup(self.conn.close)
        seed_course(self.conn)
        add_attempt(self.conn, "a1", "s1")
        add_attempt(self.conn, "a2", "s2")

    def client(self, user_id):
        c = Client(self.app)
        c.cookies[COOKIE_NAME] = sign_session(SECRET, user_id)
        return c

    def release(self, user="p1", req="rel-1", rev="0"):
        return self.client(user).post(
            "/exam_versions/ev1/change_release", json_body={}, headers={"X-Request-Id": req, "If-Match": rev}
        )

    def predict(self, user="s1", body=GOOD_PREDICTION, req="pred-1", rev="3", aid="a1"):
        return self.client(user).post(f"/attempts/{aid}/prediction", json_body=body, headers={"X-Request-Id": req, "If-Match": rev})

    # ---------------------------------------------------------------- 公開
    def test_release_flow_and_replay(self):
        r = self.release()
        self.assertEqual(r.status, 201, r.text)
        body = r.json()
        self.assertEqual(body["card"], "C2")
        self.assertEqual(body["bound_attempt_ids"], ["a1", "a2"])
        self.assertEqual(state_of(self.conn, "a1"), ("CHANGE_OPEN", 3))
        # 同じ要求の再送：再配布しない
        again = self.release()
        self.assertEqual(again.status, 200, again.text)
        self.assertEqual(again.header("Idempotent-Replay"), "true")
        self.assertEqual(again.json()["change_release_id"], body["change_release_id"])
        self.assertEqual(again.json()["released_at_utc"], body["released_at_utc"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM change_releases").fetchone()[0], 1)
        # 新しい要求で If-Match 0 は版競合
        self.assertEqual(self.release(req="rel-2", rev="0").status, 409)
        # 教授の参照
        g = self.client("p1").get("/exam_versions/ev1/change_release")
        self.assertEqual(g.status, 200)
        self.assertEqual(g.json()["bound_attempt_ids"], ["a1", "a2"])

    def test_release_authz_and_headers(self):
        self.assertEqual(Client(self.app).post("/exam_versions/ev1/change_release", json_body={},
                                               headers={"X-Request-Id": "x", "If-Match": "0"}).status, 401)
        self.assertEqual(self.release(user="s1").status, 403)
        self.assertEqual(self.release(user="p9").status, 403)
        self.assertEqual(self.client("p1").post("/exam_versions/ev1/change_release", json_body={}).status, 422)
        self.assertEqual(self.client("p1").post("/exam_versions/nope/change_release", json_body={},
                                                headers={"X-Request-Id": "x", "If-Match": "0"}).status, 404)
        self.assertEqual(self.client("p1").get("/exam_versions/ev1/change_release").status, 404)
        self.assertEqual(self.client("s1").get("/exam_versions/ev1/change_release").status, 403)
        self.assertEqual(state_of(self.conn, "a1"), ("FROZEN", 2))

    def test_other_professor_cannot_replay_request_id(self):
        self.assertEqual(self.release().status, 201)
        # p9 はコースの教授ではないので、要求 ID の再利用より前に 403
        self.assertEqual(self.release(user="p9").status, 403)

    # ---------------------------------------------------------------- カード
    def test_card_view_hides_keys_and_records_first_view(self):
        self.assertEqual(self.client("s1").get("/attempts/a1/change").status, 409)  # 未公開
        self.release()
        r = self.client("s1").get("/attempts/a1/change")
        self.assertEqual(r.status, 200, r.text)
        body = r.json()
        self.assertEqual(body["card"]["card_id"], "C2")
        for hidden in ("affected_acs", "keep_acs", "eligibility", "options", "visibility", "order"):
            self.assertNotIn(hidden, body["card"])
        # 維持キーが文面に出ていない。番号ごとの公開用の文は鍵に関係なく 14 個全部に付くので別に見る
        card_text = {k: v for k, v in body["card"].items() if k != "choice_labels"}
        self.assertNotIn("A8", str(card_text))
        self.assertEqual(sorted(body["card"]["choice_labels"]), sorted(body["options_presented"]))
        self.assertEqual(len(body["options_presented"]), 14)
        first = body["first_viewed_at_utc"]
        self.assertEqual(self.client("s1").get("/attempts/a1/change").json()["first_viewed_at_utc"], first)
        # 他人の Attempt は 403、教授の閲覧は記録しない
        self.assertEqual(self.client("s2").get("/attempts/a1/change").status, 403)
        prof = self.client("p1").get("/attempts/a2/change")
        self.assertEqual(prof.status, 200)
        self.assertIsNone(prof.json()["first_viewed_at_utc"])
        self.assertIn("affected_acs", prof.json()["card"])
        self.assertEqual(prof.json()["binding"]["p1_snapshot_id"], "snap-a2-p1")
        self.assertEqual(self.client("p9").get("/attempts/a1/change").status, 403)

    def test_options_shown_only_after_change_ticket(self):
        """対応案（recommended を含む）は、変更票の確定後だけ。予測の確定後でも、票の前は出さない（interfaces §9.10）。"""
        self.release()
        self.assertNotIn("options", self.client("s1").get("/attempts/a1/change").json()["card"])
        self.assertEqual(self.predict().status, 200)
        body = self.client("s1").get("/attempts/a1/change").json()
        self.assertNotIn("options", body["card"])
        self.assertNotIn("recommended", json.dumps(body, ensure_ascii=False))
        self.assertTrue(body["prediction_fixed"])
        r = self.client("s1").post("/attempts/a1/change-ticket", json_body=GOOD_TICKET,
                                   headers={"X-Request-Id": "tk", "If-Match": "4"})
        self.assertEqual(r.status, 201, r.text)
        body = self.client("s1").get("/attempts/a1/change").json()
        self.assertIn("options", body["card"])
        self.assertIn("recommended", body["card"]["options"][0])
        # 他の学生（票なし）には出ない
        self.assertNotIn("options", self.client("s2").get("/attempts/a2/change").json()["card"])

    def test_legacy_attempt_past_p2_without_ticket_still_sees_options(self):
        self.release()
        self.assertEqual(self.predict().status, 200)
        self.conn.execute("UPDATE attempts SET state='PREDICTING' WHERE attempt_id='a1'")
        self.assertIn("options", self.client("s1").get("/attempts/a1/change").json()["card"])

    # ---------------------------------------------------------------- 影響予測
    def test_prediction_flow(self):
        self.assertEqual(self.predict(rev="2").status, 409)  # 公開前
        self.release()
        r = self.predict()
        self.assertEqual(r.status, 200, r.text)
        body = r.json()
        self.assertEqual((body["state"], body["revision"]), ("REVISING", 4))
        for leaked in ("m5", "change_keys", "keep_keys", "answer_key_version"):
            self.assertNotIn(leaked, body)
        again = self.predict()
        self.assertEqual(again.status, 200)
        self.assertEqual(again.header("Idempotent-Replay"), "true")
        self.assertEqual(again.json(), body)
        self.assertEqual(self.predict(body={**GOOD_PREDICTION, "keep_set": ["A9"]}).status, 409)  # 本文違いの再送
        self.assertEqual(self.predict(req="pred-2", rev="4").status, 409)  # REVISING から再提出はできない
        mine = self.client("s1").get("/attempts/a1/prediction").json()
        self.assertNotIn("m5", mine)
        self.assertNotIn("answer_key_version", mine)
        prof = self.client("p1").get("/attempts/a1/prediction").json()
        self.assertEqual(prof["m5"]["total"], {"num": 10, "den": 1})
        self.assertEqual(self.client("s2").get("/attempts/a1/prediction").status, 403)

    def test_prediction_errors(self):
        self.release()
        self.assertEqual(self.predict(user="s2").status, 403)
        self.assertEqual(self.predict(user="p1").status, 403)
        self.assertEqual(self.predict(rev="2").status, 409)
        cases = [
            {**GOOD_PREDICTION, "change_set": ["R3", "Z1"]},
            {**GOOD_PREDICTION, "change_set": ["R3", "R3"]},
            {**GOOD_PREDICTION, "keep_set": ["R3"]},
            {**GOOD_PREDICTION, "keep_set": []},
            {**GOOD_PREDICTION, "reasons": {"change": "", "keep": "x"}},
        ]
        for i, body in enumerate(cases):
            with self.subTest(i=i):
                self.assertEqual(self.predict(body=body, req=f"bad-{i}").status, 422)
        self.assertEqual(self.client("s1").post("/attempts/a1/prediction", json_body=GOOD_PREDICTION).status, 422)
        self.assertEqual(state_of(self.conn, "a1"), ("CHANGE_OPEN", 3))
        self.assertEqual(self.client("s1").get("/attempts/a1/prediction").status, 404)
        ok = self.predict(body={**GOOD_PREDICTION, "keep_set": [], "none_keep": True}, req="good")
        self.assertEqual(ok.status, 200, ok.text)
        self.assertEqual(ok.json()["keep_set"], [])


DEMO_DRAFT = {"schema": "n1.spec/v1", "fields": {"purpose": "貸出期間を管理する", "io": "", "classes": "", "acceptance": "", "tradeoffs": ""}}
DEMO_DECISION = {"reason": "R3 の期間を一箇所で変えたい", "rejected_alternative": "画面にも14日を直書きする案", "cost": "専用の方針クラスが1つ増える"}
# 凍結では学生のコードを実行しない（L3 が文字列として証拠の git に保存するだけ）
DEMO_CODE = {"library_submission.py": "def borrow(state, copy_id, user_id, borrowed_on):\n    raise NotImplementedError\n"}
DEMO_TESTS = {"test_library.py": "def test_placeholder():\n    assert True\n"}


class DemoRouteTest(TempDirTest):
    """合成デモ：L1 が L0 の固定 commit の資産で正規に承認した ExamVersion を、デモの教授が公開できる。"""

    def h(self, req, rev):
        return {"X-Request-Id": req, "If-Match": str(rev)}

    def test_demo_professor_releases_and_student_predicts(self):
        app = make_app(Config(data_dir=self.tmp / "data", secret=SECRET))
        student = Client(app)
        info = student.get("/demo/login?role=student").json()
        aid = info["attempt_id"]

        # DRAFT → AUTHORING → FROZEN（L3 の HTTP）
        self.assertEqual(student.post(f"/attempts/{aid}/draft", json_body=DEMO_DRAFT, headers=self.h("draft", 0)).status, 200)
        self.assertEqual(student.post(f"/attempts/{aid}/decisions", json_body=DEMO_DECISION, headers=self.h("d1", 1)).status, 201)
        spec = json.loads((MATERIALS / "fixtures" / "dev" / "spec-1.json").read_text(encoding="utf-8"))
        frozen = student.post(f"/attempts/{aid}/freeze", json_body={"spec": spec, "code_files": DEMO_CODE, "test_files": DEMO_TESTS},
                              headers=self.h("f1", 1))
        self.assertEqual(frozen.status, 200, frozen.text)
        self.assertEqual(frozen.json()["state"], "FROZEN")
        self.assertEqual(student.get(f"/attempts/{aid}/change").status, 409)  # 公開前

        prof = Client(app)
        prof.cookies = dict(student.cookies)
        self.assertEqual(prof.get("/demo/switch?role=professor").status, 200)
        conn = app.ctx.connect()
        self.addCleanup(conn.close)
        ev = conn.execute("SELECT exam_version_id FROM attempts WHERE attempt_id=?", (aid,)).fetchone()[0]
        self.assertEqual(student.post(f"/exam_versions/{ev}/change_release", json_body={}, headers=self.h("rel", 0)).status, 403)
        r = prof.post(f"/exam_versions/{ev}/change_release", json_body={}, headers=self.h("rel", 0))
        self.assertEqual(r.status, 201, r.text)
        self.assertEqual(r.json()["card"], "C2")
        self.assertIn(aid, r.json()["bound_attempt_ids"])
        self.assertEqual(state_of(conn, aid), ("CHANGE_OPEN", 3))

        card = student.get(f"/attempts/{aid}/change")
        self.assertEqual(card.status, 200, card.text)
        self.assertEqual(card.json()["card"]["card_id"], "C2")
        self.assertNotIn("affected_acs", card.json()["card"])
        self.assertIsNotNone(card.json()["first_viewed_at_utc"])

        pred = student.post(f"/attempts/{aid}/prediction", json_body=GOOD_PREDICTION, headers=self.h("p1", 3))
        self.assertEqual(pred.status, 200, pred.text)
        self.assertEqual((pred.json()["state"], pred.json()["revision"]), ("REVISING", 4))
        m5 = prof.get(f"/attempts/{aid}/prediction").json()["m5"]
        self.assertEqual(m5["total"], {"num": 10, "den": 1})
