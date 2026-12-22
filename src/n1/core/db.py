"""SQLite 接続とスキーマ適用（interfaces.md §6）。"""

from __future__ import annotations

import datetime
import re
import sqlite3
import uuid
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
# 機能ごとの表。schema.sql のあとに、名前の順で適用する（schema.d/README.md）。
SCHEMA_D_DIR = Path(__file__).with_name("schema.d")

_ALLOWED_SCHEMA_D = re.compile(
    r"^CREATE\s+(?:TABLE|INDEX|UNIQUE\s+INDEX)\s+IF\s+NOT\s+EXISTS\s", re.IGNORECASE
)

# スキーマ内で個別のトリガを持つ表。それ以外の全表は追記のみ（UPDATE/DELETE を拒否）。
_CUSTOM_GUARD = {"attempts", "exam_versions", "quizzes"}


def utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def new_id(prefix: str = "") -> str:
    return f"{prefix}{uuid.uuid4().hex}"


def _install_append_only_triggers(conn: sqlite3.Connection, mutable: frozenset[str] = frozenset()) -> None:
    tables = [
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    ]
    for table in tables:
        if table in _CUSTOM_GUARD:
            continue
        if table in mutable:  # schema.d の `-- n1:mutable` 指定の表。追記のみの制限を付けない
            conn.execute(f'DROP TRIGGER IF EXISTS "{table}_no_update"')
            conn.execute(f'DROP TRIGGER IF EXISTS "{table}_no_delete"')
            continue
        conn.execute(
            f'CREATE TRIGGER IF NOT EXISTS "{table}_no_update" BEFORE UPDATE ON "{table}" '
            f"BEGIN SELECT RAISE(ABORT, '{table} は追記のみ（UPDATE 不可）'); END"
        )
        conn.execute(
            f'CREATE TRIGGER IF NOT EXISTS "{table}_no_delete" BEFORE DELETE ON "{table}" '
            f"BEGIN SELECT RAISE(ABORT, '{table} は追記のみ（DELETE 不可）'); END"
        )


class MigrationError(RuntimeError):
    """既存の DB を新しいスキーマへ自動で移せない。"""


def _columns(conn: sqlite3.Connection, table: str) -> set[str] | None:
    rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    return {row[1] for row in rows} if rows else None


def _rebuild_if_empty(conn: sqlite3.Connection, table: str, needed: set[str], why: str) -> None:
    """table に needed の列がない旧スキーマなら、空のときに限り DROP する（このあと schema.sql が作り直す）。

    足す列は NOT NULL で既定値がないか、主キーを変えるため、ALTER TABLE では移せない。
    行があれば値を推測せずに止める。
    """
    cols = _columns(conn, table)
    if cols is None or needed <= cols:
        return
    if conn.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone() is not None:
        missing = "・".join(sorted(needed - cols))
        raise MigrationError(f"{table} に {missing} がなく、行もあるため自動で移せない（{why}）")
    # 空の表の DROP は暗黙の DELETE でもトリガを起こさない。表のトリガも一緒に消え、
    # このあとの schema.sql と _install_append_only_triggers が作り直す。
    conn.execute(f'DROP TABLE "{table}"')


def _rebuild_empty_runs(conn: sqlite3.Connection) -> None:
    """runs の purpose・phase（interfaces §9.6）。旧スキーマでは runs に書く層がなかった。"""
    _rebuild_if_empty(conn, "runs", {"purpose", "phase"}, "interfaces §9.6")


def _rebuild_empty_quiz_scores(conn: sqlite3.Connection) -> None:
    """quiz_scores の seq と主キー (quiz_id, answer_id, seq)。点の訂正を追記で行う。"""
    _rebuild_if_empty(conn, "quiz_scores", {"seq"}, "quiz_scores の訂正は追記")


def _rebuild_empty_quizzes(conn: sqlite3.Connection) -> None:
    """quizzes の problem_json（設計 §5：問題と鍵を別に持つ）。

    quiz_keys・quiz_answers・quiz_scores が quizzes を参照するが、quizzes が空なら
    外部キーにより子の行もないので、親だけを作り直せる。
    """
    _rebuild_if_empty(conn, "quizzes", {"problem_json"}, "設計 §5 の問題本体")


# 既存の DB に、CREATE TABLE IF NOT EXISTS だけでは届かない変更を当てる。どれも冪等。
_MIGRATIONS = (_rebuild_empty_runs, _rebuild_empty_quiz_scores, _rebuild_empty_quizzes)


def _migrate(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")  # 同時に起動したプロセスが二重に移さないよう、確認から取引に入れる
    try:
        for step in _MIGRATIONS:
            step(conn)
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


class SchemaDError(RuntimeError):
    """schema.d のファイルに、許していない文がある。"""


def _statements(sql: str) -> list[str]:
    """SQL を文に分ける（コメントは落とす。文字列中の ; では分けない）。"""
    out: list[str] = []
    buf = ""
    for line in sql.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            out.append(buf)
            buf = ""
    if buf.strip():
        out.append(buf)  # 末尾の ; がない文。検査で判定する
    cleaned = []
    for st in out:
        st = re.sub(r"/\*.*?\*/", " ", st, flags=re.DOTALL)
        st = "\n".join(re.sub(r"--.*$", "", ln) for ln in st.splitlines())
        st = st.strip().rstrip(";").strip()
        if st:
            cleaned.append(st)
    return cleaned


def schema_d_files(directory: Path | None = None) -> list[Path]:
    d = SCHEMA_D_DIR if directory is None else directory
    return sorted(d.glob("*.sql"), key=lambda p: p.name) if d.is_dir() else []


_MUTABLE_LINE = re.compile(r"^[ \t]*--[ \t]*n1:mutable[ \t]+(\S+)[ \t]*$", re.MULTILINE)
_CREATE_TABLE_NAME = re.compile(
    r"^CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+[\"`\[]?(\w+)", re.IGNORECASE
)


def _apply_schema_d(
    conn: sqlite3.Connection, directory: Path | None = None
) -> frozenset[str]:
    """schema.d/*.sql を名前の順に適用する。CREATE TABLE/INDEX IF NOT EXISTS 以外の文は止める。

    先にすべてのファイルを検査してから適用するので、禁止の文があれば何も適用しない。
    `-- n1:mutable <表>` の行は、同じファイルで作る表だけを指せる。指された表の集合を返す。
    """
    plan: list[tuple[Path, list[str]]] = []
    mutable: set[str] = set()
    for f in schema_d_files(directory):
        text = f.read_text(encoding="utf-8")
        stmts = _statements(text)
        own = set()
        for st in stmts:
            m = _CREATE_TABLE_NAME.match(st)
            if m:
                own.add(m.group(1))
        for name in _MUTABLE_LINE.findall(text):
            if name not in own:
                raise SchemaDError(
                    f"{f.name}: n1:mutable で指せるのは同じファイルで作る表だけ（{name}）"
                )
            mutable.add(name)
        for st in stmts:
            if not _ALLOWED_SCHEMA_D.match(st):
                head = " ".join(st.split())[:60]
                raise SchemaDError(
                    f"{f.name}: 使えるのは CREATE TABLE / INDEX / UNIQUE INDEX の IF NOT EXISTS だけ（見つかった文: {head}）"
                )
        plan.append((f, stmts))
    for _f, stmts in plan:
        for st in stmts:
            conn.execute(st)
    return frozenset(mutable)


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
    try:
        _migrate(conn)
    except BaseException:
        conn.close()
        raise
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    try:
        mutable = _apply_schema_d(conn)
    except BaseException:
        conn.close()
        raise
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA recursive_triggers=ON")
    _install_append_only_triggers(conn, mutable)
    if conn.execute("PRAGMA recursive_triggers").fetchone()[0] != 1:
        conn.close()
        raise RuntimeError("PRAGMA recursive_triggers を有効にできない")
    return conn
