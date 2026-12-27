"""L5 が読む証拠の束（設計 §6.1）：EvidenceKey、P1・P2 の snapshot、口頭バンク。

EvidenceKey = (course_id, exam_version_id, manifest_sha, attempt_id, p1_snapshot_id, p2_snapshot_id, change_release_id)。
口頭・成績の行は、書いた時点の EvidenceKey を `evidence_key_json` に持ち、読むときに今の EvidenceKey と照合する。
"""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from typing import Any, Mapping

from n1.change import publication as release_mod
from n1.change.materials import Resolver, default_resolver, load_json
from n1.contracts import EvidenceKey, StateConflict
from n1.core import attempts, canonical
from n1.core.manifest import get_exam_version

ORAL_BANK_ITEM = "oral/oral-bank.json"
# カードごとの問題集の追補（元の問題集と、その鍵の版は変えない）
ORAL_ADDENDA = {"C7": "oral/c7.json"}
ORAL_ADDENDUM_SCHEMA = "n1.oral-addendum/v1"
RUBRIC_ITEM = "staff/rubric-internal.json"


def snapshot(conn: sqlite3.Connection, attempt_id: str, phase: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT snapshot_id, attempt_id, phase, spec_sha, code_sha, student_test_sha, parent_snapshot_id"
        " FROM snapshots WHERE attempt_id=? AND phase=?",
        (attempt_id, phase),
    ).fetchone()


def p2_target(conn: sqlite3.Connection, attempt_id: str) -> dict:
    """口頭の対象（P2 凍結の SHA の組）。P2 がなく、または親が同じ Attempt の P1 でなければ 409。"""
    p2 = snapshot(conn, attempt_id, "P2")
    p1 = snapshot(conn, attempt_id, "P1")
    if p2 is None or p1 is None:
        raise StateConflict("P1・P2 の snapshot がそろっていない")
    if p2["parent_snapshot_id"] != p1["snapshot_id"]:
        raise StateConflict("P2 の親が同じ Attempt の P1 ではない")
    if not (p2["spec_sha"] and p2["code_sha"] and p2["student_test_sha"]):
        raise StateConflict("P2 の SHA がそろっていない")
    return {
        "p1_snapshot_id": p1["snapshot_id"],
        "p2_snapshot_id": p2["snapshot_id"],
        "spec_sha": p2["spec_sha"],
        "code_sha": p2["code_sha"],
        "student_test_sha": p2["student_test_sha"],
    }


def evidence_key(conn: sqlite3.Connection, attempt_id: str) -> EvidenceKey:
    """今の EvidenceKey。P1・P2・変更の公開がそろわなければ 409。"""
    att = attempts.get_attempt(conn, attempt_id)
    ev = get_exam_version(conn, att.exam_version_id)
    target = p2_target(conn, attempt_id)
    rel = release_mod.get_release(conn, att.exam_version_id)
    if rel is None:
        raise StateConflict("変更カードが公開されていない")
    return EvidenceKey(
        course_id=att.course_id,
        exam_version_id=att.exam_version_id,
        manifest_sha=ev.manifest_sha256,
        attempt_id=att.attempt_id,
        p1_snapshot_id=target["p1_snapshot_id"],
        p2_snapshot_id=target["p2_snapshot_id"],
        change_release_id=rel["change_release_id"],
    )


def key_dict(key: EvidenceKey) -> dict:
    return dataclasses.asdict(key)


def key_json(key: EvidenceKey) -> str:
    return canonical.dumps(key_dict(key)).decode("utf-8")


def key_matches(stored_json: str | None, key: EvidenceKey) -> bool:
    if not stored_json:
        return False
    try:
        return json.loads(stored_json) == key_dict(key)
    except ValueError:
        return False


def card_of(conn: sqlite3.Connection, attempt_id: str) -> str:
    att = attempts.get_attempt(conn, attempt_id)
    rel = release_mod.get_release(conn, att.exam_version_id)
    if rel is None:
        raise StateConflict("変更カードが公開されていない")
    return rel["card"]


def oral_bank(conn: sqlite3.Connection, attempt_id: str, resolver: Resolver | None) -> dict:
    """マニフェストに封印した口頭バンク（SHA を照合して読む）。

    追補のあるカード（C7）の授業では、追補のカードを重ね、鍵の版も追補の版にする。
    """
    att = attempts.get_attempt(conn, attempt_id)
    ev = get_exam_version(conn, att.exam_version_id)
    resolver = resolver or default_resolver()
    bank = load_json(ev.manifest, ORAL_BANK_ITEM, resolver)
    item_id = ORAL_ADDENDA.get(ev.selected_card)
    if item_id is None:
        return bank
    doc = load_json(ev.manifest, item_id, resolver)
    if (doc.get("oral_schema") != ORAL_ADDENDUM_SCHEMA or set(doc.get("cards") or {}) != {ev.selected_card}
            or not doc.get("answer_key_version") or (doc.get("base") or {}).get("sha256") != canonical.sha256(bank)):
        raise StateConflict(f"口頭バンクの追補が元のバンクと合わない: {item_id}")
    return {**bank, "answer_key_version": doc["answer_key_version"], "cards": {**bank["cards"], **doc["cards"]}}


def oral_card(bank: Mapping[str, Any], card: str) -> dict:
    """カードの条項 ID と、問ごとの質問版 ID の一覧。"""
    entry = (bank.get("cards") or {}).get(card)
    if not isinstance(entry, Mapping):
        raise StateConflict(f"口頭バンクにカード {card} がない")
    return {
        "card": card,
        "clause_id": entry.get("clause_id"),
        "variants": {
            "q1": [v["id"] for v in entry.get("q1_variants", [])],
            "q2": [v["id"] for v in entry.get("q2_variants", [])],
        },
        "texts": {v["id"]: v.get("text") for q in ("q1_variants", "q2_variants") for v in entry.get(q, [])},
        "answer_key_version": bank.get("answer_key_version"),
    }
