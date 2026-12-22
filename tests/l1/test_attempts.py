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


class AttemptsTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.conn = db.connect(self.tmp / "t.sqlite3")
        self.addCleanup(self.conn.close)
        seed(self.conn)

    def go(self, to, rev, req, body="b1", actor="s1", effects=(), attempt="a1", **kw):
        return attempts.transition(
            self.conn, attempt, to_state=to, expected_revision=rev, request_id=req, body_sha=body,
            actor_id=actor, effects=effects, **kw,
        )

    def test_full_path_with_correct_actors(self):
        path = [
            (AttemptState.AUTHORING, "s1"), (AttemptState.FROZEN, "s1"), (AttemptState.CHANGE_OPEN, "p1"),
            (AttemptState.REVISING, "s1"), (AttemptState.PREDICTING, "s1"), (AttemptState.ORAL_PENDING, "s1"),
            (AttemptState.READY, "p1"), (AttemptState.FINAL, "p1"),
        ]
        for i, (state, actor) in enumerate(path):
            att = self.go(state, i, f"r{i}", actor=actor)
            self.assertEqual((att.state, att.revision), (state, i + 1))
        events = self.conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
        self.assertEqual(events, len(path))

    def test_state_violation_skipping_and_backwards(self):
        with self.assertRaises(StateConflict):
            self.go(AttemptState.FROZEN, 0, "r1")
        self.go(AttemptState.AUTHORING, 0, "r2")
        with self.assertRaises(StateConflict):
            self.go(AttemptState.DRAFT, 1, "r3")
        with self.assertRaises(StateConflict):
            self.go(AttemptState.AUTHORING, 1, "r4")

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
            self.go("BOGUS", 0, "r1")
        with self.assertRaises(InvalidRequest):
            self.go(AttemptState.AUTHORING, 0, "")
        with self.assertRaises(InvalidRequest):
            self.go(AttemptState.AUTHORING, -1, "r1")

    def test_idempotent_replay_same_body(self):
        first = self.go(AttemptState.AUTHORING, 0, "same", response={"x": 1})
        again = self.go(AttemptState.AUTHORING, 0, "same")
        self.assertEqual(first, again)
        self.assertEqual(attempts.get_attempt(self.conn, "a1").revision, 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0], 1)
        self.assertEqual(attempts.find_replay(self.conn, "a1", "same", "b1")["response"], {"x": 1})

    def test_idempotent_replay_survives_later_revisions(self):
        first = self.go(AttemptState.AUTHORING, 0, "same")
        self.go(AttemptState.FROZEN, 1, "other")
        self.assertEqual(self.go(AttemptState.AUTHORING, 0, "same"), first)

    def test_different_body_same_request_id_conflicts(self):
        self.go(AttemptState.AUTHORING, 0, "same", body="b1")
        with self.assertRaises(IdempotencyConflict):
            self.go(AttemptState.AUTHORING, 0, "same", body="b2")

    def test_replay_does_not_leak_to_non_owner(self):
        self.go(AttemptState.AUTHORING, 0, "same")
        with self.assertRaises(Forbidden):
            self.go(AttemptState.AUTHORING, 0, "same", actor="s2")

    def test_effects_commit_with_state_atomically(self):
        effects = [("INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, git_ref) VALUES (?,?,?,?,?)",
                    ("sn1", "a1", "DRAFT0", "sha", "commit"))]
        self.go(AttemptState.AUTHORING, 0, "r1", effects=effects)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0], 1)

    def test_failed_effect_rolls_back_everything(self):
        bad = [("INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, git_ref) VALUES (?,?,?,?,?)",
                ("sn1", "a1", "NOT_A_PHASE", "sha", "commit"))]
        with self.assertRaises(InvalidRequest):
            self.go(AttemptState.AUTHORING, 0, "r1", effects=bad)
        att = attempts.get_attempt(self.conn, "a1")
        self.assertEqual((att.state, att.revision), (AttemptState.DRAFT, 0))
        for table in ("snapshots", "audit_events", "idempotency"):
            self.assertEqual(self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0, table)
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
