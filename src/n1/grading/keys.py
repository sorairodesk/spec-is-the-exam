"""採点に使う正解鍵（版固定の教員台帳に、承認済みの RubricAmendment を順に重ねたもの）。設計 §3.1・§5。

    prediction_item_id(card) -> str                     "M5:<カード>"
    amendments(conn, exam_version_id, item_id=None) -> list[dict]   承認済みの追記（記録順）
    effective_prediction_keys(conn, exam_version_id, resolver=None) -> dict
    score_m5(conn, attempt_id, resolver=None) -> dict | None

鍵は上書きしない。台帳（manifest の版固定の教材）はそのままで、追記の行を記録順に重ねて今の鍵を作る。
今の鍵の版（key_version）は、最後の追記の amendment_id（追記が無ければ台帳の answer_key_version。
台帳の追補で足したカード（C7）は追補の answer_key_version）。
M5 の点の式は L4 の `score_prediction`（各枠 5 点 × |S∩K| / |S∪K|）をそのまま使う。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from n1.change import prediction as prediction_mod
from n1.change import publication as release_mod
from n1.change.eligibility import ledger_keys
from n1.change.materials import ExamMaterials, Resolver
from n1.contracts import StateConflict
from n1.core import attempts
from n1.core.manifest import get_exam_version
from n1.grading.score import fraction_json

PREDICTION_PREFIX = "M5:"


def prediction_item_id(card: str) -> str:
    return f"{PREDICTION_PREFIX}{card}"


def _row_view(row: sqlite3.Row) -> dict:
    return {
        "amendment_id": row["amendment_id"],
        "exam_version_id": row["exam_version_id"],
        "parent_key_version": row["parent_key_version"],
        "item_id": row["item_id"],
        "old_acceptance": json.loads(row["old_acceptance_json"]),
        "new_acceptance": json.loads(row["new_acceptance_json"]),
        "reason": row["reason"],
        "approved_by": row["approved_by"],
        "approved_at_utc": row["approved_at_utc"],
        "sha256": row["sha256"],
    }


def amendments(conn: sqlite3.Connection, exam_version_id: str, item_id: str | None = None) -> list[dict]:
    """承認済みの追記を記録順に。item_id を渡せばその設問だけ。"""
    sql = "SELECT * FROM rubric_amendments WHERE exam_version_id=?"
    params: tuple[Any, ...] = (exam_version_id,)
    if item_id is not None:
        sql += " AND item_id=?"
        params += (item_id,)
    return [_row_view(r) for r in conn.execute(sql + " ORDER BY rowid", params).fetchall()]


def base_key_version(conn: sqlite3.Connection, exam_version_id: str, resolver: Resolver | None = None) -> str | None:
    ev = get_exam_version(conn, exam_version_id)
    return ExamMaterials(ev.manifest, resolver).key_version(ev.selected_card)


def key_version(conn: sqlite3.Connection, exam_version_id: str, resolver: Resolver | None = None) -> str | None:
    """今の鍵の版。最後の追記の amendment_id、追記が無ければ台帳の answer_key_version。"""
    rows = amendments(conn, exam_version_id)
    return rows[-1]["amendment_id"] if rows else base_key_version(conn, exam_version_id, resolver)


def effective_prediction_keys(conn: sqlite3.Connection, exam_version_id: str, resolver: Resolver | None = None,
                              *, through: str | None = None) -> dict:
    """公開したカードの M5 の今の鍵。変更カードが未公開なら 409。

    through を渡すと、その amendment_id までの追記だけを重ねた鍵になる（再計算は承認した改訂の鍵に固定する）。

    {"card", "item_id", "change_keys", "keep_keys", "options_presented", "amendment_ids"}
    """
    rel = release_mod.get_release(conn, exam_version_id)
    if rel is None:
        raise StateConflict("変更カードが公開されていない")
    ev = get_exam_version(conn, exam_version_id)
    keys = ledger_keys(ExamMaterials(ev.manifest, resolver).ledger(), rel["card"])
    item_id = prediction_item_id(rel["card"])
    applied = []
    found = through is None
    for a in amendments(conn, exam_version_id, item_id):
        keys["change_keys"] = list(a["new_acceptance"]["change_keys"])
        keys["keep_keys"] = list(a["new_acceptance"]["keep_keys"])
        applied.append(a["amendment_id"])
        if a["amendment_id"] == through:
            found = True
            break
    if not found:
        raise StateConflict("指定した追記がこの試験にない")
    return {"card": rel["card"], "item_id": item_id, **keys, "amendment_ids": applied}


def m5_points(prediction: dict, keys: dict) -> dict:
    change, keep = prediction_mod.score_prediction(
        prediction["change_set"], prediction["keep_set"], keys["change_keys"], keys["keep_keys"]
    )
    return {"change": change, "keep": keep, "total": change + keep}


def score_m5(conn: sqlite3.Connection, attempt_id: str, resolver: Resolver | None = None,
             *, through: str | None = None) -> dict | None:
    """固定した予測の M5（Fraction）と、使った追記。予測がなければ None。"""
    pred = prediction_mod.get_prediction(conn, attempt_id)
    if pred is None:
        return None
    att = attempts.get_attempt(conn, attempt_id)
    keys = effective_prediction_keys(conn, att.exam_version_id, resolver, through=through)
    return {**m5_points(pred, keys), "amendment_ids": keys["amendment_ids"]}


def score_m5_json(conn: sqlite3.Connection, attempt_id: str, resolver: Resolver | None = None) -> dict | None:
    """教授向けの予測の採点（GET /attempts/{id}/prediction の m5）。成績と同じ、承認済みの追記を重ねた鍵で採点する。"""
    m5 = score_m5(conn, attempt_id, resolver)
    if m5 is None:
        return None
    return {"change": fraction_json(m5["change"]), "keep": fraction_json(m5["keep"]),
            "total": fraction_json(m5["total"]), "key_amendments": list(m5["amendment_ids"])}
