"""口頭の三点照合・Q4 の取り込み・教授の枠・ORAL_PENDING → READY → FINAL（設計 §3.2・§6・§6.1）。"""

import json
from fractions import Fraction as F
from unittest import mock

from n1.contracts import Forbidden, IdempotencyConflict, InvalidRequest, NotFound, RevisionConflict, StateConflict
from n1.core import db
from n1.grading import grade, oral, quiz
from n1.grading.score import Pending, display_half_up

from l5_helpers import (
    TempDirTest,
    add_day4_rows,
    add_frozen_attempt,
    oral_body,
    predict,
    release,
    seed_course,
    setup_oral_pending,
    state_of,
    stub_machine_inputs,
    stub_machine_scorer,
)

PROF_INPUTS = {
    "p1_judgment.reason_alternative": 10,
    "p1_judgment.cost_responsibility": 5,
    "p2_revision.spec_revision": {"num": 5, "den": 2},
    "p2_turn_decision": 10,
}

# 独立に合計した期待値（l5_helpers の固定値から手で計算）
EXPECTED_P1 = F(20, 22) * 10 + F(9, 10) * 10 + 10 + 5
EXPECTED_P2 = (
    F(10)                                 # 予測（GOOD_PREDICTION は鍵と一致：5 + 5）
    + F(3, 3) * 5 + F(4, 5) * 5 + F(5, 2)  # 改訂：F2P・P2P・仕様の改訂
    + (1 + 1 + 0 + 1 + F(1, 2))            # 変異 slot1：Q1–Q3 (1,1,0)、Q4 (1, ½)
    + (1 + 1 + 1 + 0 + F(1, 2))            # 変異 slot2：Q1–Q3 (1,1,1)、Q4 (0, ½)
    + 10                                  # 転換判断
    + F(5, 2) + (5 + F(5, 2))             # 口頭 q1・q2
)


class FlowBase(TempDirTest):
    def setUp(self):
        super().setUp()
        self.conn = db.connect(self.tmp / "t.db")
        self.addCleanup(self.conn.close)
        seed_course(self.conn)
        add_frozen_attempt(self.conn, "a1", "s1")
        add_frozen_attempt(self.conn, "a2", "s2")
        setup_oral_pending(self.conn, "a1", "s1")
        self.n = 0

    def rid(self):
        self.n += 1
        return f"req-{self.n}"

    def oral(self, body, *, actor="p1", rid=None, rev=6):
        return oral.record_oral(self.conn, "a1", body, examiner_id=actor, request_id=rid or self.rid(), expected_revision=rev)

    def q4(self, slot, a, b, *, actor="p1", rid=None, scorer=stub_machine_scorer, rev=6, aid="a1"):
        return quiz.record_q4(
            self.conn, f"quiz-{aid}-{slot}", {"q4_a": a, "q4_b": b}, scored_by=actor,
            request_id=rid or self.rid(), expected_revision=rev, machine_scorer=scorer,
        )

    def prof(self, body, *, actor="p1", rid=None, rev=6, aid="a1"):
        return grade.record_professor_inputs(self.conn, aid, body, actor_id=actor, request_id=rid or self.rid(), expected_revision=rev)

    def fill_all(self):
        self.oral(oral_body("a1", "q1"))
        self.oral(oral_body("a1", "q2"))
        self.q4(1, 1, {"num": 1, "den": 2})
        self.q4(2, 0, {"num": 1, "den": 2})
        self.prof(PROF_INPUTS)

    def ready(self, *, actor="p1", rid=None, rev=6, inputs=stub_machine_inputs):
        return grade.mark_ready(self.conn, "a1", actor_id=actor, request_id=rid or self.rid(), expected_revision=rev, machine_inputs=inputs)

    def final(self, *, actor="p1", rid=None, rev=7, inputs=stub_machine_inputs):
        return grade.finalize(self.conn, "a1", actor_id=actor, request_id=rid or self.rid(), expected_revision=rev, machine_inputs=inputs)


class OralTest(FlowBase):
    def test_record_and_status(self):
        resp, replayed = self.oral(oral_body("a1", "q2"), rid="o1")
        self.assertFalse(replayed)
        self.assertEqual(resp["score"]["num"], 15)
        self.assertEqual(resp["score"]["den"], 2)
        self.assertEqual(resp["evidence_key"]["attempt_id"], "a1")
        self.assertEqual(resp["evidence_key"]["p2_snapshot_id"], "snap-a1-p2")
        status = oral.oral_status(self.conn, "a1")
        self.assertEqual(status["q2"]["score"], F(15, 2))
        self.assertEqual(status["q2"]["problems"], [])
        self.assertIsInstance(status["q1"]["score"], Pending)
        # 部分点とメモは note に正規 JSON で
        row = self.conn.execute("SELECT note, mode, examiner_id FROM orals").fetchone()
        self.assertEqual(json.loads(row["note"])["parts"], {"result": {"num": 5, "den": 1}, "basis": {"num": 5, "den": 2}})
        self.assertEqual((row["mode"], row["examiner_id"]), ("in_person", "p1"))
        # 口頭の記録で Attempt の版は進まない
        self.assertEqual(state_of(self.conn, "a1"), ("ORAL_PENDING", 6))

    def test_idempotent_replay(self):
        first, _ = self.oral(oral_body("a1", "q1"), rid="o1")
        again, replayed = self.oral(oral_body("a1", "q1"), rid="o1")
        self.assertTrue(replayed)
        self.assertEqual(first, again)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM orals").fetchone()[0], 1)
        with self.assertRaises(IdempotencyConflict):
            self.oral(oral_body("a1", "q1", memo="別の本文"), rid="o1")

    def test_three_point_mismatch_is_409(self):
        for field in ("target_spec_sha", "target_code_sha", "target_student_test_sha"):
            with self.subTest(field=field), self.assertRaises(StateConflict):
                self.oral(oral_body("a1", "q1", **{field: "0" * 64}))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM orals").fetchone()[0], 0)

    def test_bad_clause_or_variant_is_422(self):
        bad = [
            oral_body("a1", "q1", clause_id="C1-A3"),
            oral_body("a1", "q1", question_variant_id="C2-Q2-v1"),  # q2 の版を q1 に
            oral_body("a1", "q2", question_variant_id="C2-Q2-v9"),
            oral_body("a1", "q1", parts={"score": 4}),
            oral_body("a1", "q1", parts={"score": 2.5}),
            oral_body("a1", "q2", parts={"result": 5}),
            oral_body("a1", "q1", mode="phone"),
            oral_body("a1", "q3"),
            {**oral_body("a1", "q1"), "extra": 1},
        ]
        for body in bad:
            with self.subTest(body=body), self.assertRaises(InvalidRequest):
                self.oral(body)

    def test_authz(self):
        for actor in ("s1", "s2", "p9"):
            with self.subTest(actor=actor), self.assertRaises(Forbidden):
                self.oral(oral_body("a1", "q1"), actor=actor)

    def test_other_actor_same_request_id(self):
        self.oral(oral_body("a1", "q1"), rid="o1")
        self.conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('p2','副','professor','demo')")
        self.conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','p2','professor')")
        with self.assertRaises(Forbidden):
            self.oral(oral_body("a1", "q1"), rid="o1", actor="p2")

    def test_wrong_state_and_revision(self):
        with self.assertRaises(RevisionConflict):
            self.oral(oral_body("a1", "q1"), rev=5)
        # a2 は FROZEN（P2 snapshot もない）
        with self.assertRaises(StateConflict):
            oral.record_oral(self.conn, "a2", oral_body("a2", "q1"), examiner_id="p1", request_id="x", expected_revision=3)

    def test_tampered_row_is_pending(self):
        """行の EvidenceKey や対象が今の版と違えば欠測（古い行へ戻らない）。"""
        self.oral(oral_body("a1", "q1"))
        row = dict(self.conn.execute("SELECT * FROM orals").fetchone())
        key = json.loads(row["evidence_key_json"])
        key["change_release_id"] = "rel-other"
        self.conn.execute(
            "INSERT INTO orals(oral_id, evidence_key_json, question_id, clause_id, question_variant_id, target_spec_sha,"
            " target_code_sha, target_student_test_sha, examiner_id, assessed_at_utc, score_num, score_den, note, mode)"
            " VALUES ('oral_bad',?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (json.dumps(key), "q1", row["clause_id"], row["question_variant_id"], "f" * 64, row["target_code_sha"],
             row["target_student_test_sha"], "p1", row["assessed_at_utc"], 5, 1, row["note"], row["mode"]),
        )
        status = oral.oral_status(self.conn, "a1")
        self.assertIsInstance(status["q1"]["score"], Pending)
        self.assertIn("EvidenceKey が今の版と違う", status["q1"]["problems"])
        self.assertIn("target_spec_sha が P2 snapshot と違う", status["q1"]["problems"])

    def test_card_view(self):
        view = oral.oral_card_view(self.conn, "a1")
        self.assertEqual(view["clause_id"], "C2-A2")
        self.assertEqual(view["card"], "C2")
        self.assertIn("q1", view["variants"])
        self.assertIn("q2", view["variants"])


class Q4Test(FlowBase):
    def test_no_scorer_is_409(self):
        # L4 の score_machine が入っても、供給元が無い場合の挙動を確かめられるよう既定を外す
        with mock.patch.object(quiz, "default_machine_scorer", return_value=None), self.assertRaises(StateConflict):
            self.q4(1, 1, 1, scorer=None)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM quiz_scores").fetchone()[0], 0)

    def test_default_scorer_is_l4(self):
        """既定の Q1–Q3 採点は L4 の n1.mutation.score_machine で、鍵どおりに 0/1 を返す。"""
        import n1.mutation
        from l5_helpers import MACHINE_Q

        self.assertIs(quiz.default_machine_scorer(), n1.mutation.score_machine)
        for slot in (1, 2):
            with self.subTest(slot=slot):
                got = n1.mutation.score_machine(self.conn, f"quiz-a1-{slot}", f"ans-a1-{slot}")
                self.assertEqual({q: got[q] for q in ("q1", "q2", "q3")}, MACHINE_Q[slot])
        # スタブを渡さず、既定の採点関数で Q4 を記録できる
        resp, _ = self.q4(1, 1, {"num": 1, "den": 2}, scorer=None)
        self.assertEqual((resp["q1"], resp["q2"], resp["q3"]), (1, 1, 0))
        resp, _ = self.q4(2, 0, {"num": 1, "den": 2}, scorer=None)
        self.assertEqual((resp["q1"], resp["q2"], resp["q3"]), (1, 1, 1))

    def test_record(self):
        resp, replayed = self.q4(1, 1, {"num": 1, "den": 2}, rid="q")
        self.assertFalse(replayed)
        self.assertEqual((resp["q1"], resp["q2"], resp["q3"]), (1, 1, 0))
        self.assertEqual((resp["points"]["num"], resp["points"]["den"]), (7, 2))
        row = self.conn.execute("SELECT q4_mech, q4_effect, scored_by FROM quiz_scores").fetchone()
        self.assertEqual(tuple(row), ("1", "0.5", "p1"))
        again, replayed = self.q4(1, 1, {"num": 1, "den": 2}, rid="q")
        self.assertTrue(replayed)
        self.assertEqual(again, resp)
        status = quiz.quiz_status(self.conn, "a1")
        self.assertEqual(status[1]["score"], F(7, 2))
        self.assertIsInstance(status[2]["score"], Pending)

    def test_rescore_and_levels(self):
        first, _ = self.q4(1, 1, 1)
        self.assertEqual(first["seq"], 1)
        # 訂正は seq を1つ進めた行の追記。今の点は seq が最大の行（L1 39d8dbc の quiz_scores.seq）
        second, _ = self.q4(1, 0, 0)
        self.assertEqual(second["seq"], 2)
        rows = self.conn.execute("SELECT seq, q4_mech FROM quiz_scores WHERE quiz_id='quiz-a1-1' ORDER BY seq").fetchall()
        self.assertEqual([(r["seq"], r["q4_mech"]) for r in rows], [(1, "1"), (2, "0")])
        status = quiz.quiz_status(self.conn, "a1")[1]
        self.assertEqual((status["record"]["seq"], status["record"]["q4_a"]), (2, "0"))
        for a, b in ((2, 0), ({"num": 1, "den": 3}, 0), (0.5, 0), (None, 1), ("pending", 1)):
            with self.subTest(a=a, b=b), self.assertRaises(InvalidRequest):
                self.q4(2, a, b)

    def test_authz_and_missing(self):
        for actor in ("s1", "p9"):
            with self.subTest(actor=actor), self.assertRaises(Forbidden):
                self.q4(1, 1, 1, actor=actor)
        with self.assertRaises(NotFound):
            quiz.record_q4(self.conn, "nope", {"q4_a": 1, "q4_b": 1}, scored_by="p1", request_id="x",
                           expected_revision=6, machine_scorer=stub_machine_scorer)


class ProfessorInputsTest(FlowBase):
    def test_merge(self):
        self.prof({"p1_judgment.reason_alternative": 10})
        self.prof({"p2_turn_decision": 5})
        self.prof({"p2_turn_decision": 10})
        self.assertEqual(
            grade.professor_inputs(self.conn, "a1"),
            {"p1_judgment.reason_alternative": F(10), "p2_turn_decision": F(10)},
        )

    def test_rejects(self):
        for body in ({}, {"x": 1}, {"p2_turn_decision": 7}, {"p2_revision.spec_revision": 10}, {"p2_turn_decision": 10.0}):
            with self.subTest(body=body), self.assertRaises(InvalidRequest):
                self.prof(body)
        for actor in ("s1", "p9"):
            with self.subTest(actor=actor), self.assertRaises(Forbidden):
                self.prof({"p2_turn_decision": 10}, actor=actor)

    def test_p2_needs_prediction(self):
        """P2 の枠は予測の確定が前提（a2 を CHANGE_OPEN にして予測前に採点 → 409）。P1 の枠は付けられる。"""
        self.assertEqual(state_of(self.conn, "a2")[0], "CHANGE_OPEN")
        with self.assertRaises(StateConflict):
            self.prof({"p2_turn_decision": 10}, aid="a2", rev=3)
        resp, _ = self.prof({"p1_judgment.reason_alternative": 5}, aid="a2", rev=3)
        self.assertEqual(resp["professor_inputs"], {"p1_judgment.reason_alternative": {"num": 5, "den": 1}})
        key = json.loads(self.conn.execute("SELECT evidence_key_json FROM grades WHERE attempt_id='a2'").fetchone()[0])
        self.assertIsNone(key["p2_snapshot_id"])


class ReadyFinalTest(FlowBase):
    def test_ready_missing_is_409(self):
        with self.assertRaises(StateConflict) as cm:
            self.ready()
        self.assertIn("口頭 q1", str(cm.exception))
        self.fill_all()
        # 機械の枠は READY では必須にしない（FINAL で必須）
        resp, _ = self.ready(inputs=None)
        self.assertEqual(resp["attempt"]["state"], "READY")

    def test_ready_authz_revision_and_order(self):
        self.fill_all()
        for actor in ("s1", "s2", "p9"):
            with self.subTest(actor=actor), self.assertRaises(Forbidden):
                self.ready(actor=actor)
        with self.assertRaises(RevisionConflict):
            self.ready(rev=5)
        # 順序違反：ORAL_PENDING から FINAL
        with self.assertRaises(StateConflict):
            self.final(rev=6)
        self.assertEqual(state_of(self.conn, "a1"), ("ORAL_PENDING", 6))

    def test_full_flow(self):
        self.fill_all()
        resp, replayed = self.ready(rid="r")
        self.assertFalse(replayed)
        self.assertEqual(state_of(self.conn, "a1"), ("READY", 7))
        again, replayed = self.ready(rid="r")
        self.assertTrue(replayed)
        self.assertEqual(again["grade_id"], resp["grade_id"])
        self.assertEqual(again["attempt"]["state"], "READY")
        # READY 後は口頭・Q4 を書けない
        with self.assertRaises(StateConflict):
            self.oral(oral_body("a1", "q1"), rev=7)

        # 機械の枠の Run が無い・未接続なら確定しない（0 で埋めない）。既定は runs から読む
        with self.assertRaises(StateConflict) as cm:
            self.final(inputs=None)
        self.assertIn("P1 契約 の Run がない", str(cm.exception))
        self.assertIn("P1 追跡 が未接続", str(cm.exception))
        # M8・M9 の行（Day 4）が無ければ遷移の証拠不足で 409
        with self.assertRaises(StateConflict):
            self.final()
        self.assertEqual(state_of(self.conn, "a1"), ("READY", 7))
        add_day4_rows(self.conn, "a1")
        for actor in ("s1", "p9"):
            with self.subTest(actor=actor), self.assertRaises(Forbidden):
                self.final(actor=actor)
        resp, _ = self.final(rid="f")
        self.assertEqual(state_of(self.conn, "a1"), ("FINAL", 8))

        fg = grade.final_grade(self.conn, "a1")
        self.assertEqual(fg["finalized_by"], "p1")
        comp = fg["components"]
        p1 = F(comp["p1"]["num"], comp["p1"]["den"])
        p2 = F(comp["p2"]["num"], comp["p2"]["den"])
        total = F(comp["total"]["num"], comp["total"]["den"])
        self.assertEqual(p1, EXPECTED_P1)
        self.assertEqual(p2, EXPECTED_P2)
        self.assertEqual(total, EXPECTED_P1 + EXPECTED_P2)
        self.assertEqual(comp["total"]["display"], display_half_up(EXPECTED_P1 + EXPECTED_P2))
        self.assertEqual(comp["rounding"], "display_half_up_2")
        row = self.conn.execute("SELECT answer_key_version, evidence_key_json FROM grades WHERE grade_id=?", (fg["grade_id"],)).fetchone()
        self.assertEqual(row["answer_key_version"], "K-2026.12.22-2")
        self.assertEqual(json.loads(row["evidence_key_json"])["p2_snapshot_id"], "snap-a1-p2")

        # FINAL の後は教授の枠も変えない・二重確定しない
        with self.assertRaises(StateConflict):
            self.prof({"p2_turn_decision": 0}, rev=8)
        with self.assertRaises(StateConflict):
            self.final(rev=8)


class NoPredictionTest(TempDirTest):
    """予測が無いまま ORAL_PENDING に来ることはない（EVIDENCE_REQUIREMENTS）が、口頭・READY も予測の確定を先に確かめる。"""

    def test_oral_before_prediction(self):
        conn = db.connect(self.tmp / "t.db")
        self.addCleanup(conn.close)
        seed_course(conn)
        add_frozen_attempt(conn, "a1", "s1")
        release(conn)
        with self.assertRaises(StateConflict):
            oral.record_oral(conn, "a1", oral_body("a1", "q1"), examiner_id="p1", request_id="x", expected_revision=3)
        with self.assertRaises(StateConflict):
            grade.mark_ready(conn, "a1", actor_id="p1", request_id="y", expected_revision=3)
        predict(conn, "a1", "s1")
        self.assertEqual(state_of(conn, "a1"), ("REVISING", 4))
