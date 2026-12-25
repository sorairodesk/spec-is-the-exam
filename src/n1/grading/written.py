"""記述の人手の採点（interfaces §9.9、rubric v2 の p1_judgment.stack_rationale・design_intent）。

- 答え：`stack_rationale` は学生が P1 の凍結より前に書く（表 written_answers）。`design_intent` は今の判断ログ
  （P1 の decisions）から作る。
- 提案：`materials/grading/proposals/*.json` の再生だけ。マニフェストの資産（item_id が
  `grading/proposals/` で始まる）から読み、`item_id` と `answer_sha256`（答えの UTF-8 の SHA-256）が
  一致するものだけを出す。なければ「提案なし」。ここは生成も API の呼び出しもしない。
- 判定：教授が right／partly／wrong を選ぶ（表 written_decisions）。**点になるのはこの判定だけ**で、
  提案は点にならない。right＝満点、partly＝半分、wrong＝0。判定がなければ未判定。
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from fractions import Fraction
from typing import Any, Mapping

from n1.change import materials as materials_mod
from n1.change.materials import Resolver
from n1.contracts import AttemptState, Forbidden, InvalidRequest, StateConflict
from n1.core import attempts, canonical
from n1.core.db import utc_now
from n1.core.manifest import get_exam_version
from n1.grading import rubric as rubric_mod
from n1.grading._store import idempotent_write, request_body_sha
from n1.grading.score import Pending, Score

STACK_RATIONALE = "stack_rationale"
DESIGN_INTENT = "design_intent"
WRITTEN_ITEMS = (STACK_RATIONALE, DESIGN_INTENT)
SUB_KEYS = {STACK_RATIONALE: "p1_judgment.stack_rationale", DESIGN_INTENT: "p1_judgment.design_intent"}
CHOICES = {"right": Fraction(1), "partly": Fraction(1, 2), "wrong": Fraction(0)}
PROPOSAL_PREFIX = "grading/proposals/"
ANSWER_MAX_CHARS = 4000
ANSWER_OPERATION = "grading.written_answer"
DECISION_OPERATION = "grading.written_decision"
_SHA_HEX = re.compile(r"[0-9a-f]{64}")
_ANSWER_STATES = (AttemptState.DRAFT, AttemptState.AUTHORING)
_DECISION_FORBIDDEN = (AttemptState.DRAFT, AttemptState.AUTHORING, AttemptState.FINAL)


def text_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- 答え

def design_intent_text(conn: sqlite3.Connection, attempt_id: str) -> str:
    """P1 の判断ログ（decisions）から作る答え（rubric v2 の design_intent_body の規則）。

    P1 の判断を server_time_utc の昇順に並べ、各判断を reason・rejected_alternative・cost の順に、
    前後の空白を除き CRLF・CR を LF に直して LF で連結する（ラベルなし）。判断どうしは空行で連結し、末尾に改行を付けない。
    """
    rows = conn.execute(
        "SELECT reason, rejected_alternative, cost FROM decisions"
        " WHERE attempt_id=? AND phase='P1' ORDER BY server_time_utc, rowid",
        (attempt_id,),
    ).fetchall()
    blocks = []
    for r in rows:
        parts = [(r[name] or "").replace("\r\n", "\n").replace("\r", "\n").strip()
                 for name in ("reason", "rejected_alternative", "cost")]
        blocks.append("\n".join(parts))
    return "\n\n".join(blocks)


def latest_answer(conn: sqlite3.Connection, attempt_id: str, item_id: str) -> dict | None:
    """答え {body, sha256, submitted_at}。なければ None（design_intent は判断ログが空なら None）。"""
    if item_id == DESIGN_INTENT:
        text = design_intent_text(conn, attempt_id)
        return {"body": text, "sha256": text_sha256(text), "submitted_at": None} if text else None
    row = conn.execute(
        "SELECT body, body_sha256, submitted_at FROM written_answers WHERE attempt_id=? AND item_id=?"
        " ORDER BY rowid DESC LIMIT 1",
        (attempt_id, item_id),
    ).fetchone()
    return None if row is None else {"body": row["body"], "sha256": row["body_sha256"], "submitted_at": row["submitted_at"]}


def submit_answer(
    conn: sqlite3.Connection,
    attempt_id: str,
    item_id: str,
    body: Any,
    *,
    actor_id: str,
    request_id: str,
    expected_revision: int,
    resolver: Resolver | None = None,
) -> tuple[dict, bool]:
    """学生が記述を書く（P1 の凍結より前だけ）。(応答, 再送か)。"""
    att = attempts.get_attempt(conn, attempt_id)
    if att.student_id != actor_id:
        raise Forbidden("記述を書けるのは本人だけ")
    if item_id == DESIGN_INTENT:
        raise InvalidRequest("design_intent は判断ログから作る（書く欄はない）")
    if item_id != STACK_RATIONALE:
        raise InvalidRequest(f"item_id は {STACK_RATIONALE}")
    if not isinstance(body, Mapping) or set(body) != {"body"} or not isinstance(body["body"], str):
        raise InvalidRequest("本文は {body: 文字列}")
    text = body["body"].strip()
    if not text or len(text) > ANSWER_MAX_CHARS:
        raise InvalidRequest(f"body は 1〜{ANSWER_MAX_CHARS} 文字")
    body_sha = request_body_sha({"operation": ANSWER_OPERATION, "attempt_id": attempt_id, "item_id": item_id, "body": text})
    replay = attempts.find_replay(conn, attempt_id, request_id, body_sha, actor_id=actor_id, operation=ANSWER_OPERATION)
    if replay is not None:
        return replay["response"], True
    ev = get_exam_version(conn, att.exam_version_id)
    if not rubric_mod.load(ev.manifest, resolver).has_items:
        raise StateConflict("この試験の rubric（v1）に記述の採点はない")
    if att.state not in _ANSWER_STATES:
        raise StateConflict(f"記述を書けるのは P1 の凍結より前だけ（現在 {att.state.value}）")

    def write() -> dict:
        if attempts.get_attempt(conn, attempt_id).state not in _ANSWER_STATES:
            raise StateConflict("記述を書けるのは P1 の凍結より前だけ")
        now = utc_now()
        sha = text_sha256(text)
        conn.execute(
            "INSERT INTO written_answers(attempt_id, item_id, body, body_sha256, submitted_at) VALUES (?,?,?,?,?)",
            (attempt_id, item_id, text, sha, now),
        )
        return {"attempt_id": attempt_id, "item_id": item_id, "body_sha256": sha, "submitted_at": now}

    return idempotent_write(
        conn, attempt_id=attempt_id, request_id=request_id, body_sha=body_sha, actor_id=actor_id,
        operation=ANSWER_OPERATION, expected_revision=expected_revision, write=write,
    )


# ---------------------------------------------------------------- 提案（再生）

def _proposal_docs(manifest: Mapping[str, Any], resolver: Resolver | None):
    resolver = resolver or materials_mod.default_resolver()
    for entry in manifest.get("entries") or []:
        item = entry.get("item_id") if isinstance(entry, Mapping) else None
        if isinstance(item, str) and item.startswith(PROPOSAL_PREFIX) and item.endswith(".json"):
            yield json.loads(materials_mod.read_verified(entry, resolver).decode("utf-8"))


def _proposal_entries(doc: Any) -> list[Mapping]:
    if isinstance(doc, Mapping) and isinstance(doc.get("proposals"), list):
        doc = doc["proposals"]
    if isinstance(doc, Mapping):
        doc = [doc]
    return [d for d in doc if isinstance(d, Mapping)] if isinstance(doc, list) else []


def find_proposal(
    manifest: Mapping[str, Any], item_id: str, answer_sha256: str | None, resolver: Resolver | None = None
) -> dict | None:
    """保存済みの提案。item_id と answer_sha256 が一致するものだけ（なければ None＝提案なし）。"""
    if answer_sha256 is None:
        return None
    for doc in _proposal_docs(manifest, resolver):
        for p in _proposal_entries(doc):
            if p.get("item_id") == item_id and p.get("answer_sha256") == answer_sha256 \
                    and p.get("suggestion") in CHOICES:
                return {k: p.get(k) for k in
                        ("item_id", "answer_sha256", "suggestion", "rationale", "correct_example", "wrong_example", "generated_by")}
    return None


def proposal_sha(proposal: Mapping | None) -> str | None:
    return None if proposal is None else canonical.sha256(dict(proposal))


# ---------------------------------------------------------------- 判定

def latest_decision(conn: sqlite3.Connection, attempt_id: str, item_id: str) -> dict | None:
    row = conn.execute(
        "SELECT choice, actor_id, decided_at, proposal_sha256,"
        " (SELECT c.claim_check_sha256 FROM written_decision_checks c WHERE c.attempt_id=d.attempt_id"
        "  AND c.item_id=d.item_id AND c.decided_at=d.decided_at ORDER BY c.rowid DESC LIMIT 1) AS claim_check_sha256"
        " FROM written_decisions d WHERE attempt_id=? AND item_id=? ORDER BY rowid DESC LIMIT 1",
        (attempt_id, item_id),
    ).fetchone()
    return None if row is None else {k: row[k] for k in
                                     ("choice", "actor_id", "decided_at", "proposal_sha256", "claim_check_sha256")}


def record_decision(
    conn: sqlite3.Connection,
    attempt_id: str,
    item_id: str,
    body: Any,
    *,
    actor_id: str,
    request_id: str,
    expected_revision: int,
    resolver: Resolver | None = None,
) -> tuple[dict, bool]:
    """教授が right／partly／wrong を選ぶ。FINAL の後と P1 の凍結前は 409。(応答, 再送か)。"""
    att = attempts.get_attempt(conn, attempt_id)
    if not attempts.is_course_professor(conn, att.course_id, actor_id):
        raise Forbidden("判定できるのはコースの教授だけ")
    if item_id not in WRITTEN_ITEMS:
        raise InvalidRequest(f"item_id は {', '.join(WRITTEN_ITEMS)} のどれか")
    if not isinstance(body, Mapping) or not {"choice"} <= set(body) <= {"choice", "claim_check_sha256"} \
            or not isinstance(body["choice"], str) or body["choice"] not in CHOICES:
        raise InvalidRequest("本文は {choice: right|partly|wrong}")
    choice = body["choice"]
    check_sha = body.get("claim_check_sha256")
    if "claim_check_sha256" in body and (not isinstance(check_sha, str) or not _SHA_HEX.fullmatch(check_sha)):
        raise InvalidRequest("claim_check_sha256 は64桁の小文字16進")
    keyed = {"operation": DECISION_OPERATION, "attempt_id": attempt_id, "item_id": item_id, "choice": choice}
    if check_sha is not None:
        keyed["claim_check_sha256"] = check_sha
    body_sha = request_body_sha(keyed)
    replay = attempts.find_replay(conn, attempt_id, request_id, body_sha, actor_id=actor_id, operation=DECISION_OPERATION)
    if replay is not None:
        return replay["response"], True
    ev = get_exam_version(conn, att.exam_version_id)
    if not rubric_mod.load(ev.manifest, resolver).has_items:
        raise StateConflict("この試験の rubric（v1）に記述の採点はない")
    if att.state in _DECISION_FORBIDDEN:
        raise StateConflict(f"{att.state.value} では記述を判定しない")
    answer = latest_answer(conn, attempt_id, item_id)
    proposal = find_proposal(ev.manifest, item_id, answer["sha256"] if answer else None, resolver)

    def confirm_check() -> None:
        # 教授が見た判定が、今の判定のままであること（古い判定を見て決めた扱いにしない）
        if check_sha is None:
            return
        from n1.grading import claims as claims_mod  # claims は written を使うので、ここで読む

        seen = claims_mod.latest_check(conn, attempt_id, item_id)
        if seen is None or seen["result_sha256"] != check_sha:
            raise StateConflict("見た AI の判定が今の判定と違う（画面を読み直す）")

    confirm_check()

    def write() -> dict:
        if attempts.get_attempt(conn, attempt_id).state in _DECISION_FORBIDDEN:
            raise StateConflict("この状態では記述を判定しない")
        confirm_check()
        now = utc_now()
        conn.execute(
            "INSERT INTO written_decisions(attempt_id, item_id, choice, actor_id, decided_at, proposal_sha256)"
            " VALUES (?,?,?,?,?,?)",
            (attempt_id, item_id, choice, actor_id, now, proposal_sha(proposal)),
        )
        response = {"attempt_id": attempt_id, "item_id": item_id, "choice": choice, "decided_at": now,
                    "proposal_sha256": proposal_sha(proposal)}
        if check_sha is not None:
            conn.execute(
                "INSERT INTO written_decision_checks(attempt_id, item_id, choice, actor_id, decided_at, claim_check_sha256)"
                " VALUES (?,?,?,?,?,?)",
                (attempt_id, item_id, choice, actor_id, now, check_sha),
            )
            response["claim_check_sha256"] = check_sha
        return response

    return idempotent_write(
        conn, attempt_id=attempt_id, request_id=request_id, body_sha=body_sha, actor_id=actor_id,
        operation=DECISION_OPERATION, expected_revision=expected_revision, write=write,
    )


# ---------------------------------------------------------------- 点

def written_status(
    conn: sqlite3.Connection, attempt_id: str, manifest: Mapping[str, Any], rubric: rubric_mod.Rubric,
    resolver: Resolver | None = None,
) -> dict[str, dict]:
    """項目ごとの {answer, proposal, decision, score}。score は教授の判定だけから決まる（既定の満点の尺度）。"""
    out: dict[str, dict] = {}
    for item_id in WRITTEN_ITEMS:
        sub = rubric.sub(SUB_KEYS[item_id])
        if sub is None:
            continue
        answer = latest_answer(conn, attempt_id, item_id)
        proposal = find_proposal(manifest, item_id, answer["sha256"] if answer else None, resolver)
        decision = latest_decision(conn, attempt_id, item_id)
        score: Score
        if decision is None:
            score = Pending(f"{SUB_KEYS[item_id]} が未判定")
        else:
            score = sub.points * CHOICES[decision["choice"]]
        out[item_id] = {"sub_key": sub.key, "answer": answer, "proposal": proposal, "decision": decision, "score": score}
    return out
