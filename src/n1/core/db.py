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
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\'"
        )
    ]
    for table in tables:
        if table in _CUSTOM_GUARD:
            continue
        if table.lower() in mutable:  # schema.d の `-- n1:mutable` 指定の表。追記のみの制限を付けない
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


# `-- n1:mutable` を許す表（interfaces §9.14）。ここにない表の指定は拒否する。
MUTABLE_ALLOWED = frozenset({"booking_slots", "booking_reservations"})

_DIRECTIVE = re.compile(r"^\s*n1:mutable\s+(\S+)\s*$")


def _split_sql(sql: str, where: str = "SQL") -> tuple[list[str], list[str]]:
    """SQL を文に分け、`-- n1:mutable <表>` の指定を集める。

    文字列（' " `）・[識別子]・コメントを区別する。コメントは空白 1 つに置き換え、
    文字列の中身は変えない。閉じていない引用符・コメントは SchemaDError にする。
    """
    stmts: list[str] = []
    directives: list[str] = []
    buf: list[str] = []
    n = len(sql)
    i = 0
    line_start = 0

    def flush() -> None:
        st = "".join(buf).strip()
        buf.clear()
        if st:
            stmts.append(st)

    while i < n:
        c = sql[i]
        if c in "'\"`":
            j = i + 1
            while True:
                j = sql.find(c, j)
                if j < 0:
                    raise SchemaDError(f"{where}: 閉じていない引用符 {c}")
                if j + 1 < n and sql[j + 1] == c:  # 二重にした引用符は文字として続く
                    j += 2
                    continue
                break
            buf.append(sql[i : j + 1])
            i = j + 1
        elif c == "[":
            j = sql.find("]", i)
            if j < 0:
                raise SchemaDError(f"{where}: 閉じていない [")
            buf.append(sql[i : j + 1])
            i = j + 1
        elif sql.startswith("--", i):
            j = sql.find("\n", i)
            j = n if j < 0 else j
            m = _DIRECTIVE.match(sql[i + 2 : j])
            if m and sql[line_start:i].strip() == "":
                directives.append(m.group(1))
            buf.append(" ")
            i = j
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            if j < 0:
                raise SchemaDError(f"{where}: 閉じていない /* コメント")
            buf.append(" ")
            i = j + 2
        elif c == ";":
            flush()
            i += 1
        else:
            if c == "\n":
                line_start = i + 1
            buf.append(c)
            i += 1
    flush()
    return stmts, directives


def _statements(sql: str) -> list[str]:
    """SQL を文に分ける（コメントは落とす。文字列・引用符の中では分けない）。"""
    return _split_sql(sql)[0]


def schema_d_files(directory: Path | None = None) -> list[Path]:
    d = SCHEMA_D_DIR if directory is None else directory
    return sorted(d.glob("*.sql"), key=lambda p: p.name) if d.is_dir() else []


_CREATE_TABLE_NAME = re.compile(
    r"^CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"
    r"(?:\"([^\"]+)\"|`([^`]+)`|\[([^\]]+)\]|(\w+))\s*\(",
    re.IGNORECASE,
)


def _table_name(stmt: str) -> str | None:
    m = _CREATE_TABLE_NAME.match(stmt)
    if not m:
        return None
    return next(g for g in m.groups() if g is not None).lower()


def _apply_schema_d(
    conn: sqlite3.Connection, directory: Path | None = None
) -> frozenset[str]:
    """schema.d/*.sql を名前の順に適用する。CREATE TABLE/INDEX IF NOT EXISTS 以外の文は止める。

    先にすべてのファイルを文単位で検査し、通ってから 1 つの取引で適用する。禁止の文があれば何も適用しない。
    表名は schema.sql の表と、ほかの schema.d の表とぶつかってはならない。
    `-- n1:mutable <表>` は MUTABLE_ALLOWED の表で、同じファイルで作る表だけを指せる。指された表の集合を返す。
    """
    reserved = {
        name
        for st in _statements(SCHEMA_PATH.read_text(encoding="utf-8"))
        if (name := _table_name(st))
    }
    owner: dict[str, str] = {}
    plan: list[list[str]] = []
    mutable: set[str] = set()
    for f in schema_d_files(directory):
        stmts, directives = _split_sql(f.read_text(encoding="utf-8"), f.name)
        own: set[str] = set()
        for st in stmts:
            if not _ALLOWED_SCHEMA_D.match(st):
                head = " ".join(st.split())[:60]
                raise SchemaDError(
                    f"{f.name}: 使えるのは CREATE TABLE / INDEX / UNIQUE INDEX の IF NOT EXISTS だけ（見つかった文: {head}）"
                )
            if re.match(r"^CREATE\s+TABLE\b", st, re.IGNORECASE):
                name = _table_name(st)
                if name is None:
                    raise SchemaDError(f"{f.name}: 表名を読み取れない CREATE TABLE")
                if name.startswith("sqlite_"):
                    raise SchemaDError(f"{f.name}: sqlite_ で始まる表名は使えない（{name}）")
                if name in reserved:
                    raise SchemaDError(f"{f.name}: schema.sql の表は再定義できない（{name}）")
                if name in owner:
                    raise SchemaDError(f"{f.name}: 表 {name} は {owner[name]} でも作っている")
                owner[name] = f.name
                own.add(name)
        for name in directives:
            name = name.lower()
            if name not in MUTABLE_ALLOWED:
                raise SchemaDError(f"{f.name}: n1:mutable を許していない表（{name}）")
            if name not in own:
                raise SchemaDError(
                    f"{f.name}: n1:mutable で指せるのは同じファイルで作る表だけ（{name}）"
                )
            mutable.add(name)
        plan.append(stmts)
    started = not conn.in_transaction
    if started:
        conn.execute("BEGIN IMMEDIATE")
    try:
        for stmts in plan:
            for st in stmts:
                conn.execute(st)
    except BaseException:
        if started:
            conn.execute("ROLLBACK")
        raise
    if started:
        conn.execute("COMMIT")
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
    conn.execute("BEGIN IMMEDIATE")  # 表とトリガを1つの取引で。途中で止まれば何も残らない
    try:
        mutable = _apply_schema_d(conn)
        _install_append_only_triggers(conn, mutable)
    except BaseException:
        conn.execute("ROLLBACK")
        conn.close()
        raise
    conn.execute("COMMIT")
    if conn.execute("PRAGMA recursive_triggers").fetchone()[0] != 1:
        conn.close()
        raise RuntimeError("PRAGMA recursive_triggers を有効にできない")
    return conn
