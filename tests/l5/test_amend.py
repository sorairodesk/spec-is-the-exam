"""RubricAmendment（設計 §3.1・§5）と、再計算での M8 の同期・M9 を引き直さないこと（P3-4）、
READY の時刻（P3-7）。

鍵の例：C2 の M5 の変更キーは台帳で {R3, A2}、維持キーは {A8, A9}。fixture の予測は鍵と同じ集合なので 10 点。
変更キーに A3 を足す訂正をすると、変更の枠は 5 × |{R3,A2}| / |{R3,A2,A3}| = 10/3、合計 25/3 になる。
"""

import datetime
import json
import time
from fractions import Fraction as F

from n1.contracts import Forbidden, IdempotencyConflict, InvalidRequest, RevisionConflict, StateConflict
from n1.core.db import utc_now
from n1.grading import amend, grade, keys, m8, m9

from l5_helpers import stub_machine_inputs
from test_m8_m9 import FAR, M9Base, no_inputs
import test_routes_grading as routes_test

NEW_KEY = {"change_keys": ["R3", "A2", "A3"], "keep_keys": ["A8", "A9"]}
BODY = {"item_id": "M5:C2", "new_acceptance": NEW_KEY, "reason": "A3 の別解を認める（公開契約で期限の計算が変わる）"}


def jst_now() -> str:
    return datetime.datetime.now(m9.JST).isoformat(timespec="milliseconds")


class AmendBase(M9Base):
    def plan(self, body=BODY, actor="p1"):
        return amend.plan(self.conn, "ev1", body, actor_id=actor)

    def approve(self, body=BODY, *, rid="am-1", count=0, plan_sha=None, actor="p1"):
        sha = plan_sha if plan_sha is not None else self.plan(body)["plan_sha"]
        return amend.amend(self.conn, "ev1", {**body, "plan_sha": sha}, actor_id=actor, request_id=rid,
                           expected_count=count)

    def recalc(self, amendment_id, inputs=stub_machine_inputs, actor="p1"):
        return amend.recalc(self.conn, amendment_id, actor_id=actor, machine_inputs=inputs)

    def count(self, table, where="1=1", params=()):
        return self.conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}", params).fetchone()[0]


class PlanTest(AmendBase):
    def test_plan_lists_targets_and_diff_without_writing(self):
        p = self.plan()
        # a1 は予測を出した（ORAL_PENDING）。a2 は FROZEN で予測がないので対象外
        self.assertEqual([t["attempt_id"] for t in p["targets"]], ["a1"])
        t = p["targets"][0]
        self.assertEqual((t["action"], t["m5_old"], t["m5_new"], t["changed"]),
                         (amend.ACTION_LIVE, {"num": 10, "den": 1}, {"num": 25, "den": 3}, True))
        self.assertEqual(p["diff"]["change_keys"], {"added": ["A3"], "removed": []})
        self.assertEqual(p["diff"]["keep_keys"], {"added": [], "removed": []})
        self.assertEqual(p["old_acceptance"], {"change_keys": ["R3", "A2"], "keep_keys": ["A8", "A9"]})
        self.assertEqual(p["parent_key_version"], "K-2026.12.22-1")
        self.assertEqual(p["counts"], {"targets": 1, "changed": 1, "by_action": {"live": 1}})
        self.assertEqual(p["plan_sha"], self.plan()["plan_sha"])
        self.assertEqual(self.count("rubric_amendments"), 0)

    def test_rejects(self):
        cases = {
            "設問が違う": {**BODY, "item_id": "M5:C1"},
            "提示していない ID": {**BODY, "new_acceptance": {"change_keys": ["R3", "X9"], "keep_keys": ["A8"]}},
            "両方の集合": {**BODY, "new_acceptance": {"change_keys": ["R3", "A8"], "keep_keys": ["A8"]}},
            "重複": {**BODY, "new_acceptance": {"change_keys": ["R3", "R3"], "keep_keys": ["A8"]}},
            "今の鍵と同じ": {**BODY, "new_acceptance": {"change_keys": ["A2", "R3"], "keep_keys": ["A9", "A8"]}},
            "理由が空": {**BODY, "reason": "  "},
            "未知の項目": {**BODY, "x": 1},
            "形が違う": {**BODY, "new_acceptance": {"change_keys": ["R3"]}},
        }
        for name, body in cases.items():
            with self.subTest(name=name), self.assertRaises(InvalidRequest):
                self.plan(body)
        with self.assertRaises(Forbidden):
            self.plan(actor="p9")
        with self.assertRaises(Forbidden):
            self.plan(actor="s1")


class ApproveTest(AmendBase):
    def test_append_with_sha_and_audit(self):
        resp, replayed = self.approve()
        self.assertFalse(replayed)
        a = resp["amendment"]
        self.assertEqual((a["item_id"], a["approved_by"], a["parent_key_version"]), ("M5:C2", "p1", "K-2026.12.22-1"))
        self.assertEqual(a["new_acceptance"], NEW_KEY)
        view = amend.get_amendment(self.conn, a["amendment_id"])
        self.assertTrue(view["sha256_ok"])
        self.assertEqual(view["sha256"], a["sha256"])
        self.assertEqual(self.count("audit_events", "action='rubric.amend' AND target=?", (a["amendment_id"],)), 1)
        # 鍵の版は追記の ID に進み、台帳は書き換えない
        self.assertEqual(keys.key_version(self.conn, "ev1"), a["amendment_id"])
        eff = keys.effective_prediction_keys(self.conn, "ev1")
        self.assertEqual((eff["change_keys"], eff["amendment_ids"]), (NEW_KEY["change_keys"], [a["amendment_id"]]))
        # 今の成績は新しい鍵で計算する（まだ READY でない答案）
        state = grade.current_grade(self.conn, "a1", machine_inputs=stub_machine_inputs)
        self.assertEqual(state["grade"]["slots"]["P2-PREDICT"]["value"], F(25, 3))
        self.assertEqual(state["key_amendments"], [a["amendment_id"]])

    def test_replay_and_conflicts(self):
        first, _ = self.approve()
        again, replayed = self.approve(plan_sha=first["plan"]["plan_sha"])
        self.assertTrue(replayed)
        self.assertEqual(again, first)
        self.assertEqual(self.count("rubric_amendments"), 1)
        with self.assertRaises(IdempotencyConflict):
            self.approve({**BODY, "reason": "別の理由"}, plan_sha=first["plan"]["plan_sha"])
        # 追記の数（If-Match）が違う
        body2 = {**BODY, "new_acceptance": {"change_keys": ["R3", "A2"], "keep_keys": ["A8", "A9"]}}
        with self.assertRaises(RevisionConflict):
            self.approve(body2, rid="am-2", count=0)
        # 確かめた計画と違う（古い plan_sha）
        with self.assertRaises(StateConflict):
            self.approve(body2, rid="am-2", count=1, plan_sha=first["plan"]["plan_sha"])
        # 2つ目の追記は前の追記を親にする
        second, _ = self.approve(body2, rid="am-2", count=1)
        self.assertEqual(second["amendment"]["parent_key_version"], first["amendment"]["amendment_id"])
        self.assertEqual(second["amendment"]["old_acceptance"], NEW_KEY)

    def test_only_professor(self):
        sha = self.plan()["plan_sha"]
        with self.assertRaises(Forbidden):
            amend.amend(self.conn, "ev1", {**BODY, "plan_sha": sha}, actor_id="s1", request_id="x", expected_count=0)
        with self.assertRaises(InvalidRequest):
            amend.amend(self.conn, "ev1", dict(BODY), actor_id="p1", request_id="x", expected_count=0)


class RecalcReadyTest(AmendBase):
    """READY の答案：成績と M8 を同じ取引で追記し（P3-4）、M9 は引き直さない。"""

    def setUp(self):
        super().setUp()
        self.fill("a1")
        self.first, _ = self.ready_of("a1")
        self.batch_view, _ = self.batch(jst_now(), now=FAR)
        self.assertEqual(self.category(self.batch_view, "a1"), "sample_pool")

    def test_regrade_syncs_m8_and_keeps_m9(self):
        before = {t: self.count(t) for t in ("m9_batches", "m9_classifications", "m9_seeds")}
        resp, _ = self.approve()
        aid = resp["amendment"]["amendment_id"]
        out = self.recalc(aid)
        self.assertTrue(out["complete"])
        self.assertEqual(out["failed"], [])
        r = out["results"][0]
        self.assertEqual((r["attempt_id"], r["action"], r["supersedes_grade_id"]),
                         ("a1", amend.ACTION_READY, self.first["grade_id"]))
        self.assertTrue(r["changed"])
        self.assertEqual(F(r["total_old"]["num"], r["total_old"]["den"]) - F(r["total_new"]["num"], r["total_new"]["den"]),
                         F(5, 3))
        # 新しい成績の行：state='ready'、amendment_id、前版の参照。旧い行は残る
        row = self.conn.execute("SELECT * FROM grades WHERE grade_id=?", (r["grade_id"],)).fetchone()
        self.assertEqual((row["state"], row["amendment_id"]), ("ready", aid))
        comp = json.loads(row["components_json"])
        self.assertEqual(comp["amendment"], {"amendment_id": aid, "supersedes_grade_id": self.first["grade_id"]})
        self.assertEqual(comp["key_amendments"], [aid])
        self.assertEqual(self.count("grades", "grade_id=?", (self.first["grade_id"],)), 1)
        # M8 は新しい成績に対して書き直す（P3-4）
        new_m8 = m8.m8_result(self.conn, "a1")
        self.assertEqual(new_m8["grade_id"], r["grade_id"])
        self.assertNotEqual(new_m8["delta"], self.first["m8"]["delta"])
        self.assertEqual(r["m8"]["delta"], new_m8["delta"])
        # M9 は引き直さない：バッチ・分類・seed の行は増えず、抽選の再生も一致する
        self.assertEqual({t: self.count(t) for t in before}, before)
        self.assertTrue(m9.m9_draw(self.conn, self.batch_view["batch_id"])["reproduced"])
        self.assertEqual(r["m9"]["stored"], "sample_pool")
        self.assertEqual(r["m9"]["batch_id"], self.batch_view["batch_id"])
        # 再計算のあとは FINAL にできる（最新の READY の行と今の成績が同じ）
        final, _ = self.final_of("a1")
        self.assertEqual(final["grade"]["total"], r["total_new"])

    def test_idempotent_per_attempt_and_amendment(self):
        resp, _ = self.approve()
        aid = resp["amendment"]["amendment_id"]
        first = self.recalc(aid)
        n_grades, n_m8 = self.count("grades"), self.count("m8_results")
        again = self.recalc(aid)
        self.assertEqual((self.count("grades"), self.count("m8_results")), (n_grades, n_m8))
        self.assertTrue(again["results"][0]["replayed"])
        self.assertEqual(again["results"][0]["grade_id"], first["results"][0]["grade_id"])
        self.assertEqual(self.count("audit_events", "action=? AND target='a1'", (amend.NOTICE_ACTION,)), 1)
        self.assertEqual(self.count("audit_events", "action=?", (amend.RECALC_OPERATION,)), 2)

    def test_m9_category_change_goes_to_review(self):
        # 変更キーと維持キーを入れ替える訂正で M5 を 0 にし、②の差を「要確認」に落とす
        body = {**BODY, "new_acceptance": {"change_keys": ["A8", "A9"], "keep_keys": ["R3", "A2"]}}
        resp, _ = self.approve(body)
        out = self.recalc(resp["amendment"]["amendment_id"])
        r = out["results"][0]
        self.assertEqual(F(r["m5_new"]["num"], r["m5_new"]["den"]), 0)
        self.assertEqual(r["m9"]["would_be"], m9.category_for(m8.m8_result(self.conn, "a1")))
        moved = r["m9"]["would_be"] != "sample_pool"
        self.assertEqual(r["m9"]["needs_review"], moved)
        self.assertEqual(out["m9_review"], ["a1"] if moved else [])
        # どちらでも分類は書き換えない
        self.assertEqual(m9.classification(self.conn, "a1")["category"], "sample_pool")

    def test_only_professor(self):
        resp, _ = self.approve()
        with self.assertRaises(Forbidden):
            self.recalc(resp["amendment"]["amendment_id"], actor="p9")


class RecalcFinalTest(AmendBase):
    """FINAL の答案：旧確定点を残し、前版参照付きの新しい確定点を追記して現行ポインタを進める。"""

    def setUp(self):
        super().setUp()
        self.fill("a1")
        self.ready_of("a1")
        self.batch(jst_now(), now=FAR)
        self.old_final, _ = self.final_of("a1")

    def test_final_pointer_moves_and_old_row_stays(self):
        resp, _ = self.approve()
        aid = resp["amendment"]["amendment_id"]
        out = self.recalc(aid)
        r = out["results"][0]
        self.assertEqual((r["action"], r["supersedes_grade_id"]), (amend.ACTION_FINAL, self.old_final["grade_id"]))
        cur = grade.final_grade(self.conn, "a1")
        self.assertEqual(cur["grade_id"], r["grade_id"])
        self.assertEqual(cur["components"]["amendment"]["supersedes_grade_id"], self.old_final["grade_id"])
        self.assertEqual(cur["finalized_by"], "p1")
        self.assertEqual(self.count("grades", "grade_id=? AND state='final'", (self.old_final["grade_id"],)), 1)
        self.assertEqual(m8.m8_result(self.conn, "a1", r["grade_id"])["grade_id"], r["grade_id"])
        # 本人への通知：FINAL の後は新旧の点と鍵、異議の窓口
        n = amend.notices(self.conn, "a1", for_student=True)
        self.assertEqual(len(n), 1)
        self.assertEqual((n[0]["total_old"], n[0]["total_new"], n[0]["changed"]),
                         (self.old_final["grade"]["total"], r["total_new"], True))
        self.assertEqual(n[0]["appeal"], amend.APPEAL)
        self.assertEqual(n[0]["reason"], BODY["reason"])

    def test_second_amendment_chains_and_notifies(self):
        # 変更キーへ A3 を足し、次の追記で戻す。2つ目は1つ目を親にし、点は元の確定点に戻る
        first, _ = self.approve()
        self.recalc(first["amendment"]["amendment_id"])
        back = {**BODY, "new_acceptance": {"change_keys": ["R3", "A2"], "keep_keys": ["A8", "A9"]},
                "reason": "A3 の別解は誤りだった"}
        second, _ = self.approve(back, rid="am-2", count=1)
        out = self.recalc(second["amendment"]["amendment_id"])
        r = out["results"][0]
        self.assertEqual(r["total_new"], self.old_final["grade"]["total"])
        n = amend.notices(self.conn, "a1", for_student=True)
        self.assertEqual(len(n), 2)
        self.assertTrue(n[1]["changed"])          # 1つ目の訂正後の点から見ると変わった
        self.assertEqual(n[1]["total_new"], self.old_final["grade"]["total"])

    def test_failure_is_left_pending_and_retried(self):
        resp, _ = self.approve()
        aid = resp["amendment"]["amendment_id"]
        n_before = self.count("grades", "state='final'")
        out = self.recalc(aid, inputs=no_inputs)          # 機械の枠が未判定 → 確定点を書き換えない
        self.assertFalse(out["complete"])
        self.assertEqual([f["attempt_id"] for f in out["failed"]], ["a1"])
        self.assertEqual(self.count("grades", "state='final'"), n_before)
        self.assertEqual(grade.final_grade(self.conn, "a1")["grade_id"], self.old_final["grade_id"])
        self.assertEqual(amend.recalc_status(self.conn, aid)["pending"], ["a1"])
        out = self.recalc(aid)                             # 再試行で続きから
        self.assertTrue(out["complete"])
        self.assertEqual(amend.recalc_status(self.conn, aid), {"done": ["a1"], "pending": [], "complete": True,
                                                               "m9_review": out["m9_review"]})


class RecalcOrderTest(AmendBase):
    """§9.14：追記は承認の時点で適用する鍵と対象を固定する。前の追記が終わるまで次は再計算できない。"""

    REVERT = {**BODY, "new_acceptance": {"change_keys": ["R3", "A2"], "keep_keys": ["A8", "A9"]},
              "reason": "A3 の別解は誤りだった"}

    def setUp(self):
        super().setUp()
        self.fill("a1")
        self.ready_of("a1")
        self.batch(jst_now(), now=FAR)
        self.final_of("a1")
        self.a, _ = self.approve()
        self.b, _ = self.approve(self.REVERT, rid="am-2", count=1)
        self.aid, self.bid = self.a["amendment"]["amendment_id"], self.b["amendment"]["amendment_id"]

    def test_targets_fixed_at_approval(self):
        rows = self.conn.execute("SELECT amendment_id, attempt_id FROM rubric_amendment_targets "
                                 "ORDER BY amendment_id").fetchall()
        self.assertEqual({(r["amendment_id"], r["attempt_id"]) for r in rows},
                         {(self.aid, "a1"), (self.bid, "a1")})

    def test_later_amendment_waits_for_earlier(self):
        with self.assertRaises(StateConflict):
            self.recalc(self.bid)
        self.assertEqual(self.count("grades", "amendment_id IS NOT NULL"), 0)

    def test_earlier_amendment_uses_its_own_key_even_after_revert(self):
        out = self.recalc(self.aid)
        r = out["results"][0]
        self.assertEqual(F(r["m5_new"]["num"], r["m5_new"]["den"]), F(25, 3))
        out = self.recalc(self.bid)
        self.assertTrue(out["complete"])
        self.assertEqual(F(out["results"][0]["m5_new"]["num"], out["results"][0]["m5_new"]["den"]), 10)


class LiveNoticeTest(AmendBase):
    def test_before_final_student_sees_reason_only(self):
        resp, _ = self.approve()
        out = self.recalc(resp["amendment"]["amendment_id"])
        self.assertEqual(out["results"][0]["action"], amend.ACTION_LIVE)
        self.assertEqual(self.count("grades", "amendment_id IS NOT NULL"), 0)
        n = amend.notices(self.conn, "a1", for_student=True)[0]
        self.assertEqual(n["reason"], BODY["reason"])
        for k in ("total_old", "total_new", "changed", "old_acceptance", "new_acceptance"):
            self.assertIsNone(n[k], k)
        prof = amend.notices(self.conn, "a1", for_student=False)[0]
        self.assertEqual(prof["new_acceptance"], NEW_KEY)


class ReadyTimeTest(AmendBase):
    """P3-7：READY の時刻はサーバー時刻だけで記録し、監査に残す。取り直し・再計算で後ろへずれない。"""

    def test_ready_time_is_server_time_in_audit(self):
        self.fill("a1")
        lo = utc_now()
        self.ready_of("a1")
        hi = utc_now()
        rows = self.conn.execute("SELECT * FROM audit_events WHERE target='a1' AND action=?", (m9.READY_ACTION,)).fetchall()
        self.assertEqual(len(rows), 1)
        at = m9.ready_at_utc(self.conn, "a1")
        self.assertEqual(at, rows[0]["server_time_utc"])
        self.assertTrue(lo <= at <= hi, (lo, at, hi))
        self.batch(jst_now(), now=FAR)
        cls = m9.classification(self.conn, "a1")
        self.assertEqual(cls["ready_at_utc"], at)
        self.assertIsNotNone(cls["eligible_at_utc"])

    def test_eligible_time_does_not_move_after_recalc(self):
        self.fill("a1")
        self.ready_of("a1")
        time.sleep(0.02)
        cutoff = jst_now()                      # READY の後、再計算の前
        time.sleep(0.02)
        resp, _ = self.approve()
        self.recalc(resp["amendment"]["amendment_id"])
        self.assertGreater(self.count("m8_results", "attempt_id='a1'"), 1)
        view, _ = self.batch(cutoff, now=FAR)
        # 再計算で M8 の行は締切より後に増えたが、適格になった時刻は READY のときのまま → 締切のバッチに入る
        self.assertIn(self.category(view, "a1"), ("flag", "sample_pool"))

    def test_same_inputs_same_winners_and_no_duplicates(self):
        self.fill("a1")
        self.ready_of("a1")
        cutoff = jst_now()
        view, _ = m9.run_batch(self.conn, "ev1", cutoff, actor_id="p1", now_utc=FAR, request_id="b-1", expected_count=0)
        again, existed = m9.run_batch(self.conn, "ev1", cutoff, actor_id="p1", now_utc=FAR, request_id="b-1",
                                      expected_count=0)
        self.assertTrue(existed)
        self.assertEqual(again, view)
        self.assertEqual((self.count("m9_batches"), self.count("m9_classifications")), (1, 2))
        seed = self.conn.execute("SELECT seed FROM m9_seeds WHERE exam_version_id='ev1'").fetchone()["seed"]
        pop = view["population"]
        self.assertEqual(m9.draw_initial(seed, cutoff, pop["pool"], pop["k"]), view["selected"])
        self.assertEqual(m9.m9_draw(self.conn, view["batch_id"])["selected"], view["selected"])


class RoutesAmendTest(routes_test.RoutesM9Test):
    """鍵の追記の HTTP：計画 → 承認 → 再計算 → 通知。READY → バッチ → 再計算 → FINAL を画面と同じ経路で通す。"""

    # 親の M9 のテストをここで二重に走らせない
    test_refresh_ready_route = None
    test_batch_routes_and_finalize = None

    def test_amendment_routes(self):
        self.to_ready()
        cutoff = routes_test.past_cutoff()
        self.assertEqual(self.post("p1", "/exam_versions/ev1/m9/batches", {"cutoff_jst": cutoff}, req="b1", rev=0).status, 201)
        plan_path, path = "/exam_versions/ev1/amendments/plan", "/exam_versions/ev1/amendments"
        for user in ("s1", "p9"):
            with self.subTest(user=user):
                self.assertEqual(self.client(user).post(plan_path, json_body=BODY).status, 403)
                self.assertEqual(self.client(user).get(path).status, 403)
        self.assertEqual(self.client("p1").post(plan_path, json_body={**BODY, "item_id": "M5:C1"}).status, 422)
        r = self.client("p1").post(plan_path, json_body=BODY)
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual(r.header("ETag"), '"0"')
        plan = r.json()
        self.assertEqual(plan["counts"], {"targets": 1, "changed": 1, "by_action": {"regrade_ready": 1}})
        body = {**BODY, "plan_sha": plan["plan_sha"]}
        # ヘッダ欠落 422、数が違えば 409、計画が違えば 409
        self.assertEqual(self.client("p1").post(path, json_body=body).status, 422)
        self.assertEqual(self.post("p1", path, body, req="am0", rev=1).status, 409)
        self.assertEqual(self.post("p1", path, {**body, "plan_sha": "0" * 64}, req="am0", rev=0).status, 409)
        r = self.post("p1", path, body, req="am1", rev=0)
        self.assertEqual(r.status, 201, r.text)
        self.assertEqual(r.header("ETag"), '"1"')
        aid = r.json()["amendment"]["amendment_id"]
        again = self.post("p1", path, body, req="am1", rev=0)
        self.assertEqual((again.status, again.header("Idempotent-Replay")), (200, "true"))
        self.assertEqual(again.json(), r.json())
        listing = self.client("p1").get(path)
        self.assertEqual([a["amendment_id"] for a in listing.json()["amendments"]], [aid])

        recalc = f"/amendments/{aid}/recalc"
        self.assertEqual(self.client("p1").post(recalc, json_body={}).status, 422)
        self.assertEqual(self.client("p1").post(recalc, json_body={}, headers={"X-Request-Id": "rc0"}).status, 422)
        self.assertEqual(self.post("p9", recalc, {}, req="rc0", rev=0).status, 403)
        # If-Match の版は GET /amendments/{id} の ETag と recalc_requests で取れる
        got = self.client("p1").get(f"/amendments/{aid}")
        self.assertEqual((got.header("ETag"), got.json()["recalc_requests"]), ('"0"', 0))
        version = got.json()["recalc_requests"]
        r = self.post("p1", recalc, {}, req="rc1", rev=version)
        self.assertEqual(r.status, 200, r.text)
        self.assertTrue(r.json()["complete"])
        self.assertEqual(r.header("ETag"), '"1"')
        again = self.post("p1", recalc, {}, req="rc1", rev=0)
        self.assertEqual((again.status, again.header("Idempotent-Replay")), (200, "true"))
        self.assertEqual(again.json(), r.json())
        self.assertEqual(self.post("p1", recalc, {}, req="rc2", rev=0).status, 409)      # 古い版
        got = self.client("p1").get(f"/amendments/{aid}")
        self.assertEqual((got.header("ETag"), got.json()["recalc_requests"]), ('"1"', 1))
        self.assertEqual(self.post("p1", recalc, {}, req="rc3", rev=1).status, 200)      # GET で取った版
        view = self.client("p1").get(f"/amendments/{aid}").json()
        self.assertTrue(view["sha256_ok"])
        self.assertEqual(view["recalc"]["done"], ["a1"])
        self.assertEqual(self.client("s1").get(f"/amendments/{aid}").status, 403)

        # 本人は FINAL の前は理由だけ、他人は 403
        n = self.client("s1").get("/attempts/a1/amendments").json()["notices"]
        self.assertEqual((len(n), n[0]["reason"], n[0]["new_acceptance"], n[0]["total_new"]),
                         (1, BODY["reason"], None, None))
        self.assertEqual(self.client("s2").get("/attempts/a1/amendments").status, 403)
        # 再計算した READY の成績で確定できる（M9 は引き直していない）
        r = self.post("p1", "/attempts/a1/finalize", {}, req="f1", rev=7)
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual(len(self.client("p1").get("/exam_versions/ev1/m9/batches").json()["batches"]), 1)
        n = self.client("s1").get("/attempts/a1/amendments").json()["notices"]
        self.assertEqual(n[0]["new_acceptance"], NEW_KEY)
        final = self.client("s1").get("/attempts/a1/grade").json()["final"]
        predict = {s["slot_id"]: s["value"] for s in final["slots"]}["P2-PREDICT"]
        self.assertEqual((predict["num"], predict["den"]), (25, 3))
