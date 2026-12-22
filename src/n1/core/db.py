"""SQLite 接続とスキーマ適用（interfaces.md §6）。"""

from __future__ import annotations

import datetime
import sqlite3
import uuid
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

# スキーマ内で個別のトリガを持つ表。それ以外の全表は追記のみ（UPDATE/DELETE を拒否）。
_CUSTOM_GUARD = {"attempts", "exam_versions", "quizzes"}


def utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def new_id(prefix: str = "") -> str:
    return f"{prefix}{uuid.uuid4().hex}"


def _install_append_only_triggers(conn: sqlite3.Connection) -> None:
    tables = [
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    ]
    for table in tables:
        if table in _CUSTOM_GUARD:
            continue
        conn.execute(
            f'CREATE TRIGGER IF NOT EXISTS "{table}_no_update" BEFORE UPDATE ON "{table}" '
            f"BEGIN SELECT RAISE(ABORT, '{table} は追記のみ（UPDATE 不可）'); END"
        )
        conn.execute(
            f'CREATE TRIGGER IF NOT EXISTS "{table}_no_delete" BEFORE DELETE ON "{table}" '
            f"BEGIN SELECT RAISE(ABORT, '{table} は追記のみ（DELETE 不可）'); END"
        )


def connect(path: str | Path) -> sqlite3.Connection:
    """WAL・外部キー有効で開き、スキーマを適用する。

    自動コミット（isolation_level=None）。取引は呼び出し側が BEGIN IMMEDIATE で明示する。
    """
    conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    # REPLACE による暗黙の削除でも DELETE トリガを発火させる。OFF のままだと
    # INSERT OR REPLACE で追記専用の行を差し替えられる（自動レビュー PR #3 P1）。
    conn.execute("PRAGMA recursive_triggers=ON")
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA recursive_triggers=ON")
    _install_append_only_triggers(conn)
    if conn.execute("PRAGMA recursive_triggers").fetchone()[0] != 1:
        conn.close()
        raise RuntimeError("PRAGMA recursive_triggers を有効にできない")
    return conn
