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
        p = mock.patch.object(db, "MUTABLE_ALLOWED", frozenset({"feat_m"}))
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
            "not_allowed": ("020-b.sql", "-- n1:mutable feat_b\nCREATE TABLE IF NOT EXISTS feat_b(id INTEGER);"),
        }
        for name, (fn, sql) in cases.items():
            with self.subTest(name):
                _write(self.sd, fn, sql)
                with self.assertRaises(db.SchemaDError):
                    db.connect(self.tmp / f"{name}.db")


class ReviewFixTest(TempDirTest):
    """自動レビュー #34・#35（interfaces §9.14）の回帰。"""

    def setUp(self):
        super().setUp()
        self.sd = self.tmp / "schema.d"
        p = mock.patch.object(db, "SCHEMA_D_DIR", self.sd)
        p.start()
        self.addCleanup(p.stop)

    def _fails(self, files: dict[str, str], path: Path | None = None):
        for fn, sql in files.items():
            _write(self.sd, fn, sql)
        path = path or self.tmp / "x.db"
        with self.assertRaises(db.SchemaDError):
            db.connect(path)
        return path

    def test_reserved_table_cannot_be_redefined_or_made_mutable(self):
        # P0：既存表（users）を n1:mutable で指して保護トリガを外せてはならない。
        self._fails({"010-a.sql": "-- n1:mutable users\nCREATE TABLE IF NOT EXISTS users(id INTEGER);"})
        self._fails({"010-a.sql": "CREATE TABLE IF NOT EXISTS users(id INTEGER);"})
        self._fails({"010-a.sql": 'CREATE TABLE IF NOT EXISTS "Users"(id INTEGER);'})

    def test_table_defined_in_two_files_is_rejected(self):
        self._fails(
            {
                "010-a.sql": "CREATE TABLE IF NOT EXISTS feat_a(id INTEGER);",
                "020-b.sql": "CREATE TABLE IF NOT EXISTS feat_a(id INTEGER);",
            }
        )

    def test_arbitrary_mutable_is_rejected_but_booking_is_allowed(self):
        self._fails({"010-a.sql": "-- n1:mutable feat_a\nCREATE TABLE IF NOT EXISTS feat_a(id INTEGER);"})
        (self.sd / "010-a.sql").unlink()
        _write(
            self.sd,
            "010-a.sql",
            "-- n1:mutable booking_slots\nCREATE TABLE IF NOT EXISTS booking_slots(id INTEGER PRIMARY KEY, v TEXT);",
        )
        conn = db.connect(self.tmp / "ok.db")
        self.addCleanup(conn.close)
        conn.execute("INSERT INTO booking_slots(id, v) VALUES (1,'a')")
        conn.execute("UPDATE booking_slots SET v='b'")

    def test_mutable_table_name_case_is_the_same_at_trigger_install(self):
        # 表名の大文字小文字が指定と違っても、mutable の表に追記のみのトリガを付けない。
        _write(
            self.sd,
            "010-a.sql",
            "-- n1:mutable booking_slots\nCREATE TABLE IF NOT EXISTS Booking_Slots(id INTEGER PRIMARY KEY, v TEXT);",
        )
        conn = db.connect(self.tmp / "case.db")
        self.addCleanup(conn.close)
        conn.execute("INSERT INTO Booking_Slots(id, v) VALUES (1,'a')")
        conn.execute("UPDATE Booking_Slots SET v='b'")
        conn.execute("DELETE FROM Booking_Slots")

    def test_readme_example_uses_an_allowed_table(self):
        readme = (Path(db.__file__).parent / "schema.d" / "README.md").read_text(encoding="utf-8")
        import re
        for name in re.findall(r"-- n1:mutable (\w+)", readme):
            self.assertIn(name, db.MUTABLE_ALLOWED)

    def test_shipped_mutable_tables_are_in_allow_list(self):
        conn = db.connect.__globals__["sqlite3"].connect(":memory:")
        self.addCleanup(conn.close)
        conn.executescript(db.SCHEMA_PATH.read_text(encoding="utf-8"))
        real = Path(db.__file__).with_name("schema.d")
        self.assertEqual(db._apply_schema_d(conn, real), db.MUTABLE_ALLOWED)

    def test_sqlite_prefix_lookalike_gets_guard_triggers(self):
        # P1：LIKE の _ は任意の1文字。sqliteX は保護トリガが付かなければならない。
        _write(self.sd, "010-a.sql", "CREATE TABLE IF NOT EXISTS sqliteX(id INTEGER, created_at_utc TEXT);")
        conn = db.connect(self.tmp / "x.db")
        self.addCleanup(conn.close)
        conn.execute("INSERT INTO sqliteX(id) VALUES (1)")
        with self.assertRaises(sqlite3.DatabaseError):
            conn.execute("UPDATE sqliteX SET id=2")
        with self.assertRaises(sqlite3.DatabaseError):
            conn.execute("DELETE FROM sqliteX")

    def test_sqlite_underscore_table_name_is_rejected(self):
        self._fails({"010-a.sql": "CREATE TABLE IF NOT EXISTS sqlite_x(id INTEGER);"})

    def test_same_line_second_statement_is_rejected_and_nothing_applied(self):
        # P1：同じ行の複数文。先行ファイルの表も作られてはならない。
        path = self._fails(
            {
                "010-a.sql": "CREATE TABLE IF NOT EXISTS feat_a(id INTEGER);",
                "020-b.sql": "CREATE TABLE IF NOT EXISTS feat_b(id INTEGER); DROP TABLE users;",
            }
        )
        conn = sqlite3.connect(path)
        self.addCleanup(conn.close)
        self.assertNotIn("feat_a", _tables(conn))
        self.assertNotIn("feat_b", _tables(conn))

    def test_semicolon_after_first_statement_on_one_line(self):
        self._fails({"010-a.sql": "CREATE TABLE IF NOT EXISTS a(id INTEGER); DROP TABLE a;"})

    def test_string_literals_are_kept_intact(self):
        # P1：文字列の中の /* */ や -- をコメントとして落としてはならない。
        _write(
            self.sd,
            "010-a.sql",
            "CREATE TABLE IF NOT EXISTS feat_a(id INTEGER, v TEXT DEFAULT 'a/*x*/b', w TEXT DEFAULT 'a--b', "
            "u TEXT DEFAULT 'it''s;ok', created_at_utc TEXT);",
        )
        conn = db.connect(self.tmp / "x.db")
        self.addCleanup(conn.close)
        conn.execute("INSERT INTO feat_a(id) VALUES (1)")
        row = conn.execute("SELECT v, w, u FROM feat_a").fetchone()
        self.assertEqual(tuple(row), ("a/*x*/b", "a--b", "it's;ok"))

    def test_comments_do_not_hide_statements(self):
        self._fails({"010-a.sql": "CREATE TABLE IF NOT EXISTS a(id INTEGER) /* ; */ ; /* x */ DROP TABLE users"})
        self._fails({"010-a.sql": "CREATE TABLE IF NOT EXISTS a(id INTEGER); -- ok\nDROP TABLE users; -- x"})

    def test_unterminated_quote_or_comment_is_rejected(self):
        self._fails({"010-a.sql": "CREATE TABLE IF NOT EXISTS a(id INTEGER DEFAULT 'x);"})
        self._fails({"010-a.sql": "CREATE TABLE IF NOT EXISTS a(id INTEGER); /* x"})

    def test_mutable_directive_inside_string_or_after_code_is_ignored(self):
        with mock.patch.object(db, "MUTABLE_ALLOWED", frozenset({"feat_a"})):
            _write(
                self.sd,
                "010-a.sql",
                "CREATE TABLE IF NOT EXISTS feat_a(id INTEGER, v TEXT DEFAULT '\n-- n1:mutable feat_a\n');",
            )
            conn = db.connect(self.tmp / "x.db")
            self.addCleanup(conn.close)
            conn.execute("INSERT INTO feat_a(id) VALUES (1)")
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute("UPDATE feat_a SET id=2")

    def test_failed_apply_leaves_db_unchanged_and_reopen_works(self):
        # 実行時エラー（文法の誤り）でも、先に作った表は残らない（1つの取引）。
        _write(self.sd, "010-a.sql", "CREATE TABLE IF NOT EXISTS feat_a(id INTEGER);")
        _write(self.sd, "020-b.sql", "CREATE TABLE IF NOT EXISTS feat_b(id INTEGER REFERENCES;")
        path = self.tmp / "x.db"
        with self.assertRaises(sqlite3.Error):
            db.connect(path)
        conn = sqlite3.connect(path)
        self.addCleanup(conn.close)
        self.assertNotIn("feat_a", _tables(conn))
        (self.sd / "020-b.sql").unlink()
        c2 = db.connect(path)
        self.addCleanup(c2.close)
        self.assertIn("feat_a", _tables(c2))

    def test_existing_db_with_booking_tables_reopens(self):
        path = self.tmp / "real.db"
        db.connect.__globals__["SCHEMA_D_DIR"]  # 実際の schema.d を使う
        with mock.patch.object(db, "SCHEMA_D_DIR", Path(db.__file__).with_name("schema.d")):
            db.connect(path).close()
            conn = db.connect(path)
            self.addCleanup(conn.close)
            names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
            self.assertNotIn("booking_slots_no_update", names)
            self.assertIn("exam_points_no_update", names)
