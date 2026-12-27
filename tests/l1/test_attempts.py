import unittest

from n1.contracts import (
    AttemptState,
    Forbidden,
    IdempotencyConflict,
    InvalidRequest,
    NotFound,
    RevisionConflict,
    StateConflict,
)
from n1.core import attempts, db
from helpers import TempDirTest, seed

T = "2026-12-22T00:00:00Z"
OP_AUTHORING = attempts.operation_name(AttemptState.AUTHORING)

# 遷移先 -> その遷移の証拠を入れる effects（attempts.EVIDENCE_REQUIREMENTS に対応。Attempt a1・ExamVersion ev1）
EVIDENCE = {
    AttemptState.AUTHORING: [
        ("INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, git_ref) VALUES ('sd0','a1','DRAFT0','spec0','c0')", ()),
    ],
    AttemptState.FROZEN: [
        ("INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, code_sha, student_test_sha, git_ref)"
         " VALUES ('sp1','a1','P1','spec1','code1','test1','c1')", ()),
        ("INSERT INTO decisions(decision_id, attempt_id, phase, reason, server_time_utc) VALUES ('d1','a1','P1','理由',?)", (T,)),
        ("INSERT INTO gate_runs(gate_run_id, attempt_id, snapshot_id, ruleset_version, dictionary_version, result_json)"
         " VALUES ('g1','a1','sp1','F','D','{}')", ()),
        # status は問わない（infra_error でも凍結は進める。interfaces §9.6）
        ("INSERT INTO runs(run_id, exam_version_id, attempt_id, snapshot_id, purpose, phase, status, result_json)"
         " VALUES ('run1','ev1','a1','sp1','p1_contract','P1','infra_error','{}')", ()),
    ],
    AttemptState.CHANGE_OPEN: [
        ("INSERT INTO change_releases(change_release_id, exam_version_id, card, released_by, released_at_utc)"
         " VALUES ('cr1','ev1','C2','p1',?)", (T,)),
    ],
    AttemptState.REVISING: [
        ("INSERT INTO predictions(prediction_id, attempt_id, change_release_id, change_set_json, keep_set_json, submitted_at_utc)"
         " VALUES ('pr1','a1','cr1','[]','[]',?)", (T,)),
    ],
    AttemptState.PREDICTING: [
        # 変更票（REVISING → PREDICTING の証拠。interfaces §9.10）
        ("INSERT INTO change_tickets(ticket_id, attempt_id, change_release_id) VALUES ('tk1','a1','cr1')", ()),
        ("INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, code_sha, student_test_sha, parent_snapshot_id, git_ref)"
         " VALUES ('sp2','a1','P2','spec2','code2','test2','sp1','c2')", ()),
        ("INSERT INTO quizzes(quiz_id, attempt_id, p2_snapshot_id, slot, source, problem_json) VALUES ('q1','a1','sp2',1,'reference','{}')", ()),
        ("INSERT INTO quizzes(quiz_id, attempt_id, p2_snapshot_id, slot, source, problem_json) VALUES ('q2','a1','sp2',2,'reference','{}')", ()),
        ("INSERT INTO quiz_keys(quiz_id, answer_key_json) VALUES ('q1','{}')", ()),
        ("INSERT INTO quiz_keys(quiz_id, answer_key_json) VALUES ('q2','{}')", ()),
    ],
    AttemptState.ORAL_PENDING: [
        ("INSERT INTO quiz_answers(answer_id, quiz_id, q1, submitted_at_utc) VALUES ('an1','q1','YES',?)", (T,)),
        ("INSERT INTO quiz_answers(answer_id, quiz_id, q1, submitted_at_utc) VALUES ('an2','q2','NO',?)", (T,)),
    ],
    AttemptState.READY: [
        ("INSERT INTO quiz_scores(quiz_id, answer_id, seq, q1, q4_effect) VALUES ('q1','an1',1,1,'1')", ()),
        ("INSERT INTO quiz_scores(quiz_id, answer_id, seq, q1, q4_effect) VALUES ('q2','an2',1,0,'0.5')", ()),
        ("INSERT INTO orals(oral_id, evidence_key_json) VALUES ('o1','{\"attempt_id\":\"a1\"}')", ()),
    ],
    AttemptState.FINAL: [
        ("INSERT INTO grades(grade_id, attempt_id, evidence_key_json, components_json, state, finalized_by, finalized_at_utc)"
         " VALUES ('gr1','a1','{}','{}','final','p1',?)", (T,)),
        ("INSERT INTO m8_results(attempt_id, grade_id) VALUES ('a1','gr1')", ()),
        ("INSERT INTO m9_batches(batch_id, exam_version_id, cutoff_jst) VALUES ('mb1','ev1',?)", (T,)),
        ("INSERT INTO m9_classifications(attempt_id, batch_id, category) VALUES ('a1','mb1','excluded')", ()),
    ],
}

PATH = [
    (AttemptState.AUTHORING, "s1"), (AttemptState.FROZEN, "s1"), (AttemptState.CHANGE_OPEN, "p1"),
    (AttemptState.REVISING, "s1"), (AttemptState.PREDICTING, "s1"), (AttemptState.ORAL_PENDING, "s1"),
    (AttemptState.READY, "p1"), (AttemptState.FINAL, "p1"),
]


class AttemptsTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.conn = db.connect(self.tmp / "t.sqlite3")
        self.addCleanup(self.conn.close)
        seed(self.conn)

    def go(self, to, rev, req, body="b1", actor="s1", effects=None, attempt="a1", **kw):
        if effects is None:  # 既定では遷移先の証拠を入れる
            effects = EVIDENCE[to]
        return attempts.transition(
            self.conn, attempt, to_state=to, expected_revision=rev, request_id=req, body_sha=body,
            actor_id=actor, effects=effects, **kw,
        )

    def count(self, table):
        return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def test_full_path_with_evidence(self):
        for i, (state, actor) in enumerate(PATH):
            att = self.go(state, i, f"r{i}", actor=actor)
            self.assertEqual((att.state, att.revision), (state, i + 1))
        self.assertEqual(self.count("audit_events"), len(PATH))

    def test_each_transition_without_evidence_is_409_and_rolls_back(self):
        """どの遷移も、証拠が欠ければ StateConflict（409）で、状態も監査も冪等記録も変わらない。"""
        for i, (state, actor) in enumerate(PATH):
            before = (self.count("audit_events"), self.count("idempotency"))
            with self.assertRaises(StateConflict, msg=state.value):
                self.go(state, i, f"bare{i}", actor=actor, effects=[])
            att = attempts.get_attempt(self.conn, "a1")
            self.assertEqual(att.revision, i, state.value)
            self.assertEqual((self.count("audit_events"), self.count("idempotency")), before)
            self.go(state, i, f"r{i}", actor=actor)  # 証拠付きなら進める

    def test_partial_evidence_is_409(self):
        self.go(AttemptState.AUTHORING, 0, "r0")
        # P1 の snapshot だけで、判断ログと形式ゲートがない
        with self.assertRaises(StateConflict) as ctx:
            self.go(AttemptState.FROZEN, 1, "r1", effects=EVIDENCE[AttemptState.FROZEN][:1])
        self.assertIn("判断ログ", str(ctx.exception))
        self.assertEqual(self.count("snapshots"), 1)  # 入れた P1 も巻き戻る

    def test_frozen_needs_p1_contract_run_of_own_p1_snapshot(self):
        """AUTHORING → FROZEN には、この Attempt の P1 snapshot の p1_contract の Run が要る（interfaces §9.6）。"""
        self.go(AttemptState.AUTHORING, 0, "r0")
        base = EVIDENCE[AttemptState.FROZEN][:3]
        self.conn.execute(
            "INSERT INTO attempts(attempt_id, course_id, exam_version_id, student_id, state, revision) VALUES ('a2','c1','ev1','s2','DRAFT',0)"
        )
        self.conn.execute(
            "INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, code_sha, student_test_sha, git_ref)"
            " VALUES ('x1','a2','P1','s','c','t','g')"
        )
        run = ("INSERT INTO runs(run_id, exam_version_id, attempt_id, snapshot_id, purpose, phase, status, result_json)"
               " VALUES (?, 'ev1', ?, ?, ?, ?, 'ok', '{}')")
        wrong = {
            "契約 Run なし": [],
            "目的が違う": [(run, ("w1", "a1", "sp1", "f2p", "P1"))],
            "他の Attempt の snapshot": [(run, ("w2", "a1", "x1", "p1_contract", "P1"))],
            "他の Attempt の Run": [(run, ("w3", "a2", "x1", "p1_contract", "P1"))],
        }
        for name, extra in wrong.items():
            with self.assertRaises(StateConflict, msg=name) as ctx:
                self.go(AttemptState.FROZEN, 1, f"r-{name}", effects=base + extra)
            self.assertIn("P1 の契約 Run", str(ctx.exception), name)
        att = self.go(AttemptState.FROZEN, 1, "r1", effects=base + [(run, ("ok1", "a1", "sp1", "p1_contract", "P1"))])
        self.assertEqual(att.state, AttemptState.FROZEN)

    def _to_revising(self):
        for i, (state, actor) in enumerate(PATH[:4]):
            self.go(state, i, f"r{i}", actor=actor)

    def test_predicting_without_ticket_or_p2_snapshot_is_409(self):
        """変更票も P2 の snapshot もなければ 409（interfaces §9.14）。"""
        self._to_revising()
        with self.assertRaises(StateConflict) as ctx:
            self.go(AttemptState.PREDICTING, 4, "r4", effects=[])
        self.assertIn("変更票", str(ctx.exception))
        self.assertEqual(self.count("snapshots"), 2)  # DRAFT0 と P1 だけ
        self.assertEqual(attempts.get_attempt(self.conn, "a1").state, AttemptState.REVISING)

    def test_predicting_with_pre_ticket_p2_snapshot_and_quiz_is_allowed(self):
        """変更票の導入前に凍結した Attempt（P2 の snapshot と Quiz はあり、票はない）は進める。"""
        self._to_revising()
        for sql, params in EVIDENCE[AttemptState.PREDICTING][1:]:  # 変更票だけを除く
            self.conn.execute(sql, params)
        self.assertEqual(self.count("change_tickets"), 0)
        att = self.go(AttemptState.PREDICTING, 4, "r4", effects=[])
        self.assertEqual(att.state, AttemptState.PREDICTING)

    def test_predicting_with_ticket_is_allowed(self):
        """通常の場合：変更票があれば進める。"""
        self._to_revising()
        att = self.go(AttemptState.PREDICTING, 4, "r4")
        self.assertEqual(att.state, AttemptState.PREDICTING)

    def test_pending_quiz_score_blocks_ready(self):
        for i, (state, actor) in enumerate(PATH[:6]):
            self.go(state, i, f"r{i}", actor=actor)
        pending = [
            ("INSERT INTO quiz_scores(quiz_id, answer_id, seq, q1, q4_effect) VALUES ('q1','an1',1,1,'1')", ()),
            ("INSERT INTO quiz_scores(quiz_id, answer_id, seq, q1, q4_effect) VALUES ('q2','an2',1,0,'pending')", ()),
            ("INSERT INTO orals(oral_id, evidence_key_json) VALUES ('o1','{\"attempt_id\":\"a1\"}')", ()),
        ]
        with self.assertRaises(StateConflict):
            self.go(AttemptState.READY, 6, "r6", actor="p1", effects=pending)

    def test_ready_uses_latest_quiz_score_seq(self):
        """点の訂正は seq を進めた追記で、最新の seq だけが READY の証拠になる。"""
        for i, (state, actor) in enumerate(PATH[:6]):
            self.go(state, i, f"r{i}", actor=actor)
        score = "INSERT INTO quiz_scores(quiz_id, answer_id, seq, q1, q4_effect) VALUES (?,?,?,?,?)"
        oral = ("INSERT INTO orals(oral_id, evidence_key_json) VALUES ('o1','{\"attempt_id\":\"a1\"}')", ())
        q1 = (score, ("q1", "an1", 1, 1, "1"))
        # 古い seq が確定でも、最新が pending なら進めない
        with self.assertRaises(StateConflict):
            self.go(AttemptState.READY, 6, "r6", actor="p1",
                    effects=[q1, (score, ("q2", "an2", 1, 0, "1")), (score, ("q2", "an2", 2, 0, "pending")), oral])
        # 古い seq が pending でも、最新が確定なら進める
        att = self.go(AttemptState.READY, 6, "r7", actor="p1",
                      effects=[q1, (score, ("q2", "an2", 1, 0, "pending")), (score, ("q2", "an2", 2, 0, "0.5")), oral])
        self.assertEqual(att.state, AttemptState.READY)

    def test_other_attempts_evidence_does_not_count(self):
        self.conn.execute(
            "INSERT INTO attempts(attempt_id, course_id, exam_version_id, student_id, state, revision) VALUES ('a2','c1','ev1','s2','DRAFT',0)"
        )
        other = [("INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, git_ref) VALUES ('x0','a2','DRAFT0','s','c')", ())]
        with self.assertRaises(StateConflict):
            self.go(AttemptState.AUTHORING, 0, "r0", effects=other)

    def test_state_violation_skipping_and_backwards(self):
        with self.assertRaises(StateConflict):
            self.go(AttemptState.FROZEN, 0, "r1")
        self.go(AttemptState.AUTHORING, 0, "r2")
        with self.assertRaises(StateConflict):
            self.go(AttemptState.DRAFT, 1, "r3", effects=[])
        with self.assertRaises(StateConflict):
            self.go(AttemptState.AUTHORING, 1, "r4", effects=[])

    def test_final_is_terminal(self):
        self.conn.execute("UPDATE attempts SET state='FINAL', revision=8")
        with self.assertRaises(StateConflict):
            self.go(AttemptState.AUTHORING, 8, "r1", actor="p1")

    def test_non_owner_forbidden(self):
        with self.assertRaises(Forbidden):
            self.go(AttemptState.AUTHORING, 0, "r1", actor="s2")
        with self.assertRaises(Forbidden):
            self.go(AttemptState.AUTHORING, 0, "r1", actor="nobody")
        self.assertEqual(attempts.get_attempt(self.conn, "a1").state, AttemptState.DRAFT)

    def test_role_mismatch_forbidden(self):
        with self.assertRaises(Forbidden):  # 教授は学生の遷移をできない
            self.go(AttemptState.AUTHORING, 0, "r1", actor="p1")
        self.conn.execute("UPDATE attempts SET state='FROZEN', revision=2")
        with self.assertRaises(Forbidden):  # 学生は公開できない
            self.go(AttemptState.CHANGE_OPEN, 2, "r2", actor="s1")

    def test_revision_conflict(self):
        self.go(AttemptState.AUTHORING, 0, "r1")
        with self.assertRaises(RevisionConflict):
            self.go(AttemptState.FROZEN, 0, "r2")

    def test_missing_attempt_and_bad_input(self):
        with self.assertRaises(NotFound):
            self.go(AttemptState.AUTHORING, 0, "r1", attempt="zzz")
        with self.assertRaises(InvalidRequest):
            self.go("BOGUS", 0, "r1", effects=[])
        with self.assertRaises(InvalidRequest):
            self.go(AttemptState.AUTHORING, 0, "")
        with self.assertRaises(InvalidRequest):
            self.go(AttemptState.AUTHORING, -1, "r1")

    def test_idempotent_replay_same_body(self):
        first = self.go(AttemptState.AUTHORING, 0, "same", response={"x": 1})
        again = self.go(AttemptState.AUTHORING, 0, "same", effects=[])
        self.assertEqual(first, again)
        self.assertEqual(attempts.get_attempt(self.conn, "a1").revision, 1)
        self.assertEqual(self.count("audit_events"), 1)
        stored = attempts.find_replay(self.conn, "a1", "same", "b1", actor_id="s1", operation=OP_AUTHORING)
        self.assertEqual(stored["response"], {"x": 1})

    def test_idempotent_replay_survives_later_revisions(self):
        first = self.go(AttemptState.AUTHORING, 0, "same")
        self.go(AttemptState.FROZEN, 1, "other")
        self.assertEqual(self.go(AttemptState.AUTHORING, 0, "same", effects=[]), first)

    def test_different_body_same_request_id_conflicts(self):
        self.go(AttemptState.AUTHORING, 0, "same", body="b1")
        with self.assertRaises(IdempotencyConflict):
            self.go(AttemptState.AUTHORING, 0, "same", body="b2", effects=[])

    def test_replay_does_not_leak_to_non_owner(self):
        self.go(AttemptState.AUTHORING, 0, "same")
        with self.assertRaises(Forbidden):
            self.go(AttemptState.AUTHORING, 0, "same", actor="s2")

    def test_same_request_id_by_other_actor_is_forbidden(self):
        """学生の要求と同じ ID・同じ本文で教授が要求しても、学生の結果は返らず 403（P1-5）。"""
        self.go(AttemptState.AUTHORING, 0, "same", response={"secret": 1})
        with self.assertRaises(Forbidden):
            self.go(AttemptState.AUTHORING, 0, "same", actor="p1", effects=[])
        with self.assertRaises(Forbidden):
            attempts.find_replay(self.conn, "a1", "same", "b1", actor_id="p1", operation=OP_AUTHORING)

    def test_same_request_id_for_other_operation_conflicts(self):
        """同じ ID・同じ本文でも、操作種別が違えば再送とみなさない（P1-5）。"""
        self.go(AttemptState.AUTHORING, 0, "same")
        with self.assertRaises(IdempotencyConflict):
            self.go(AttemptState.FROZEN, 1, "same")
        with self.assertRaises(IdempotencyConflict):
            attempts.find_replay(self.conn, "a1", "same", "b1", actor_id="s1",
                                 operation=attempts.operation_name(AttemptState.FROZEN))
        self.assertEqual(attempts.get_attempt(self.conn, "a1").state, AttemptState.AUTHORING)

    def test_effects_commit_with_state_atomically(self):
        self.go(AttemptState.AUTHORING, 0, "r1")
        self.assertEqual(self.count("snapshots"), 1)

    def test_failed_effect_rolls_back_everything(self):
        bad = [("INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, git_ref) VALUES (?,?,?,?,?)",
                ("sn1", "a1", "NOT_A_PHASE", "sha", "commit"))]
        with self.assertRaises(InvalidRequest):
            self.go(AttemptState.AUTHORING, 0, "r1", effects=bad)
        att = attempts.get_attempt(self.conn, "a1")
        self.assertEqual((att.state, att.revision), (AttemptState.DRAFT, 0))
        for table in ("snapshots", "audit_events", "idempotency"):
            self.assertEqual(self.count(table), 0, table)
        self.assertFalse(self.conn.in_transaction)
        # 同じ request_id で正しく再試行できる
        self.go(AttemptState.AUTHORING, 0, "r1")

    def test_can_read(self):
        att = attempts.get_attempt(self.conn, "a1")
        self.assertTrue(attempts.can_read(self.conn, att, "s1"))
        self.assertTrue(attempts.can_read(self.conn, att, "p1"))
        self.assertFalse(attempts.can_read(self.conn, att, "s2"))


if __name__ == "__main__":
    unittest.main()
