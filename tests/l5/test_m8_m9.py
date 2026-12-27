"""M8 の2指標と M9 の分類・バッチ・抽選（設計 §6.2、P2-7・P3-2・P3-4・P3-7）。"""

import datetime
from fractions import Fraction as F
from unittest import mock

from n1.contracts import Forbidden, IdempotencyConflict, InvalidRequest, RevisionConflict, StateConflict
from n1.grading import grade, m8, m9, oral, quiz
from n1.grading.score import Pending

from l5_helpers import RULES, oral_body, setup_oral_pending, stub_machine_inputs, stub_machine_scorer
from test_grading_flow import PROF_INPUTS, FlowBase

FAR = "2099-01-01T00:00:00Z"


def jst(dt: datetime.datetime) -> str:
    return dt.astimezone(m9.JST).isoformat()


def now_jst() -> datetime.datetime:
    return datetime.datetime.now(m9.JST).replace(microsecond=0) + datetime.timedelta(seconds=1)


def next_midnight(dt: datetime.datetime, days: int = 1) -> datetime.datetime:
    local = dt.astimezone(m9.JST)
    return datetime.datetime(local.year, local.month, local.day, tzinfo=m9.JST) + datetime.timedelta(days=days)


def no_inputs(conn, attempt_id):
    return {}


class MetricsTest(FlowBase):
    def calc(self, **kw):
        base = {"format_rate": None, "mutation": F(5), "p1": F(40), "p2": F(48), "rules": RULES}
        base.update(kw)
        return m8.metrics(**base)

    def test_format_gap_threshold(self):
        at = self.calc(format_rate=F(4, 5), mutation=F(5))["format_gap"]      # 100×(0.8−0.5)=30
        self.assertEqual((at["value"]["num"], at["status"]), (30, m8.OK))
        over = self.calc(format_rate=F(4, 5), mutation=F(49, 10))["format_gap"]  # 31
        self.assertEqual(over["status"], m8.FLAG)
        self.assertEqual(over["mutation_rate"], {"num": 49, "den": 100})

    def test_delta_thresholds(self):
        self.assertEqual(self.calc(p1=F(40), p2=F(42))["delta"]["status"], m8.FLAG)            # −30 ちょうど
        self.assertEqual(self.calc(p1=F(40), p2=F(421, 10))["delta"]["status"], m8.OK)         # −29.83
        self.assertEqual(self.calc(p1=F(20), p2=F(42))["delta"]["status"], m8.GROWTH)          # +20 ちょうど
        self.assertEqual(self.calc(p1=F(20), p2=F(419, 10))["delta"]["status"], m8.OK)

    def test_growth_is_not_a_flag(self):
        r = self.calc(p1=F(20), p2=F(60))
        self.assertEqual(r["delta"]["status"], m8.GROWTH)
        self.assertFalse(m8.needs_review(r))

    def test_na_only_for_missing_evidence(self):
        r = self.calc(format_rate=None)
        self.assertIn("na", r["format_gap"])
        self.assertTrue(m8.delta_available(r))   # ①が N/A でも②は出す
        r = self.calc(format_rate=F(1), mutation=Pending("Q4 未採点"))
        self.assertIn("Q4 未採点", r["format_gap"]["na"])
        r = self.calc(p2=Pending("F2P の Run がない"))
        self.assertIn("F2P の Run がない", r["delta"]["na"])
        self.assertFalse(m8.delta_available(r))

    def test_rule_as_fraction(self):
        rules = {**RULES, "m8_threshold_points": {"num": 59, "den": 2}}   # 29.5
        self.assertEqual(self.calc(format_rate=F(4, 5), mutation=F(5), rules=rules)["format_gap"]["status"], m8.FLAG)
        with self.assertRaises(ValueError):
            self.calc(rules={**RULES, "delta_flag_low": True})


class DrawTest(FlowBase):
    def test_initial_k(self):
        self.assertEqual(m9.initial_k(10, 100, min_k=2, rate=F(1, 20)), 5)
        self.assertEqual(m9.initial_k(10, 30, min_k=2, rate=F(1, 20)), 2)    # ceil(1.5)=2
        self.assertEqual(m9.initial_k(10, 10, min_k=2, rate=F(1, 20)), 2)    # 下限
        self.assertEqual(m9.initial_k(1, 10, min_k=2, rate=F(1, 20)), 1)     # 母集団で頭打ち
        self.assertEqual(m9.initial_k(10, 41, min_k=2, rate=F(1, 20)), 3)    # ceil(2.05)=3

    def test_initial_draw_is_reproducible_and_order_free(self):
        pool = [f"a{i:03d}" for i in range(30)]
        one = m9.draw_initial("s", "2026-12-25T18:00:00+09:00", pool, 4)
        self.assertEqual(one, m9.draw_initial("s", "2026-12-25T18:00:00+09:00", list(reversed(pool)), 4))
        self.assertEqual(len(set(one)), 4)
        self.assertNotEqual(one, m9.draw_initial("t", "2026-12-25T18:00:00+09:00", pool, 4))

    def test_later_draw_uses_initial_rate_without_floor(self):
        pool = [f"a{i:04d}" for i in range(4000)]
        got = m9.draw_later("s", "2026-12-26T00:00:00+09:00", pool, F(1, 4))
        self.assertTrue(900 < len(got) < 1100, len(got))        # 期待値 1000
        self.assertEqual(got, m9.draw_later("s", "2026-12-26T00:00:00+09:00", pool, F(1, 4)))
        # 各答案の当選は他の答案に依らない（母集団を減らしても残りの当否は同じ）
        half = m9.draw_later("s", "2026-12-26T00:00:00+09:00", pool[:2000], F(1, 4))
        self.assertEqual(half, [a for a in got if a < "a2000"])
        # 下限 min_k は後続に効かない：当選率 0 なら誰も選ばれない
        self.assertEqual(m9.draw_later("s", "2026-12-26T00:00:00+09:00", pool[:3], F(0)), [])

    def test_cutoff_must_be_jst(self):
        with self.assertRaises(InvalidRequest):
            m9.parse_cutoff("2026-12-25T09:00:00Z")
        with self.assertRaises(InvalidRequest):
            m9.parse_cutoff("2026-12-25T09:00:00")


class M9Base(FlowBase):
    def fill(self, aid, q4=((1, {"num": 1, "den": 2}), (0, {"num": 1, "den": 2}))):
        for q in ("q1", "q2"):
            oral.record_oral(self.conn, aid, oral_body(aid, q), examiner_id="p1", request_id=self.rid(), expected_revision=6)
        for slot, (a, b) in zip((1, 2), q4):
            quiz.record_q4(self.conn, f"quiz-{aid}-{slot}", {"q4_a": a, "q4_b": b}, scored_by="p1",
                           request_id=self.rid(), expected_revision=6, machine_scorer=stub_machine_scorer)
        grade.record_professor_inputs(self.conn, aid, PROF_INPUTS, actor_id="p1", request_id=self.rid(), expected_revision=6)

    def ready_of(self, aid, inputs=stub_machine_inputs):
        return grade.mark_ready(self.conn, aid, actor_id="p1", request_id=self.rid(), expected_revision=6, machine_inputs=inputs)

    def final_of(self, aid, inputs=stub_machine_inputs):
        return grade.finalize(self.conn, aid, actor_id="p1", request_id=self.rid(), expected_revision=7, machine_inputs=inputs)

    def batch(self, cutoff, *, actor="p1", now=FAR):
        return m9.run_batch(self.conn, "ev1", cutoff if isinstance(cutoff, str) else jst(cutoff), actor_id=actor, now_utc=now)

    def category(self, view, aid):
        return {c["attempt_id"]: c["category"] for c in view["classifications"]}.get(aid)


class M8AtReadyTest(M9Base):
    def test_ready_writes_m8_for_the_same_grade(self):
        self.fill("a1")
        resp, _ = self.ready_of("a1")
        self.assertIn("m8", resp)
        stored = m8.m8_result(self.conn, "a1")
        self.assertEqual(stored["grade_id"], resp["grade_id"])
        self.assertEqual(stored["delta"], resp["m8"]["delta"])
        self.assertTrue(m8.delta_available(stored))
        self.assertIn("na", stored["format_gap"])     # fixture の gate_run に形式率がない
        self.assertEqual(stored["source"], "student_revision")
        self.assertIsNone(stored["fallback_reason"])

    def test_format_rate_from_p1_gate_run(self):
        self.conn.execute(
            "INSERT INTO gate_runs(gate_run_id, attempt_id, snapshot_id, ruleset_version, dictionary_version, result_json,"
            " format_rate_num, format_rate_den) VALUES ('g-fr','a1','snap-a1-p1',?,?,'{}',9,10)",
            (RULES["ruleset_version"], RULES["dictionary_version"]),
        )
        self.fill("a1")
        self.ready_of("a1")
        gap = m8.m8_result(self.conn, "a1")["format_gap"]
        self.assertEqual(gap["format_rate"], {"num": 9, "den": 10})
        self.assertIn(gap["status"], (m8.FLAG, m8.OK))

    def test_refresh_after_machine_slots_arrive(self):
        self.fill("a1")
        first, _ = self.ready_of("a1", inputs=no_inputs)
        self.assertIn("na", first["m8"]["delta"])     # 機械の枠が未判定なら②は N/A
        # ②が N/A のうちは確定できない（成績の未判定）
        with self.assertRaises(StateConflict):
            self.final_of("a1", inputs=no_inputs)
        resp, unchanged = grade.refresh_ready(self.conn, "a1", actor_id="p1", machine_inputs=stub_machine_inputs)
        self.assertFalse(unchanged)
        self.assertNotEqual(resp["grade_id"], first["grade_id"])
        self.assertTrue(m8.delta_available(resp["m8"]))
        self.assertEqual(m8.m8_result(self.conn, "a1")["grade_id"], resp["grade_id"])
        again, unchanged = grade.refresh_ready(self.conn, "a1", actor_id="p1", machine_inputs=stub_machine_inputs)
        self.assertTrue(unchanged)
        self.assertEqual(again["grade_id"], resp["grade_id"])
        n = self.conn.execute("SELECT COUNT(*) FROM audit_events WHERE action='grade.refresh_ready'").fetchone()[0]
        self.assertEqual(n, 1)

    def test_refresh_rejects(self):
        with self.assertRaises(StateConflict):
            grade.refresh_ready(self.conn, "a1", actor_id="p1", machine_inputs=stub_machine_inputs)   # まだ ORAL_PENDING
        self.fill("a1")
        self.ready_of("a1")
        with self.assertRaises(Forbidden):
            grade.refresh_ready(self.conn, "a1", actor_id="p9", machine_inputs=stub_machine_inputs)


class BatchTest(M9Base):
    def setUp(self):
        super().setUp()
        self.fill("a1")
        self.ready_of("a1")
        self.cut = now_jst()

    def test_first_batch_classifies_and_draws(self):
        view, existed = self.batch(self.cut)
        self.assertFalse(existed)
        pop = view["population"]
        self.assertEqual(self.category(view, "a2"), "excluded")
        # fixture の成績は②が「要確認」でない → ②抽選の母集団
        self.assertFalse(m8.needs_review(m8.m8_result(self.conn, "a1")))
        a1 = self.category(view, "a1")
        self.assertEqual(a1, "sample_pool")
        # クラス 2 人、rate 1/20、min_k 2 → min(1, max(2, 1)) = 1
        self.assertEqual((pop["rule"], pop["k"], pop["pool"]), (m9.RULE_INITIAL, 1, ["a1"]))
        self.assertEqual(view["selected"], ["a1"])
        self.assertEqual((pop["class_size"], pop["min_k"], pop["python"]), (2, 2, "3.12"))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM m9_seeds").fetchone()[0], 1)
        self.assertEqual(m9.m9_draw(self.conn, view["batch_id"])["reproduced"], True)
        self.assertEqual(m9.classification(self.conn, "a1")["category"], a1)
        audit = self.conn.execute("SELECT * FROM audit_events WHERE action='m9.batch'").fetchall()
        self.assertEqual([r["target"] for r in audit], [view["batch_id"]])

    def test_same_cutoff_returns_stored_batch(self):
        view, _ = self.batch(self.cut)
        again, existed = self.batch(self.cut.isoformat(timespec="milliseconds"))   # 同じ時刻の別表記
        self.assertTrue(existed)
        self.assertEqual(again, view)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM m9_batches").fetchone()[0], 1)

    def test_ready_after_cutoff_waits_for_next_batch(self):
        early = self.cut - datetime.timedelta(days=2)
        view, _ = self.batch(early)
        self.assertEqual(self.category(view, "a1"), "excluded")
        self.assertIn("次のバッチ", {c["attempt_id"]: c["reason"] for c in view["classifications"]}["a1"])
        later, _ = self.batch(next_midnight(self.cut))
        self.assertIn(self.category(later, "a1"), ("flag", "sample_pool"))

    def test_cutoff_rules(self):
        with self.assertRaises(StateConflict):
            self.batch(self.cut, now=jst(self.cut - datetime.timedelta(seconds=5)))   # 締切がまだ来ていない
        with self.assertRaises(Forbidden):
            self.batch(self.cut, actor="p9")
        self.batch(self.cut)
        with self.assertRaises(InvalidRequest):
            self.batch(next_midnight(self.cut) + datetime.timedelta(hours=1))   # 後続は 00:00 JST
        with self.assertRaises(StateConflict):
            self.batch(self.cut - datetime.timedelta(days=1))                    # 前のバッチより前

    def test_later_batch_uses_initial_rate(self):
        first, _ = self.batch(self.cut)
        self.assertEqual(self.category(first, "a1"), "sample_pool")
        setup_oral_pending(self.conn, "a2", "s2", do_release=False)
        self.fill("a2")
        self.ready_of("a2")
        later, _ = self.batch(next_midnight(datetime.datetime.now(m9.JST)))
        self.assertIsNone(self.category(later, "a1"))     # 一度入った答案は後のバッチに入らない
        self.assertEqual(self.category(later, "a2"), "sample_pool")
        pop = later["population"]
        self.assertEqual(pop["rule"], m9.RULE_LATER)
        self.assertEqual(pop["initial_rate"], {"num": 1, "den": 1})     # 初回は 1/1
        self.assertEqual((later["selected"], pop["k"]), (["a2"], 1))
        self.assertEqual(m9.m9_draw(self.conn, later["batch_id"])["reproduced"], True)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM m9_seeds").fetchone()[0], 1)

    def test_manifest_m9_must_match(self):
        with self.assertRaises(StateConflict):
            m9.m9_config({"m9": {"algorithm": m9.ALGORITHM, "order": m9.ORDER, "python_version": "3.11",
                                 "min_k": 2, "rate": {"num": 1, "den": 20}}})
        with self.assertRaises(StateConflict):
            m9.m9_config({"m9": {"algorithm": "other", "order": m9.ORDER}})


class FlagTest(M9Base):
    def test_format_gap_goes_to_flag_not_pool(self):
        # P1 の形式率 1、Q4 を 0 点にして変異の率を下げる → ①の差が閾値 30 を超える（30 ちょうどは該当なし）
        self.conn.execute(
            "INSERT INTO gate_runs(gate_run_id, attempt_id, snapshot_id, ruleset_version, dictionary_version, result_json,"
            " format_rate_num, format_rate_den) VALUES ('g-fr','a1','snap-a1-p1',?,?,'{}',1,1)",
            (RULES["ruleset_version"], RULES["dictionary_version"]),
        )
        self.fill("a1", q4=((0, 0), (0, 0)))
        resp, _ = self.ready_of("a1")
        gap = resp["m8"]["format_gap"]
        self.assertEqual(gap["status"], m8.FLAG, gap)
        self.assertNotEqual(resp["m8"]["delta"]["status"], m8.FLAG)
        view, _ = self.batch(now_jst())
        self.assertEqual(self.category(view, "a1"), "flag")
        self.assertEqual({c["attempt_id"]: c["reason"] for c in view["classifications"]}["a1"], "M8 ① が要確認")
        self.assertEqual((view["population"]["rule"], view["selected"]), (m9.RULE_NONE, []))
        cls = m9.classification(self.conn, "a1")
        self.assertEqual((cls["category"], cls["selected"]), ("flag", False))


class FinalizeGateTest(M9Base):
    def setUp(self):
        super().setUp()
        self.fill("a1")
        self.ready_of("a1")

    def test_review_view_exposes_finalize_blockers(self):
        # §9.14：確定できるかは1つの関数で決め、review_view に can_finalize と finalize_blockers を必ず出す
        from n1.grading import review
        v = review.review_view(self.conn, "a1", machine_inputs=stub_machine_inputs)
        self.assertEqual((v["can_finalize"], v["finalize_blockers"]), (False, ["m9_unclassified"]))
        self.assertEqual(grade.finalize_blockers(self.conn, "a1", grade.current_grade(
            self.conn, "a1", machine_inputs=stub_machine_inputs)), ["m9_unclassified"])
        self.batch(now_jst())
        v = review.review_view(self.conn, "a1", machine_inputs=stub_machine_inputs)
        self.assertEqual((v["can_finalize"], v["finalize_blockers"]), (True, []))

    def test_needs_m9_classification(self):
        with self.assertRaises(StateConflict) as cm:
            self.final_of("a1")
        self.assertIn("M9", str(cm.exception))
        self.batch(now_jst())
        resp, _ = self.final_of("a1")
        self.assertEqual(resp["attempt"]["state"], "FINAL")

    def test_excluded_only_is_not_enough(self):
        self.batch(now_jst() - datetime.timedelta(days=2))     # READY より前の締切 → ③
        with self.assertRaises(StateConflict):
            self.final_of("a1")

    def test_grade_changed_after_ready(self):
        self.batch(now_jst())
        changed = dict(stub_machine_inputs(self.conn, "a1"), f2p={"passed": 0, "denominator": 3})
        with self.assertRaises(StateConflict) as cm:
            self.final_of("a1", inputs=lambda c, a: changed)
        self.assertIn("refresh_ready", str(cm.exception))
        grade.refresh_ready(self.conn, "a1", actor_id="p1", machine_inputs=lambda c, a: changed)
        resp, _ = self.final_of("a1", inputs=lambda c, a: changed)
        self.assertEqual(resp["attempt"]["state"], "FINAL")
        # 確定した成績と同じ成績に対する M8 がある（P3-4）
        latest_ready = self.conn.execute(
            "SELECT grade_id FROM grades WHERE attempt_id='a1' AND state='ready' ORDER BY rowid DESC LIMIT 1"
        ).fetchone()[0]
        self.assertEqual(m8.m8_result(self.conn, "a1")["grade_id"], latest_ready)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM m8_results WHERE attempt_id='a1'").fetchone()[0], 2)


class RefreshRequestTest(M9Base):
    """HTTP 向けの refresh_ready_request（X-Request-Id で冪等、If-Match の revision を照合）。"""

    def setUp(self):
        super().setUp()
        self.fill("a1")
        self.first, _ = self.ready_of("a1", inputs=no_inputs)

    def refresh(self, *, rid="rf-1", actor="p1", rev=7):
        return grade.refresh_ready_request(self.conn, "a1", actor_id=actor, request_id=rid, expected_revision=rev,
                                           machine_inputs=stub_machine_inputs)

    def test_refresh_and_replay(self):
        resp, replayed = self.refresh()
        self.assertFalse(replayed)
        self.assertFalse(resp["unchanged"])
        self.assertEqual(resp["attempt_id"], "a1")
        self.assertNotEqual(resp["grade_id"], self.first["grade_id"])
        self.assertTrue(m8.delta_available(resp["m8"]))
        again, replayed = self.refresh()
        self.assertTrue(replayed)
        self.assertEqual(again, resp)
        # 取り直しは Attempt の版を進めない
        rev = self.conn.execute("SELECT revision FROM attempts WHERE attempt_id='a1'").fetchone()[0]
        self.assertEqual(rev, 7)

    def test_unchanged_is_recorded_for_replay(self):
        self.refresh(rid="rf-1")
        resp, replayed = self.refresh(rid="rf-2")
        self.assertFalse(replayed)
        self.assertTrue(resp["unchanged"])
        n = self.conn.execute("SELECT COUNT(*) FROM audit_events WHERE action='grade.refresh_ready'").fetchone()[0]
        self.assertEqual(n, 1)
        self.assertEqual(self.refresh(rid="rf-2"), (resp, True))

    def test_rejects(self):
        with self.assertRaises(RevisionConflict):
            self.refresh(rev=6)
        with self.assertRaises(Forbidden):
            self.refresh(actor="p9")
        self.refresh(rid="rf-1")
        with self.assertRaises(Forbidden):
            self.refresh(rid="rf-1", actor="p9")      # 他人の要求 ID
        with self.assertRaises(IdempotencyConflict):
            grade.mark_ready(self.conn, "a1", actor_id="p1", request_id="rf-1", expected_revision=7,
                             machine_inputs=stub_machine_inputs)


class BatchRequestTest(M9Base):
    """run_batch の request_id（冪等）と expected_count（版の照合）。"""

    def setUp(self):
        super().setUp()
        self.fill("a1")
        self.ready_of("a1")
        self.cut = now_jst()

    def req(self, cutoff, *, rid="b-1", count=0, actor="p1"):
        return m9.run_batch(self.conn, "ev1", jst(cutoff), actor_id=actor, now_utc=FAR,
                            request_id=rid, expected_count=count)

    def test_replay_returns_same_batch(self):
        view, existed = self.req(self.cut)
        self.assertFalse(existed)
        again, existed = self.req(self.cut, count=1)
        self.assertTrue(existed)
        self.assertEqual(again, view)
        # 同じ締切を別の要求 ID で送っても、保存したバッチを返す（数は問わない）
        other, existed = self.req(self.cut, rid="b-2", count=5)
        self.assertEqual((other["batch_id"], existed), (view["batch_id"], True))
        self.assertEqual(m9.batch_count(self.conn, "ev1"), 1)
        self.assertEqual([b["batch_id"] for b in m9.list_batches(self.conn, "ev1")], [view["batch_id"]])

    def test_same_request_id_different_cutoff(self):
        self.req(self.cut)
        with self.assertRaises(IdempotencyConflict):
            self.req(next_midnight(self.cut), count=1)
        with self.assertRaises(Forbidden):
            self.req(self.cut, actor="p9")

    def test_count_mismatch(self):
        with self.assertRaises(RevisionConflict):
            self.req(self.cut, count=1)
        self.assertEqual(m9.batch_count(self.conn, "ev1"), 0)
        self.req(self.cut)
        with self.assertRaises(RevisionConflict):
            self.req(next_midnight(self.cut), rid="b-2", count=0)

    def test_later_batch_needs_rule(self):
        # 初回は later_batch_rule を問わない。後続の抽選は later_bernoulli_initial_rate のときだけ
        # マニフェストは承認後に書き換えられないので、読み出しの結果を差し替える
        real = m9.m9_config

        def placeholder(manifest):
            return {**real(manifest), "later_batch_rule": "P2-7 で確定"}

        patcher = mock.patch.object(m9, "m9_config", placeholder)
        patcher.start()
        self.addCleanup(patcher.stop)
        first, _ = self.req(self.cut)
        self.assertEqual(first["population"]["rule"], m9.RULE_INITIAL)
        setup_oral_pending(self.conn, "a2", "s2", do_release=False)
        self.fill("a2")
        self.ready_of("a2")
        with self.assertRaises(StateConflict) as cm:
            self.req(next_midnight(datetime.datetime.now(m9.JST)), rid="b-2", count=1)
        self.assertIn("later_batch_rule", str(cm.exception))
        self.assertEqual(m9.batch_count(self.conn, "ev1"), 1)
