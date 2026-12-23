"""レビュー指摘（#27 #35 #55）の回帰テスト。

配点 PUT の再送、記述の判定の choice の型、M9 の締切以前の分類、GET prediction と成績の鍵の一致、
改訂の通知の M5 の項目、承認後に予測した答案が固定した対象に入らないこと、対象の行がない以前の改訂。
"""

import time
from fractions import Fraction as F

from n1.api.app import Config, make_app
from n1.api.deps import COOKIE_NAME, sign_session
from n1.api.testing import Client
from n1.grading import amend, grade

from l5_helpers import predict, stub_machine_inputs
from test_amend import BODY, NEW_KEY, AmendBase, jst_now
import test_routes_grading as routes_test
from test_points_v2 import ANSWER, V2_POINTS
from v2_helpers import TestResolver, add_attempt, proposal, register_v2, seed_users
from l5_helpers import TempDirTest

SECRET = b"k" * 32


class V2RoutesBase(TempDirTest):
    def setUp(self):
        super().setUp()
        self.res = TestResolver()
        config = Config(data_dir=self.tmp / "data", secret=SECRET)
        config.materials_resolver = self.res
        self.app = make_app(config)
        self.conn = self.app.ctx.connect()
        self.addCleanup(self.conn.close)
        seed_users(self.conn)
        register_v2(self.conn, self.res, proposals=[proposal("stack_rationale", ANSWER, "partly")])
        add_attempt(self.conn, "a1", "s1", "DRAFT", revision=1)

    def mut(self, user, method, path, body, req, rev=None):
        c = Client(self.app)
        c.cookies[COOKIE_NAME] = sign_session(SECRET, user)
        h = {"X-Request-Id": req}
        if rev is not None:
            h["If-Match"] = str(rev)
        return getattr(c, method)(path, json_body=body, headers=h)


class PointsReplayTest(V2RoutesBase):
    PATH = "/exam-versions/ev1/points"

    def test_same_request_id_returns_same_result_and_saves_once(self):
        body = dict(V2_POINTS, behavior=30, spec=5)
        first = self.mut("p1", "put", self.PATH, body, "pr1", 0)
        self.assertEqual(first.status, 200, first.text)
        again = self.mut("p1", "put", self.PATH, body, "pr1", 0)
        self.assertEqual((again.status, again.header("Idempotent-Replay")), (200, "true"))
        self.assertEqual(again.json(), first.json())
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM exam_points").fetchone()[0], 1)

    def test_stale_if_match_is_409_and_same_id_other_body_is_409(self):
        body = dict(V2_POINTS, behavior=30, spec=5)
        self.assertEqual(self.mut("p1", "put", self.PATH, body, "pr1", 0).status, 200)
        # 古い版（保存は 1 件になった）
        self.assertEqual(self.mut("p1", "put", self.PATH, dict(V2_POINTS), "pr2", 0).status, 409)
        # 同じ request id に別の本文
        self.assertEqual(self.mut("p1", "put", self.PATH, dict(V2_POINTS), "pr1", 1).status, 409)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM exam_points").fetchone()[0], 1)


class ChoiceTypeTest(V2RoutesBase):
    def test_non_string_choice_is_422(self):
        self.conn.execute("UPDATE attempts SET state='FROZEN', revision=2 WHERE attempt_id='a1'")
        path = "/attempts/a1/written/stack_rationale/decision"
        for i, bad in enumerate(([], {}, 1, None, ["right"])):
            with self.subTest(choice=bad):
                self.assertEqual(self.mut("p1", "post", path, {"choice": bad}, f"c{i}", 2).status, 422)


class M9PreCutoffTest(AmendBase):
    """区分は締切以前の最新の M8 で決める。締切のあとに足された M8 は、締切時点の母集団を変えない。"""

    def test_late_m8_row_does_not_change_the_classification(self):
        self.fill("a1")
        self.ready_of("a1")
        time.sleep(0.02)
        cutoff = jst_now()
        time.sleep(0.02)
        # 締切のあとに、②を算出できない M8 が別の READY の成績に付いた
        self.conn.execute(
            "INSERT INTO grades(grade_id, attempt_id, evidence_key_json, components_json, state)"
            " VALUES ('g-late','a1','{}','{}','ready')")
        self.conn.execute(
            "INSERT INTO m8_results(attempt_id, grade_id, format_gap_json, delta_json, source)"
            " VALUES ('a1','g-late','{}','{\"na\": \"後から\"}','test')")
        view, _ = self.batch(cutoff)
        self.assertIn(self.category(view, "a1"), ("flag", "sample_pool"))


class PredictionKeyTest(routes_test.RoutesBase):
    """GET /attempts/{id}/prediction の採点は、成績と同じ適用鍵（改訂の適用後を含む）。"""

    def total(self):
        r = self.client("p1").get("/attempts/a1/prediction")
        self.assertEqual(r.status, 200, r.text)
        m5 = r.json()["m5"]
        return F(m5["total"]["num"], m5["total"]["den"]), m5

    def grade_total(self):
        g = grade.current_grade(self.conn, "a1", machine_inputs=stub_machine_inputs)
        return g["grade"]["slots"]["P2-PREDICT"]["value"]

    def test_same_key_as_grade_before_and_after_amendment(self):
        before, m5 = self.total()
        self.assertEqual((before, m5["key_amendments"]), (10, []))
        self.assertEqual(before, self.grade_total())
        plan = self.client("p1").post("/exam_versions/ev1/amendments/plan", json_body=BODY).json()
        r = self.post("p1", "/exam_versions/ev1/amendments", {**BODY, "plan_sha": plan["plan_sha"]}, req="am1", rev=0)
        self.assertEqual(r.status, 201, r.text)
        after, m5 = self.total()
        self.assertEqual(after, F(25, 3))
        self.assertEqual(m5["key_amendments"], [r.json()["amendment"]["amendment_id"]])
        self.assertEqual(after, self.grade_total())


class NoticeM5Test(AmendBase):
    def test_notice_carries_m5_old_new_and_changed(self):
        resp, _ = self.approve()
        self.recalc(resp["amendment"]["amendment_id"])
        n = amend.notices(self.conn, "a1", for_student=False)[0]
        self.assertEqual((n["m5_old"], n["m5_new"], n["m5_changed"]),
                         ({"num": 10, "den": 1}, {"num": 25, "den": 3}, True))
        # 本人は FINAL の前は点も鍵も見ない
        s = amend.notices(self.conn, "a1", for_student=True)[0]
        self.assertEqual((s["m5_old"], s["m5_new"], s["m5_changed"]), (None, None, None))


class FrozenTargetsTest(AmendBase):
    def test_predictor_after_approval_is_not_a_target(self):
        resp, _ = self.approve()
        aid = resp["amendment"]["amendment_id"]
        self.assertEqual([t["attempt_id"] for t in resp["plan"]["targets"]], ["a1"])
        # 承認のあとに a2 が予測を出す
        predict(self.conn, "a2", "s2")
        out = self.recalc(aid)
        self.assertEqual([r["attempt_id"] for r in out["results"]], ["a1"])
        self.assertTrue(out["complete"])
        self.assertEqual([t["attempt_id"] for t in amend.frozen_targets(self.conn, aid)], ["a1"])
        self.assertEqual(amend.notices(self.conn, "a2", for_student=False), [])

    def test_amendment_without_target_rows_uses_the_approved_plan(self):
        # 対象の行が追記のみなので、以前の版（行なし）は、承認の記録の複製で作る
        resp, _ = self.approve()
        self.assertTrue(self.recalc(resp["amendment"]["amendment_id"])["complete"])
        old = resp["amendment"]["amendment_id"]
        aid = "amd_legacy"
        self.conn.execute(
            "INSERT INTO rubric_amendments(amendment_id, exam_version_id, parent_key_version, item_id,"
            " old_acceptance_json, new_acceptance_json, reason, approved_by, approved_at_utc, sha256)"
            " SELECT ?, exam_version_id, parent_key_version, item_id, old_acceptance_json, new_acceptance_json,"
            " reason, approved_by, approved_at_utc, sha256 FROM rubric_amendments WHERE amendment_id=?", (aid, old))
        row = self.conn.execute("SELECT * FROM idempotency WHERE scope=?", (amend.amend_scope("ev1"),)).fetchone()
        self.conn.execute(
            "INSERT INTO idempotency(scope, request_id, body_sha, response_json) VALUES (?,?,?,?)",
            (row["scope"], "legacy", "legacy-sha", row["response_json"].replace(old, aid)))
        targets = amend.frozen_targets(self.conn, aid)
        self.assertEqual([t["attempt_id"] for t in targets], ["a1"])
        self.assertEqual(targets[0]["m5_new"], {"num": 25, "den": 3})
        status = amend.recalc_status(self.conn, aid)
        self.assertEqual((status["pending"], status["complete"]), (["a1"], False))
        self.assertTrue(self.recalc(aid)["complete"])
        # 行は書き足さない
        self.assertEqual(self.count("rubric_amendment_targets", "amendment_id=?", (aid,)), 0)
