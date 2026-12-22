"""L5 の書き込みの共通部品：冪等（X-Request-Id）と revision の照合を、1つの取引で行う。

状態を変えない書き込み（口頭・Q4・教員の入力）でも、`attempts.find_replay` と同じ形で `idempotency` に記録する。
scope は Attempt の ID（遷移と同じ）。実行者が違えば 403、操作か本文が違えば 409。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Callable

from n1.contracts import InvalidRequest, RevisionConflict
from n1.core import attempts, canonical


def request_body_sha(obj: object) -> str:
    """本文の正規 JSON の sha256。float などで正規化できなければ 422（500 にしない）。"""
    try:
        return canonical.sha256(obj)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest(f"本文を正規 JSON にできない: {exc}") from exc


def idempotent_write(
    conn: sqlite3.Connection,
    *,
    attempt_id: str,
    request_id: str,
    body_sha: str,
    actor_id: str,
    operation: str,
    expected_revision: int,
    write: Callable[[], dict],
) -> tuple[dict, bool]:
    """(応答, 再送か)。write は取引の中で行を書き、応答の dict を返す。"""
    if conn.in_transaction:
        raise RuntimeError("idempotent_write は取引の外から呼ぶ")
    conn.execute("BEGIN IMMEDIATE")
    try:
        replay = attempts.find_replay(conn, attempt_id, request_id, body_sha, actor_id=actor_id, operation=operation)
        if replay is not None:
            conn.execute("ROLLBACK")
            return replay["response"], True
        att = attempts.get_attempt(conn, attempt_id)
        if att.revision != expected_revision:
            raise RevisionConflict(f"revision が一致しない（現在 {att.revision}）")
        response = write()
        stored = {"response": response, "actor_id": actor_id, "operation": operation}
        conn.execute(
            "INSERT INTO idempotency(scope, request_id, body_sha, response_json) VALUES (?,?,?,?)",
            (attempt_id, request_id, body_sha, json.dumps(stored, ensure_ascii=False)),
        )
        conn.execute("COMMIT")
        return response, False
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
