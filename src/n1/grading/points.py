"""試験ごとの配点（interfaces §9.9、表 exam_points）。

- 行がなければ rubric v2 の既定。v1 の試験は配点を持たず、保存もできない（409）。
- 保存できるのは、合計がちょうど 100 で、その ExamVersion の attempt が1つも FROZEN 以降に進んでいないとき
  （「公開前」）。それ以外は 409（合計は 422）。
- 全表は追記のみ（UPDATE・DELETE を拒否する）なので、保存は行の追記（`seq` が最大の行が今の配点）。
  interfaces の列（exam_version_id 主キー）に `seq` を足し、主キーを (exam_version_id, seq) にした。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Mapping

from n1.change.materials import Resolver
from n1.contracts import Forbidden, StateConflict
from n1.core import attempts, canonical
from n1.core.db import utc_now
from n1.core.manifest import get_exam_version
from n1.grading import rubric as rubric_mod
from n1.grading._store import request_body_sha

OPERATION = "points.save"

# attempt がこの状態にいる間は「公開前」（FROZEN より前）
PRE_PUBLICATION_STATES = ("DRAFT", "AUTHORING")


def _latest(conn: sqlite3.Connection, exam_version_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM exam_points WHERE exam_version_id=? ORDER BY seq DESC LIMIT 1", (exam_version_id,)
    ).fetchone()


def version_count(conn: sqlite3.Connection, exam_version_id: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM exam_points WHERE exam_version_id=?", (exam_version_id,)).fetchone()[0]


def is_published(conn: sqlite3.Connection, exam_version_id: str) -> bool:
    """その ExamVersion の attempt が1つでも FROZEN 以降に進んでいれば True。"""
    placeholders = ",".join("?" for _ in PRE_PUBLICATION_STATES)
    row = conn.execute(
        f"SELECT 1 FROM attempts WHERE exam_version_id=? AND state NOT IN ({placeholders}) LIMIT 1",
        (exam_version_id, *PRE_PUBLICATION_STATES),
    ).fetchone()
    return row is not None


def current_points(conn: sqlite3.Connection, exam_version_id: str, rubric: rubric_mod.Rubric) -> dict[str, int] | None:
    """今の配点（項目→点）。v1 は None（配点なし）。行がなければ既定。"""
    if not rubric.has_items:
        return None
    return _points_of(_latest(conn, exam_version_id), rubric)


def _points_of(row: sqlite3.Row | None, rubric: rubric_mod.Rubric) -> dict[str, int] | None:
    if not rubric.has_items:
        return None
    if row is None:
        return rubric.default_points()

    stored = json.loads(row["points_json"])
    if set(stored) != set(rubric.items):  # 資産が替わった等。黙って使わない
        raise StateConflict("保存した配点の項目が rubric と一致しない")
    return {name: int(stored[name]) for name in rubric.items}


def points_sha(points: Mapping[str, int]) -> str:
    return canonical.sha256(dict(points))


def points_view(conn: sqlite3.Connection, exam_version_id: str, resolver: Resolver | None = None) -> dict:
    ev = get_exam_version(conn, exam_version_id)
    rubric = rubric_mod.load(ev.manifest, resolver)
    # 配点と版番号は同じ1行から取る（別々に読むと、並行する保存で古い配点に新しい版が付く）
    row = _latest(conn, exam_version_id) if rubric.has_items else None
    return _view(conn, exam_version_id, rubric, row)


def _view(conn: sqlite3.Connection, exam_version_id: str, rubric: rubric_mod.Rubric, row: sqlite3.Row | None) -> dict:
    current = _points_of(row, rubric)
    return {
        "exam_version_id": exam_version_id,
        "rubric_version": rubric.version,
        "editable": rubric.has_items and not is_published(conn, exam_version_id),
        "items": list(rubric.items),
        "default": rubric.default_points() if rubric.has_items else None,
        "points": current,
        "points_sha256": points_sha(current) if current is not None else None,
        "saved": row is not None,
        "updated_by": row["updated_by"] if row else None,
        "updated_at": row["updated_at"] if row else None,
        "versions": row["seq"] if row is not None else 0,
    }


def save_points(conn: sqlite3.Connection, exam_version_id: str, body: Any, **kwargs: Any) -> dict:
    """save_points_replayed の応答だけを返す（再送かどうかが要らない呼び出し側向け）。"""
    return save_points_replayed(conn, exam_version_id, body, **kwargs)[0]


def save_points_replayed(
    conn: sqlite3.Connection,
    exam_version_id: str,
    body: Any,
    *,
    actor_id: str,
    expected_count: int,
    resolver: Resolver | None = None,
    request_id: str | None = None,
) -> tuple[dict, bool]:
    """配点を保存する。(応答, 再送か)。教授だけ。教授だけ。合計が 100 でなければ 422、公開後・v1・保存の数の食い違いは 409。

    request_id（X-Request-Id）を渡すと冪等になる（interfaces §8）。実行者・操作・本文ハッシュ・応答を
    保存と同じ取引で idempotency に書き、再送は版の照合より先に処理して同じ応答を返す。
    """

    ev = get_exam_version(conn, exam_version_id)
    if not attempts.is_course_professor(conn, ev.course_id, actor_id):
        raise Forbidden("配点を変えられるのはコースの教授だけ")
    rubric = rubric_mod.load(ev.manifest, resolver)
    points = rubric_mod.validate_points(rubric, body)  # v1 は 409、形・合計の違いは 422
    scope = f"points:{exam_version_id}"
    # 冪等の判定は、正規化する前の本文で行う（{"points": …} で包んだ本文と、辞書そのままの本文は別の本文）
    body_sha = request_body_sha({"operation": OPERATION, "exam_version_id": exam_version_id, "body": body})
    if conn.in_transaction:
        raise RuntimeError("save_points は取引の外から呼ぶ")
    if request_id is not None:
        replay = attempts.find_replay(conn, scope, request_id, body_sha, actor_id=actor_id, operation=OPERATION)
        if replay is not None:
            return replay["response"], True
    conn.execute("BEGIN IMMEDIATE")
    try:
        if request_id is not None:
            replay = attempts.find_replay(conn, scope, request_id, body_sha, actor_id=actor_id, operation=OPERATION)
            if replay is not None:
                conn.execute("ROLLBACK")
                return replay["response"], True
        # 公開前かどうかと追記を同じ取引で確かめる（確かめたあとに attempt が進むのを防ぐ）
        if is_published(conn, exam_version_id):
            raise StateConflict("公開後（FROZEN 以降の attempt がある）は配点を変えられない")
        latest = _latest(conn, exam_version_id)
        count = latest["seq"] if latest is not None else 0
        if count != expected_count:
            raise StateConflict(f"配点の保存数が一致しない（現在 {count}）")
        conn.execute(
            "INSERT INTO exam_points(exam_version_id, seq, points_json, updated_by, updated_at) VALUES (?,?,?,?,?)",
            (exam_version_id, count + 1, json.dumps(points, sort_keys=True), actor_id, utc_now()),
        )
        view = _view(conn, exam_version_id, rubric, _latest(conn, exam_version_id))
        if request_id is not None:
            stored = {"response": view, "actor_id": actor_id, "operation": OPERATION}
            conn.execute("INSERT INTO idempotency(scope, request_id, body_sha, response_json) VALUES (?,?,?,?)",
                         (scope, request_id, body_sha, json.dumps(stored, ensure_ascii=False)))
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return view, False
