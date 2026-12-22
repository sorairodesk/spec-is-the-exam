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

    def test_exam_version_manifest_rewrite_only_with_approval(self):
        """manifest の書き換えは承認と同じ UPDATE でだけ通る（path: → git: の固定。interfaces §9.2）。"""
        seed(self.conn)
        with self.assertRaises(sqlite3.IntegrityError):  # 承認なしの書き換え
            self.conn.execute("UPDATE exam_versions SET manifest_json='{\"x\":1}', manifest_sha256='y'")
        self.conn.execute(
            "UPDATE exam_versions SET approved_by='p1', approved_at_utc='2026-12-22T00:00:00Z', manifest_json='{\"x\":1}', manifest_sha256='y'"
        )
        row = self.conn.execute("SELECT manifest_json, manifest_sha256 FROM exam_versions").fetchone()
        self.assertEqual(tuple(row), ('{"x":1}', "y"))

    def test_recursive_triggers_on_every_connection(self):
        self.assertEqual(self.conn.execute("PRAGMA recursive_triggers").fetchone()[0], 1)
        other = db.connect(self.tmp / "t.sqlite3")
        self.addCleanup(other.close)
        self.assertEqual(other.execute("PRAGMA recursive_triggers").fetchone()[0], 1)

    def test_replace_cannot_swap_append_only_rows(self):
        """INSERT OR REPLACE・REPLACE の暗黙の削除も DELETE トリガで拒否する（P1-7）。"""
        seed(self.conn)
        t = "2026-12-22T00:00:00Z"
        self.conn.execute("INSERT INTO audit_events(event_id, action, server_time_utc) VALUES ('e1','a',?)", (t,))
        self.conn.execute(
            "INSERT INTO grades(grade_id, attempt_id, evidence_key_json, components_json, state) VALUES ('g1','a1','{}','{}','draft')"
        )
        self.conn.execute("INSERT INTO idempotency(scope, request_id, body_sha, response_json) VALUES ('a1','r1','b','{}')")
        self.conn.execute("UPDATE exam_versions SET approved_by='p1', approved_at_utc=?", (t,))
        for sql, params in (
            ("INSERT OR REPLACE INTO audit_events(event_id, action, server_time_utc) VALUES ('e1','forged',?)", (t,)),
            ("REPLACE INTO audit_events(event_id, action, server_time_utc) VALUES ('e1','forged',?)", (t,)),
            ("INSERT OR REPLACE INTO grades(grade_id, attempt_id, evidence_key_json, components_json, state)"
             " VALUES ('g1','a1','{}','{\"p\":100}','final')", ()),
            ("INSERT OR REPLACE INTO idempotency(scope, request_id, body_sha, response_json) VALUES ('a1','r1','b','{\"x\":1}')", ()),
            ("INSERT OR REPLACE INTO exam_versions(exam_version_id, course_id, manifest_schema, manifest_sha256, manifest_json, selected_card)"
             " VALUES ('ev1','c1','n1.manifest/v1','forged','{}','C2')", ()),
            ("INSERT INTO audit_events(event_id, action, server_time_utc) VALUES ('e1','forged',?)"
             " ON CONFLICT(event_id) DO UPDATE SET action=excluded.action", (t,)),
            ("INSERT INTO grades(grade_id, attempt_id, evidence_key_json, components_json, state)"
             " VALUES ('g1','a1','{}','{}','final') ON CONFLICT(grade_id) DO UPDATE SET state=excluded.state", ()),
        ):
            with self.assertRaises(sqlite3.IntegrityError, msg=sql):
                self.conn.execute(sql, params)
        self.assertEqual(self.conn.execute("SELECT action FROM audit_events").fetchone()[0], "a")
        self.assertEqual(self.conn.execute("SELECT state FROM grades").fetchone()[0], "draft")
        self.assertEqual(self.conn.execute("SELECT manifest_sha256 FROM exam_versions").fetchone()[0], "x")

    def _insert_run(self, conn, run_id, purpose, phase):
        conn.execute(
            "INSERT INTO runs(run_id, exam_version_id, attempt_id, purpose, phase, status, result_json)"
            " VALUES (?, 'ev1', 'a1', ?, ?, 'ok', '{}')",
            (run_id, purpose, phase),
        )

    def test_runs_purpose_and_phase(self):
        """runs の purpose は 5 種類で必須、phase は P1・P2・null（interfaces §9.6）。"""
        from n1.contracts import RUN_PHASES, RUN_PURPOSES

        seed(self.conn)
        for i, purpose in enumerate(RUN_PURPOSES):
            self._insert_run(self.conn, f"r{i}", purpose, RUN_PHASES[i % 2] if i < 4 else None)
        for run_id, purpose, phase in (("x1", None, "P1"), ("x2", "contract", "P1"), ("x3", "p1_contract", "P3")):
            with self.assertRaises(sqlite3.IntegrityError, msg=(purpose, phase)):
                self._insert_run(self.conn, run_id, purpose, phase)
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("UPDATE runs SET purpose='mutation' WHERE run_id='r0'")
        self.assertIsNotNone(
            self.conn.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='runs_snapshot_purpose'").fetchone()
        )


class MigrationTest(TempDirTest):
    """purpose・phase がない旧スキーマ（integration c8b51b2 の schema.sql）の DB を開く。"""

    OLD_COMMIT = "c8b51b2"

    def make_old_db(self, path):
        import subprocess

        from helpers import REPO

        old_sql = subprocess.run(
            ["git", "-C", str(REPO), "show", f"{self.OLD_COMMIT}:src/n1/core/schema.sql"],
            check=True, capture_output=True, text=True,
        ).stdout
        self.assertNotIn("purpose", old_sql)
        conn = sqlite3.connect(str(path), isolation_level=None)
        conn.executescript(old_sql)
        db._install_append_only_triggers(conn)
        seed(conn)
        return conn

    def test_empty_old_runs_gets_new_columns_and_keeps_other_data(self):
        path = self.tmp / "old.sqlite3"
        self.make_old_db(path).close()
        conn = db.connect(path)
        self.addCleanup(conn.close)
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(runs)")}
        self.assertLessEqual({"purpose", "phase"}, cols)
        self.assertIsNotNone(conn.execute("SELECT 1 FROM users WHERE user_id='s1'").fetchone())
        self.assertIsNotNone(conn.execute("SELECT 1 FROM attempts WHERE attempt_id='a1'").fetchone())
        # 作り直した runs にも CHECK と追記のみのトリガが効く
        conn.execute(
            "INSERT INTO runs(run_id, exam_version_id, attempt_id, purpose, phase, status, result_json)"
            " VALUES ('r1','ev1','a1','p1_contract','P1','ok','{}')"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO runs(run_id, exam_version_id, purpose, status, result_json) VALUES ('r2','ev1','bad','ok','{}')"
            )
        for sql in ("UPDATE runs SET status='infra_error'", "DELETE FROM runs"):
            with self.assertRaises(sqlite3.IntegrityError, msg=sql):
                conn.execute(sql)
        # 2 回目以降の接続では何もしない（行を消さない）
        db.connect(path).close()
        self.assertEqual(conn.execute("SELECT count(*) FROM runs").fetchone()[0], 1)

    def test_old_runs_with_rows_is_not_guessed(self):
        path = self.tmp / "old.sqlite3"
        old = self.make_old_db(path)
        old.execute("INSERT INTO runs(run_id, exam_version_id, status, result_json) VALUES ('r1','ev1','ok','{}')")
        old.close()
        with self.assertRaises(db.MigrationError):
            db.connect(path)
        check = sqlite3.connect(str(path))
        self.addCleanup(check.close)
        cols = {r[1] for r in check.execute("PRAGMA table_info(runs)")}
        self.assertNotIn("purpose", cols)  # 失敗したら旧スキーマのまま残す
        self.assertEqual(check.execute("SELECT count(*) FROM runs").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
