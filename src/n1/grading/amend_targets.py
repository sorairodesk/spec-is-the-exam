"""RubricAmendment の再計算の対象と進み具合（amend.py と grade.py が共有する。grade には依存しない）。

    frozen_targets(conn, amendment_id) -> list[dict]      承認時に固定した対象（答案 ID 順）
    pending_amendments(conn, attempt_id) -> list[str]     その答案を対象に含み、再計算が済んでいない承認済みの改訂
"""

from __future__ import annotations

import json
import sqlite3


def amend_scope(exam_version_id: str) -> str:
    return f"amend:{exam_version_id}"


def recalc_scope(amendment_id: str) -> str:
    """attempt_id + amendment_id の冪等：この scope に request_id=attempt_id で1行。"""
    return f"amend_recalc:{amendment_id}"


def frozen_targets(conn: sqlite3.Connection, amendment_id: str) -> list[dict]:
    """承認時に固定した再計算の対象（答案 ID 順）。承認後に予測を出した答案は含まない。"""
    rows = conn.execute("SELECT * FROM rubric_amendment_targets WHERE amendment_id=? ORDER BY attempt_id",
                        (amendment_id,)).fetchall()
    if not rows:
        return _targets_from_approval(conn, amendment_id)
    return [{"attempt_id": r["attempt_id"], "state": r["state"], "m5_old": json.loads(r["m5_old_json"]),
             "m5_new": json.loads(r["m5_new_json"]), "changed": bool(r["changed"])} for r in rows]


def _targets_from_approval(conn: sqlite3.Connection, amendment_id: str) -> list[dict]:
    """対象の行がない以前の改訂：承認の応答（idempotency に残る計画）の対象を使う。行は書き足さない。"""
    row = conn.execute("SELECT exam_version_id FROM rubric_amendments WHERE amendment_id=?", (amendment_id,)).fetchone()
    if row is None:
        return []
    for r in conn.execute("SELECT response_json FROM idempotency WHERE scope=?",
                          (amend_scope(row["exam_version_id"]),)).fetchall():
        response = json.loads(r["response_json"]).get("response") or {}
        if (response.get("amendment") or {}).get("amendment_id") == amendment_id:
            targets = (response.get("plan") or {}).get("targets") or []
            return sorted(({"attempt_id": t["attempt_id"], "state": t["state"], "m5_old": t["m5_old"],
                            "m5_new": t["m5_new"], "changed": bool(t["changed"])} for t in targets),
                          key=lambda t: t["attempt_id"])
    return []


def pending_amendments(conn: sqlite3.Connection, attempt_id: str) -> list[str]:
    """その答案を対象に含む承認済みの改訂のうち、この答案の再計算が済んでいないもの（記録順）。

    済みの印は、答案単位の冪等の行（recalc_scope、request_id=attempt_id）。
    """
    row = conn.execute("SELECT exam_version_id FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
    if row is None:
        return []
    out = []
    for a in conn.execute("SELECT amendment_id FROM rubric_amendments WHERE exam_version_id=? ORDER BY rowid",
                          (row["exam_version_id"],)).fetchall():
        amendment_id = a["amendment_id"]
        if attempt_id not in {t["attempt_id"] for t in frozen_targets(conn, amendment_id)}:
            continue
        done = conn.execute("SELECT 1 FROM idempotency WHERE scope=? AND request_id=?",
                            (recalc_scope(amendment_id), attempt_id)).fetchone()
        if done is None:
            out.append(amendment_id)
    return out
