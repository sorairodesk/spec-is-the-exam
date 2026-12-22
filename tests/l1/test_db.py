import sqlite3
import unittest

from n1.core import db
from helpers import TempDirTest, seed

EXPECTED_TABLES = {
    "users", "courses", "enrollments", "exam_versions", "attempts", "snapshots", "decisions", "gate_runs",
    "generation_artifacts", "runs", "run_cases", "change_releases", "change_views", "predictions",
    "change_tickets", "quizzes", "quiz_keys", "quiz_answers", "quiz_scores", "orals", "grades",
    "rubric_amendments", "m8_results", "m9_batches", "m9_classifications", "m9_seeds", "audit_events",
    "idempotency",
}


class DbTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.conn = db.connect(self.tmp / "t.sqlite3")
        self.addCleanup(self.conn.close)

    def test_all_tables_exist_with_created_at(self):
        names = {r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        self.assertEqual(names, EXPECTED_TABLES)
        for table in names:
            cols = {r["name"] for r in self.conn.execute(f'PRAGMA table_info("{table}")')}
            self.assertIn("created_at_utc", cols, table)

    def test_wal_and_foreign_keys(self):
        self.assertEqual(self.conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(self.conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO enrollments(course_id, user_id, role) VALUES ('nope','nope','student')"
            )

    def test_reconnect_is_idempotent(self):
        db.connect(self.tmp / "t.sqlite3").close()

    def test_append_only_rejects_update_and_delete(self):
        seed(self.conn)
        for sql in (
            "UPDATE users SET display_name='x' WHERE user_id='s1'",
            "DELETE FROM users WHERE user_id='s2'",
            "UPDATE courses SET title='x'",
            "DELETE FROM enrollments",
        ):
            with self.assertRaises(sqlite3.IntegrityError, msg=sql):
                self.conn.execute(sql)

    def test_audit_and_idempotency_are_append_only(self):
        self.conn.execute(
            "INSERT INTO audit_events(event_id, action, server_time_utc) VALUES ('e1','a','2026-12-22T00:00:00Z')"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("UPDATE audit_events SET action='b'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("DELETE FROM audit_events")

    def test_attempts_only_state_and_revision_updatable(self):
        seed(self.conn)
        self.conn.execute("UPDATE attempts SET state='AUTHORING', revision=1 WHERE attempt_id='a1'")
        for sql in (
            "UPDATE attempts SET student_id='s2' WHERE attempt_id='a1'",
            "UPDATE attempts SET deadline_utc='2027-01-01' WHERE attempt_id='a1'",
            "UPDATE attempts SET accommodation_json='{}' WHERE attempt_id='a1'",
            "UPDATE attempts SET course_id='c1', exam_version_id='ev1', attempt_id='zz' WHERE attempt_id='a1'",
            "DELETE FROM attempts WHERE attempt_id='a1'",
        ):
            with self.assertRaises(sqlite3.IntegrityError, msg=sql):
                self.conn.execute(sql)

    def test_exam_version_approval_metadata_once(self):
        seed(self.conn)
        self.conn.execute("UPDATE exam_versions SET approved_by='p1', approved_at_utc='2026-12-22T00:00:00Z'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("UPDATE exam_versions SET approved_by='s1'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("UPDATE exam_versions SET manifest_json='{\"x\":1}'")


if __name__ == "__main__":
    unittest.main()
