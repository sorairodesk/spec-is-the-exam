import sqlite3
from pathlib import Path
from unittest import mock

from n1.core import db

from helpers import TempDirTest


def _write(d: Path, name: str, sql: str) -> None:
    d.mkdir(exist_ok=True)
    (d / name).write_text(sql, encoding="utf-8")


def _tables(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


class SchemaDTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.sd = self.tmp / "schema.d"
        p = mock.patch.object(db, "SCHEMA_D_DIR", self.sd)
        p.start()
        self.addCleanup(p.stop)

    def test_shipped_files_pass_the_check(self):
        # 出荷する schema.d のファイルは、許可した文（CREATE ... IF NOT EXISTS）だけで、検査に通る。
        real = Path(db.__file__).with_name("schema.d")
        self.assertTrue(real.is_dir())
        for f in db.schema_d_files(real):
            for st in db._statements(f.read_text(encoding="utf-8")):
                self.assertRegex(st, db._ALLOWED_SCHEMA_D, f.name)
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.executescript(Path(db.__file__).with_name("schema.sql").read_text(encoding="utf-8"))
        db._apply_schema_d(conn, real)

    def test_applied_in_name_order(self):
        # 020 は 010 の表を参照する。順番が逆なら外部キーの表がなくても作れるが、索引は表が先に要る。
        _write(self.sd, "020-b.sql", "CREATE INDEX IF NOT EXISTS ix_a_v ON feat_a(v);")
        _write(self.sd, "010-a.sql", "CREATE TABLE IF NOT EXISTS feat_a(id INTEGER PRIMARY KEY, v TEXT);")
        conn = db.connect(self.tmp / "x.db")
        self.addCleanup(conn.close)
        self.assertIn("feat_a", _tables(conn))
        self.assertEqual(
            [f.name for f in db.schema_d_files()], ["010-a.sql", "020-b.sql"]
        )

    def test_reopen_is_idempotent(self):
        _write(
            self.sd,
            "010-a.sql",
            "-- コメント; セミコロン入り\nCREATE TABLE IF NOT EXISTS feat_a(id INTEGER PRIMARY KEY, v TEXT DEFAULT 'a;b');\n"
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_a ON feat_a(v);\n",
        )
        path = self.tmp / "x.db"
        db.connect(path).close()
        conn = db.connect(path)
        self.addCleanup(conn.close)
        before = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        conn.close()
        conn = db.connect(path)
        after = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        self.assertEqual([tuple(r) for r in before], [tuple(r) for r in after])
        self.assertIn("feat_a", _tables(conn))

    def test_forbidden_statements_stop_startup(self):
        cases = {
            "alter": "ALTER TABLE users ADD COLUMN x TEXT;",
            "drop": "DROP TABLE users;",
            "insert": "INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('z','z','student','demo');",
            "create_plain": "CREATE TABLE feat_a(id INTEGER);",
            "trigger": "CREATE TRIGGER IF NOT EXISTS t BEFORE INSERT ON users BEGIN SELECT 1; END;",
            "mixed": "CREATE TABLE IF NOT EXISTS feat_a(id INTEGER);\nDROP TABLE feat_a;",
        }
        for name, sql in cases.items():
            with self.subTest(name):
                _write(self.sd, "010-bad.sql", sql)
                path = self.tmp / f"{name}.db"
                with self.assertRaises(db.SchemaDError) as cm:
                    db.connect(path)
                self.assertIn("010-bad.sql", str(cm.exception))
        # 検査は適用の前。mixed でも feat_a は作られていない。
        conn = sqlite3.connect(self.tmp / "mixed.db")
        self.addCleanup(conn.close)
        self.assertNotIn("feat_a", _tables(conn))

    def test_old_db_without_schema_d_still_opens(self):
        path = self.tmp / "old.db"
        db.connect(path).close()  # schema.d がない時代の DB（schema.sql だけ）
        base = None
        conn = sqlite3.connect(path)
        base = {r[0]: r[1] for r in conn.execute("SELECT name, sql FROM sqlite_master WHERE type='table'")}
        conn.close()
        _write(self.sd, "010-a.sql", "CREATE TABLE IF NOT EXISTS feat_a(id INTEGER PRIMARY KEY);")
        conn = db.connect(path)
        self.addCleanup(conn.close)
        self.assertIn("feat_a", _tables(conn))
        for name, sql in base.items():  # 既存の表は変わらない
            row = conn.execute("SELECT sql FROM sqlite_master WHERE name=?", (name,)).fetchone()
            self.assertEqual(row[0], sql)

    def test_missing_dir_is_fine(self):
        conn = db.connect(self.tmp / "x.db")  # self.sd は作っていない
        self.addCleanup(conn.close)
        self.assertIn("users", _tables(conn))


class MutableTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.sd = self.tmp / "schema.d"
        p = mock.patch.object(db, "SCHEMA_D_DIR", self.sd)
        p.start()
        self.addCleanup(p.stop)

    def test_mutable_table_can_update_delete_others_cannot(self):
        _write(
            self.sd,
            "010-a.sql",
            "-- n1:mutable feat_m\n"
            "CREATE TABLE IF NOT EXISTS feat_m(id INTEGER PRIMARY KEY, v TEXT);\n"
            "CREATE TABLE IF NOT EXISTS feat_a(id INTEGER PRIMARY KEY, v TEXT);\n",
        )
        path = self.tmp / "x.db"
        for _ in range(2):  # 開き直しても同じ
            conn = db.connect(path)
            self.addCleanup(conn.close)
            conn.execute("INSERT OR IGNORE INTO feat_m(id, v) VALUES (1, 'a')")
            conn.execute("INSERT OR IGNORE INTO feat_a(id, v) VALUES (1, 'a')")
            conn.execute("UPDATE feat_m SET v='b' WHERE id=1")
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute("UPDATE feat_a SET v='b' WHERE id=1")
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute("DELETE FROM feat_a WHERE id=1")
            conn.execute("DELETE FROM feat_m WHERE id=1")
            conn.close()

    def test_mutable_pointing_elsewhere_stops(self):
        _write(self.sd, "010-a.sql", "CREATE TABLE IF NOT EXISTS feat_a(id INTEGER);")
        cases = {
            "schema_sql": ("020-b.sql", "-- n1:mutable users\nCREATE TABLE IF NOT EXISTS feat_b(id INTEGER);"),
            "other_file": ("020-b.sql", "-- n1:mutable feat_a\nCREATE TABLE IF NOT EXISTS feat_b(id INTEGER);"),
            "missing": ("020-b.sql", "-- n1:mutable nothing\nCREATE TABLE IF NOT EXISTS feat_b(id INTEGER);"),
        }
        for name, (fn, sql) in cases.items():
            with self.subTest(name):
                _write(self.sd, fn, sql)
                with self.assertRaises(db.SchemaDError):
                    db.connect(self.tmp / f"{name}.db")
