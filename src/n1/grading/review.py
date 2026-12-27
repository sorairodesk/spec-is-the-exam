"""教授の確認画面の材料（GET /attempts/{id}/review）。

記述の項目ごとに、学生の答え・保存済みの提案・教授の判定・点を返し、Finalize を押せるかを添える。
提案は参考であって点にならない。点は教授の判定（decision）があるものだけに付く。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from n1.change.materials import Resolver
from n1.contracts import AttemptState
from n1.core import attempts
from n1.grading import claims as claims_mod
from n1.grading import grade as grade_mod
from n1.grading import m8 as m8_mod
from n1.grading import written as written_mod
from n1.grading.score import Pending, score_json

# 画面に出す記述以外の教授の枠（v2 のスライド）
PRESENTATION_FIELDS = {"craft": "p2_presentation.craft", "delivery": "p2_presentation.delivery"}


def _sub_points(grade: dict, sub_key: str):
    for slot in grade["slots"].values():
        if sub_key in slot["sub"]:
            return slot["sub"][sub_key]
    return Pending(f"{sub_key} が見つからない")


def review_view(conn: sqlite3.Connection, attempt_id: str, *, resolver: Resolver | None = None,
                machine_inputs: Any = None,
                claim_check_mode: str = "replay") -> dict:
    att = attempts.get_attempt(conn, attempt_id)
    state = grade_mod.current_grade(conn, attempt_id, resolver=resolver, machine_inputs=machine_inputs)
    rubric = state["rubric"]
    items = []
    for item_id, w in state["written"].items():
        sub = rubric.sub(w["sub_key"])
        earned = _sub_points(state["grade"], w["sub_key"])
        factor = rubric.factors(state["points"])[w["sub_key"]]
        decision = w["decision"]
        items.append({
            "item_id": item_id,
            "sub_key": w["sub_key"],
            "max": score_json(sub.points * factor),
            "answer": w["answer"],
            "proposal": w["proposal"],
            "claim_check": None if claim_check_mode == "off" else claims_mod.latest_check(conn, attempt_id, item_id),
            "decision": decision,
            "points": score_json(earned),
        })
    presentation = {}
    for name, key in PRESENTATION_FIELDS.items():
        if key in rubric.professor_fields():
            value = state["professor_inputs"].get(key)
            presentation[name] = None if value is None else score_json(value * rubric.factors(state["points"])[key])
    missing = grade_mod._missing_for_ready(state)
    # FINAL の可否は grade.finalize と同じ関数で決める（機械点・READY 後の変更・M9 の分類を含む）
    blockers = grade_mod.finalize_blockers(conn, attempt_id, state)
    return {
        "attempt_id": attempt_id,
        "state": att.state.value,
        "rubric_version": rubric.version,
        "items": items,
        "claim_check_mode": claim_check_mode,
        "presentation": presentation,
        "missing": missing,
        "m8": m8_mod.m8_result(conn, attempt_id),
        "can_finalize": not blockers,
        "finalize_blockers": blockers,
    }


def record_presentation(conn: sqlite3.Connection, attempt_id: str, body: Any, *, actor_id: str, request_id: str,
                        expected_revision: int, resolver: Resolver | None = None) -> tuple[dict, bool]:
    """スライドの craft・delivery を教授が選ぶ（p2_presentation.* の枠に写す）。v1 では 409。"""
    from n1.contracts import InvalidRequest, StateConflict

    att = attempts.get_attempt(conn, attempt_id)
    rubric = grade_mod._rubric_of(conn, att.exam_version_id, resolver)[1]
    if not rubric.has_items:
        raise StateConflict("この試験の rubric にスライドの採点はない")
    if not isinstance(body, dict) or not body or set(body) - set(PRESENTATION_FIELDS):
        raise InvalidRequest("本文は {craft, delivery} のうち採点する項目")
    mapped = {PRESENTATION_FIELDS[k]: v for k, v in body.items()}
    return grade_mod.record_professor_inputs(
        conn, attempt_id, mapped, actor_id=actor_id, request_id=request_id,
        expected_revision=expected_revision, resolver=resolver,
    )
