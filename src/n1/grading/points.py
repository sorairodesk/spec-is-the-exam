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
    row = _latest(conn, exam_version_id)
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
    current = current_points(conn, exam_version_id, rubric)
    row = _latest(conn, exam_version_id) if rubric.has_items else None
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
        "versions": version_count(conn, exam_version_id),
    }


def save_points(
    conn: sqlite3.Connection,
    exam_version_id: str,
    body: Any,
    *,
    actor_id: str,
    expected_count: int,
    resolver: Resolver | None = None,
) -> dict:
    """配点を保存する。教授だけ。合計が 100 でなければ 422、公開後・v1・保存の数の食い違いは 409。"""

    ev = get_exam_version(conn, exam_version_id)
    if not attempts.is_course_professor(conn, ev.course_id, actor_id):
        raise Forbidden("配点を変えられるのはコースの教授だけ")
    rubric = rubric_mod.load(ev.manifest, resolver)
    points = rubric_mod.validate_points(rubric, body)  # v1 は 409、形・合計の違いは 422
    if conn.in_transaction:
        raise RuntimeError("save_points は取引の外から呼ぶ")
    conn.execute("BEGIN IMMEDIATE")
    try:
        # 公開前かどうかと追記を同じ取引で確かめる（確かめたあとに attempt が進むのを防ぐ）
        if is_published(conn, exam_version_id):
            raise StateConflict("公開後（FROZEN 以降の attempt がある）は配点を変えられない")
        count = version_count(conn, exam_version_id)
        if count != expected_count:
            raise StateConflict(f"配点の保存数が一致しない（現在 {count}）")
        conn.execute(
            "INSERT INTO exam_points(exam_version_id, seq, points_json, updated_by, updated_at) VALUES (?,?,?,?,?)",
            (exam_version_id, count + 1, json.dumps(points, sort_keys=True), actor_id, utc_now()),
        )
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return points_view(conn, exam_version_id, resolver)
