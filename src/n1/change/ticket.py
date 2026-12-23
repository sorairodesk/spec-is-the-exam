"""変更票（M1 の転換時の判断ログ）。interfaces §9.10・§9.14、設計 §2.2・§4 M1。

学生は REVISING のあいだ、P2 の凍結の前に、変更票を1件だけ確定する。同じ取引で decisions に phase='P2' の行を書く
（traceability.md と既存の表示はこの行を読む）。自動の採点はしない。

本文
    {"variant": 変更点, "invariant": 維持点, "affected": ["R3", "AC8", ...],
     "options": [{"title": ..., "cost": ...} x3], "recommendation": 1〜3,
     "reason": 学生の決定と理由（R の ID を含む）, "cost": 選んだ案の代償}
空欄と「なし」は M1（n1.specgate.decisions）と同じ規則で 422。parent_p1_sha と change_release_id はサーバーが付ける。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from n1.change import publication as release_mod
from n1.change.materials import ExamMaterials, Resolver
from n1.contracts import AttemptState, Forbidden, InvalidRequest, NotFound, RevisionConflict, StateConflict
from n1.core import attempts, canonical
from n1.core.db import new_id, utc_now
from n1.core.manifest import get_exam_version
from n1.specgate import decisions as m1

OPERATION = "change.ticket"
OPTION_COUNT = 3
MAX_LEN = 4000
_BODY_KEYS = {"variant", "invariant", "affected", "options", "recommendation", "reason", "cost"}
_OPTION_KEYS = {"title", "cost"}


# ---------------------------------------------------------------- 入力の検証

def _is_empty_value(text: str) -> bool:
    """M1 の「なし」と同じ扱いにする値か。"""
    return m1.is_empty_value(text)


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidRequest(f"{name} が空")
    text = canonical.normalize(value).strip()  # 保存と比較で同じ正準化（CRLF → LF）
    if len(text) > MAX_LEN:
        raise InvalidRequest(f"{name} が長すぎる（{MAX_LEN} 文字まで）")
    if _is_empty_value(text):
        raise InvalidRequest(f"{name} は中身のある内容を書く（「なし」は不可）")
    return text


def ledger_ids(ledger: dict) -> set[str]:
    """教員台帳にある R と AC の ID。"""
    out = {r["id"] for r in ledger.get("requirements", [])}
    out |= {a["id"] for a in ledger.get("acceptance_criteria", [])}
    return out


def requirement_ids(ledger: dict) -> set[str]:
    """教員台帳にある R の ID。"""
    return {r["id"] for r in ledger.get("requirements", [])}


def validate(body: Any, known_ids: set[str], known_requirements: set[str] | None = None) -> dict:
    """本文を検証し、正規化した値を返す。不正は InvalidRequest（422）。"""
    if not isinstance(body, dict):
        raise InvalidRequest("本文は JSON オブジェクト")
    extra = sorted(set(body) - _BODY_KEYS)
    if extra:
        raise InvalidRequest(f"未知の項目: {extra}")
    missing = [k for k in sorted(_BODY_KEYS) if k not in body]
    if missing:
        raise InvalidRequest(f"足りない項目: {missing}")
    variant = _text(body["variant"], "variant")
    invariant = _text(body["invariant"], "invariant")

    raw_affected = body["affected"]
    if (not isinstance(raw_affected, list) or not raw_affected
            or any(not isinstance(x, str) or not x.strip() for x in raw_affected)):
        raise InvalidRequest("affected は R/AC の ID の文字列の配列（1件以上）")
    affected = [canonical.normalize(x).strip() for x in raw_affected]
    if len(set(affected)) != len(affected):
        raise InvalidRequest("affected に重複がある")
    unknown = sorted(x for x in affected if x not in known_ids)
    if unknown:
        raise InvalidRequest(f"affected に台帳にない ID: {unknown}")

    raw_options = body["options"]
    if not isinstance(raw_options, list) or len(raw_options) != OPTION_COUNT:
        raise InvalidRequest(f"options はちょうど {OPTION_COUNT} 件")
    options = []
    for i, option in enumerate(raw_options, 1):
        if not isinstance(option, dict) or set(option) != _OPTION_KEYS:
            raise InvalidRequest(f"options[{i}] は title と cost だけを持つオブジェクト")
        options.append({"title": _text(option["title"], f"options[{i}].title"),
                        "cost": _text(option["cost"], f"options[{i}].cost")})
    if len({m1.normalize_text(o["title"]) for o in options}) != OPTION_COUNT:
        raise InvalidRequest("options の title が重複している")

    rec = body["recommendation"]
    if isinstance(rec, bool) or not isinstance(rec, int) or not 1 <= rec <= OPTION_COUNT:
        raise InvalidRequest(f"recommendation は 1〜{OPTION_COUNT} の案の番号")

    reason = _text(body["reason"], "reason")
    refs = m1.requirement_refs(reason)
    if not refs:
        raise InvalidRequest("reason に要件 ID（R1 など）の参照が要る")
    if known_requirements is not None:
        unknown_refs = m1.unknown_requirement_refs(reason, known_requirements)
        if unknown_refs:
            raise InvalidRequest("reason が台帳にない要件を参照している: " + "、".join(unknown_refs))
    cost = _text(body["cost"], "cost")
    return {"variant": variant, "invariant": invariant, "affected": affected, "options": options,
            "recommendation": rec, "reason": reason, "cost": cost, "requirement_refs": refs}


def rejected_alternative(clean: dict) -> str:
    """選ばなかった2案の title をつなげた文（decisions.rejected_alternative）。"""
    rec = clean["recommendation"]
    return "／".join(o["title"] for i, o in enumerate(clean["options"], 1) if i != rec)


# ---------------------------------------------------------------- 読む

def _row_to_dict(row: sqlite3.Row, decision_id: str | None = None) -> dict:
    return {
        "ticket_id": row["ticket_id"],
        "attempt_id": row["attempt_id"],
        "change_release_id": row["change_release_id"],
        "parent_p1_sha": row["parent_p1_sha"],
        "variant": row["variant"],
        "invariant": row["invariant"],
        "affected": json.loads(row["affected_json"]),
        "options": json.loads(row["options_json"]),
        "recommendation": int(row["recommendation"]),
        "reason": row["student_decision"],
        "cost": row["cost"],
        "created_at_utc": row["created_at_utc"],
    }


def get_ticket(conn: sqlite3.Connection, attempt_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM change_tickets WHERE attempt_id=? ORDER BY created_at_utc, ticket_id LIMIT 1", (attempt_id,)
    ).fetchone()
    return _row_to_dict(row) if row else None


def has_ticket(conn: sqlite3.Connection, attempt_id: str) -> bool:
    return conn.execute("SELECT 1 FROM change_tickets WHERE attempt_id=?", (attempt_id,)).fetchone() is not None


# ---------------------------------------------------------------- 書く

def _same_content(existing: dict, clean: dict) -> bool:
    keys = ("variant", "invariant", "affected", "options", "recommendation", "reason", "cost")
    return all(existing[k] == clean[k] for k in keys)


def submit_ticket(
    conn: sqlite3.Connection,
    attempt_id: str,
    actor_id: str,
    body: Any,
    *,
    request_id: str,
    expected_revision: int | None = None,
    resolver: Resolver | None = None,
) -> tuple[dict, bool]:
    """変更票を確定する。(応答, 再送か) を返す。

    本人だけ（403）。REVISING で P2 の凍結の前だけ（409）。1 Attempt に1件で、確定後の別の内容は 409。
    ticket と decisions(P2) を1取引で書く。同じ request_id の再送、または同じ内容の再送は冪等。
    """
    if conn.in_transaction:
        raise RuntimeError("取引の外から呼ぶ")
    att = attempts.get_attempt(conn, attempt_id)
    if att.student_id != actor_id:
        raise Forbidden("変更票を出せるのは本人だけ")
    try:
        body_sha = canonical.sha256(body)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest(str(exc)) from exc

    conn.execute("BEGIN IMMEDIATE")
    try:
        att = attempts.get_attempt(conn, attempt_id)
        replay = attempts.find_replay(conn, attempt_id, request_id, body_sha, actor_id=actor_id, operation=OPERATION)
        if replay is not None:
            conn.execute("ROLLBACK")
            return replay["response"], True
        if att.state != AttemptState.REVISING:
            raise StateConflict(f"変更票を出せる状態ではない（{att.state.value}）")
        if conn.execute("SELECT 1 FROM snapshots WHERE attempt_id=? AND phase='P2'", (attempt_id,)).fetchone():
            raise StateConflict("P2 は凍結済みなので変更票は出せない")
        if expected_revision is not None and att.revision != expected_revision:
            raise RevisionConflict(f"revision が一致しない（現在 {att.revision}）")

        ev = get_exam_version(conn, att.exam_version_id)
        ledger = ExamMaterials(ev.manifest, resolver).ledger()
        clean = validate(body, ledger_ids(ledger), requirement_ids(ledger))

        existing = get_ticket(conn, attempt_id)
        if existing is not None:
            if not _same_content(existing, clean):
                raise StateConflict("変更票は確定済み（別の内容には変えられない）")
            decision_id = _ticket_decision_id(conn, attempt_id, existing["ticket_id"])
            response = {**existing, "decision_id": decision_id, "revision": att.revision}
            _store_idempotency(conn, attempt_id, request_id, body_sha, actor_id, response)
            conn.execute("COMMIT")
            return response, True

        rel = release_mod.get_release(conn, att.exam_version_id)
        binding = release_mod.binding(conn, attempt_id)
        if rel is None or binding is None:
            raise StateConflict("変更カードの公開と束縛の記録がない")
        ticket_id, decision_id, now = new_id("tk_"), new_id("d_"), utc_now()
        conn.execute(
            "INSERT INTO change_tickets(ticket_id, attempt_id, change_release_id, parent_p1_sha, variant, invariant,"
            " affected_json, options_json, recommendation, cost, student_decision, created_at_utc)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (ticket_id, attempt_id, rel["change_release_id"], binding["p1_git_ref"], clean["variant"],
             clean["invariant"], canonical.dumps(clean["affected"]).decode(),
             canonical.dumps(clean["options"]).decode(), str(clean["recommendation"]), clean["cost"],
             clean["reason"], now),
        )
        conn.execute(
            "INSERT INTO decisions(decision_id, attempt_id, phase, reason, requirement_refs, rejected_alternative,"
            " cost, server_time_utc) VALUES (?,?,?,?,?,?,?,?)",
            (decision_id, attempt_id, "P2", clean["reason"], canonical.dumps(clean["requirement_refs"]).decode(),
             rejected_alternative(clean), clean["cost"], now),
        )
        conn.execute(
            "INSERT INTO audit_events(event_id, actor_id, action, target, payload_json, server_time_utc)"
            " VALUES (?,?,?,?,?,?)",
            (new_id("ev_"), actor_id, OPERATION, attempt_id,
             canonical.dumps({"ticket_id": ticket_id, "decision_id": decision_id}).decode(), now),
        )
        response = {**get_ticket_by_id(conn, ticket_id), "decision_id": decision_id, "revision": att.revision}
        _store_idempotency(conn, attempt_id, request_id, body_sha, actor_id, response)
    except sqlite3.IntegrityError as exc:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise InvalidRequest(f"記録できない行: {exc}") from exc
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
    return response, False


def _ticket_decision_id(conn: sqlite3.Connection, attempt_id: str, ticket_id: str) -> str | None:
    """初回に変更票と同じ取引で書いた P2 の判断ログの ID。

    先に別の P2 判断が登録されていても取り違えないよう、初回に audit_events へ残した
    ticket_id と decision_id の対応から引く。
    """
    rows = conn.execute(
        "SELECT payload_json FROM audit_events WHERE action=? AND target=? ORDER BY server_time_utc, event_id",
        (OPERATION, attempt_id)).fetchall()
    for row in rows:
        try:
            payload = json.loads(row["payload_json"])
        except (TypeError, ValueError):
            continue
        if isinstance(payload, dict) and payload.get("ticket_id") == ticket_id:
            return payload.get("decision_id")
    return None


def get_ticket_by_id(conn: sqlite3.Connection, ticket_id: str) -> dict:
    row = conn.execute("SELECT * FROM change_tickets WHERE ticket_id=?", (ticket_id,)).fetchone()
    if row is None:
        raise NotFound("変更票が見つからない")
    return _row_to_dict(row)


def _store_idempotency(conn, attempt_id: str, request_id: str, body_sha: str, actor_id: str, response: dict) -> None:
    stored = {"attempt": None, "response": response, "actor_id": actor_id, "operation": OPERATION}
    conn.execute(
        "INSERT INTO idempotency(scope, request_id, body_sha, response_json) VALUES (?,?,?,?)",
        (attempt_id, request_id, body_sha, json.dumps(stored, ensure_ascii=False)),
    )
