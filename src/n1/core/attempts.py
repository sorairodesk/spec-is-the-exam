"""Attempt の状態機械・冪等・版管理（設計 §3.2、interfaces.md §7）。

Git の保存が済んだ後に、SQLite の 1 取引で状態・証拠参照（effects）・監査イベント・冪等記録を確定する。
Git だけ成功した孤立物は、この取引が成功するまで証拠にならない。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Iterable, Sequence

from n1.contracts import (
    Attempt,
    AttemptState,
    Forbidden,
    IdempotencyConflict,
    InvalidRequest,
    NotFound,
    RevisionConflict,
    StateConflict,
)
from n1.core import canonical
from n1.core.db import new_id, utc_now

# 状態 -> (次の状態, 実行できる役割)。設計 §3.2 の遷移表。
TRANSITIONS: dict[AttemptState, tuple[AttemptState, str]] = {
    AttemptState.DRAFT: (AttemptState.AUTHORING, "student"),
    AttemptState.AUTHORING: (AttemptState.FROZEN, "student"),
    AttemptState.FROZEN: (AttemptState.CHANGE_OPEN, "professor"),
    AttemptState.CHANGE_OPEN: (AttemptState.REVISING, "student"),
    AttemptState.REVISING: (AttemptState.PREDICTING, "student"),
    AttemptState.PREDICTING: (AttemptState.ORAL_PENDING, "student"),
    AttemptState.ORAL_PENDING: (AttemptState.READY, "professor"),
    AttemptState.READY: (AttemptState.FINAL, "professor"),
}

# effects の 1 要素: (SQL, パラメータ)。同じ取引で実行する。
Effect = tuple[str, Sequence[Any]]


def _row_to_attempt(row: sqlite3.Row) -> Attempt:
    return Attempt(
        attempt_id=row["attempt_id"],
        course_id=row["course_id"],
        exam_version_id=row["exam_version_id"],
        student_id=row["student_id"],
        state=AttemptState(row["state"]),
        revision=row["revision"],
        deadline_utc=row["deadline_utc"],
    )


def attempt_to_dict(att: Attempt) -> dict:
    return {
        "attempt_id": att.attempt_id,
        "course_id": att.course_id,
        "exam_version_id": att.exam_version_id,
        "student_id": att.student_id,
        "state": att.state.value,
        "revision": att.revision,
        "deadline_utc": att.deadline_utc,
    }


def _dict_to_attempt(d: dict) -> Attempt:
    return Attempt(**{**d, "state": AttemptState(d["state"])})


def get_attempt(conn: sqlite3.Connection, attempt_id: str) -> Attempt:
    row = conn.execute("SELECT * FROM attempts WHERE attempt_id = ?", (attempt_id,)).fetchone()
    if row is None:
        raise NotFound("attempt が見つからない")
    return _row_to_attempt(row)


def is_course_professor(conn: sqlite3.Connection, course_id: str, user_id: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM enrollments WHERE course_id=? AND user_id=? AND role='professor'",
        (course_id, user_id),
    ).fetchone() is not None


def can_read(conn: sqlite3.Connection, att: Attempt, user_id: str) -> bool:
    """学生は自分の Attempt、教授は自分のコースの Attempt だけ。"""
    return att.student_id == user_id or is_course_professor(conn, att.course_id, user_id)


def find_replay(conn: sqlite3.Connection, scope: str, request_id: str, body_sha: str) -> dict | None:
    """同じ request_id が記録済みなら保存済みの応答を返す。本文違いは IdempotencyConflict。"""
    row = conn.execute(
        "SELECT body_sha, response_json FROM idempotency WHERE scope=? AND request_id=?",
        (scope, request_id),
    ).fetchone()
    if row is None:
        return None
    if row["body_sha"] != body_sha:
        raise IdempotencyConflict("同じ X-Request-Id で本文が異なる")
    return json.loads(row["response_json"])


def transition(
    conn: sqlite3.Connection,
    attempt_id: str,
    *,
    to_state: AttemptState | str,
    expected_revision: int,
    request_id: str,
    body_sha: str,
    actor_id: str,
    effects: Iterable[Effect] = (),
    response: dict | None = None,
) -> Attempt:
    """状態を 1 つ進める。effects・監査・冪等記録を同じ取引で書く。

    response は冪等の再送で返す追加の応答（任意）。保存したものは find_replay で取り出す。
    """
    if not isinstance(request_id, str) or not request_id:
        raise InvalidRequest("request_id が空")
    if not isinstance(body_sha, str) or not body_sha:
        raise InvalidRequest("body_sha が空")
    if not isinstance(expected_revision, int) or isinstance(expected_revision, bool) or expected_revision < 0:
        raise InvalidRequest("expected_revision が不正")
    try:
        target = AttemptState(to_state)
    except ValueError as exc:
        raise InvalidRequest(f"未知の状態: {to_state!r}") from exc
    if conn.in_transaction:
        raise RuntimeError("transition は取引の外から呼ぶ")

    conn.execute("BEGIN IMMEDIATE")
    try:
        result = _transition_locked(
            conn, attempt_id, target, expected_revision, request_id, body_sha, actor_id, list(effects), response
        )
    except sqlite3.IntegrityError as exc:
        conn.execute("ROLLBACK")
        raise InvalidRequest(f"記録できない行: {exc}") from exc
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
    return result


def _transition_locked(conn, attempt_id, target, expected_revision, request_id, body_sha, actor_id, effects, response):
    att = get_attempt(conn, attempt_id)

    # 認可（非所有は 403）。存在しない・無関係な利用者は冪等の中身を見せない。
    is_owner = att.student_id == actor_id
    is_prof = is_course_professor(conn, att.course_id, actor_id)
    if not (is_owner or is_prof):
        raise Forbidden("この Attempt を操作する権限がない")

    replay = find_replay(conn, attempt_id, request_id, body_sha)
    if replay is not None:
        return _dict_to_attempt(replay["attempt"])

    if att.revision != expected_revision:
        raise RevisionConflict(f"revision が一致しない（現在 {att.revision}）")

    edge = TRANSITIONS.get(att.state)
    if edge is None or edge[0] != target:
        raise StateConflict(f"{att.state.value} から {target.value} へは遷移できない")
    next_state, role = edge
    if (role == "student" and not is_owner) or (role == "professor" and not is_prof):
        raise Forbidden(f"この遷移は{role}だけが実行できる")

    for sql, params in effects:
        conn.execute(sql, tuple(params))

    updated = conn.execute(
        "UPDATE attempts SET state=?, revision=revision+1 WHERE attempt_id=? AND revision=?",
        (next_state.value, attempt_id, expected_revision),
    )
    if updated.rowcount != 1:
        raise RevisionConflict("revision の比較更新に失敗")

    new_att = get_attempt(conn, attempt_id)
    now = utc_now()
    conn.execute(
        "INSERT INTO audit_events(event_id, actor_id, action, target, payload_json, server_time_utc) VALUES (?,?,?,?,?,?)",
        (
            new_id("ev_"),
            actor_id,
            f"attempt.transition:{att.state.value}->{next_state.value}",
            attempt_id,
            canonical.dumps({"request_id": request_id, "revision": new_att.revision}).decode(),
            now,
        ),
    )
    stored = {"attempt": attempt_to_dict(new_att), "response": response}
    conn.execute(
        "INSERT INTO idempotency(scope, request_id, body_sha, response_json) VALUES (?,?,?,?)",
        (attempt_id, request_id, body_sha, json.dumps(stored, ensure_ascii=False)),
    )
    return new_att
