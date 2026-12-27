"""口頭の記録と三点照合（設計 §6・§6.1、oral/oral-bank.v2.json）。

- 1問1行で `orals` に追記する。問1（q1）は score、問2（q2）は result + basis の部分点を持ち、
  `score_num/score_den` は問の合計、部分点と短いメモは `note`（正規 JSON の
  `{"memo": ..., "parts": {...}}`）に入れる。訂正は行を追記し、問ごとに最新の行を今の記録とする。
- 記録できるのは ORAL_PENDING の間だけで、コースの教授だけ。Part 2 の処理なので先に
  `require_prediction_fixed` を通す。
- 三点照合：教員が見て質問した対象（spec・code・学生テストの SHA）が、今の P2 snapshot と一致しなければ 409。
  条項 ID はカードの条項、質問版 ID はそのカード・その問の版でなければ 422。
- 読むとき（READY・FINAL・画面）も、行の EvidenceKey・対象 SHA・条項・質問版を今の版と照合し、
  1つでも違えば欠測として理由を返す（古い行へ戻らない）。
- 未観測は行を書かない（行がない＝未判定）。0点の記録とは区別する。
"""

from __future__ import annotations

import json
import sqlite3
from fractions import Fraction
from typing import Any, Mapping

from n1.change.materials import Resolver
from n1.change.prediction import require_prediction_fixed
from n1.contracts import AttemptState, Forbidden, InvalidRequest, StateConflict
from n1.core import attempts, canonical
from n1.core.db import new_id, utc_now
from n1.core.manifest import get_exam_version
from n1.grading import evidence, rubric as rubric_mod
from n1.grading._store import idempotent_write, request_body_sha
from n1.grading.score import ORAL_QUESTIONS, Pending, Score, fraction_json, oral_question_points, score_json

OPERATION = "grading.oral"
MODES = ("in_person", "remote", "sync_written")
_MEMO_MAX = 2000


def _require_professor(conn: sqlite3.Connection, attempt_id: str, actor_id: str):
    att = attempts.get_attempt(conn, attempt_id)
    if not attempts.is_course_professor(conn, att.course_id, actor_id):
        raise Forbidden("口頭を記録できるのはコースの教授だけ")
    return att


def _validate_body(body: Mapping[str, Any], rubric=None) -> dict:
    if not isinstance(body, Mapping):
        raise InvalidRequest("本文は JSON オブジェクト")
    allowed = {
        "question_id", "clause_id", "question_variant_id", "target_spec_sha", "target_code_sha",
        "target_student_test_sha", "parts", "memo", "mode",
    }
    unknown = set(body) - allowed
    if unknown:
        raise InvalidRequest(f"未知の項目: {sorted(unknown)}")
    for name in ("question_id", "clause_id", "question_variant_id", "target_spec_sha", "target_code_sha",
                 "target_student_test_sha", "mode"):
        if not isinstance(body.get(name), str) or not body[name]:
            raise InvalidRequest(f"{name} が必要")
    if body["question_id"] not in ORAL_QUESTIONS:
        raise InvalidRequest("question_id は q1 か q2")
    if body["mode"] not in MODES:
        raise InvalidRequest(f"mode は {', '.join(MODES)} のどれか")
    memo = body.get("memo", "")
    if not isinstance(memo, str) or len(memo) > _MEMO_MAX:
        raise InvalidRequest(f"memo は {_MEMO_MAX} 文字までの文字列")
    score, parts = oral_question_points(body["question_id"], body.get("parts"), rubric or rubric_mod.V1)
    return {**body, "memo": memo, "score": score, "parts": parts}


def _check_targets(conn: sqlite3.Connection, attempt_id: str, body: Mapping[str, Any], resolver: Resolver | None) -> dict:
    """三点照合と、条項・質問版の照合。照合に使った今の対象を返す。"""
    target = evidence.p2_target(conn, attempt_id)
    mismatched = [
        name
        for name, key in (("target_spec_sha", "spec_sha"), ("target_code_sha", "code_sha"),
                          ("target_student_test_sha", "student_test_sha"))
        if body[name] != target[key]
    ]
    if mismatched:
        raise StateConflict("口頭の対象が P2 snapshot と一致しない: " + "、".join(mismatched))
    card = evidence.oral_card(evidence.oral_bank(conn, attempt_id, resolver), evidence.card_of(conn, attempt_id))
    if body["clause_id"] != card["clause_id"]:
        raise InvalidRequest(f"条項 ID がカード {card['card']} の条項ではない")
    if body["question_variant_id"] not in card["variants"][body["question_id"]]:
        raise InvalidRequest(f"質問版 ID がカード {card['card']} の {body['question_id']} の版ではない")
    return target


def record_oral(
    conn: sqlite3.Connection,
    attempt_id: str,
    body: Mapping[str, Any],
    *,
    examiner_id: str,
    request_id: str,
    expected_revision: int,
    resolver: Resolver | None = None,
) -> tuple[dict, bool]:
    """口頭の1問を記録する。(応答, 再送か)。"""
    att = _require_professor(conn, attempt_id, examiner_id)
    if not isinstance(body, Mapping):
        raise InvalidRequest("本文は JSON オブジェクト")
    body_sha = request_body_sha({"operation": OPERATION, "attempt_id": attempt_id, "body": dict(body)})
    # 再送は状態が進んだ後でも同じ応答を返すので、状態・照合より先に確かめる（実行者違いは 403、本文違いは 409）
    replay = attempts.find_replay(conn, attempt_id, request_id, body_sha, actor_id=examiner_id, operation=OPERATION)
    if replay is not None:
        return replay["response"], True
    if att.state != AttemptState.ORAL_PENDING:
        raise StateConflict(f"口頭を記録できるのは ORAL_PENDING の間だけ（現在 {att.state.value}）")
    require_prediction_fixed(conn, attempt_id)
    ev = get_exam_version(conn, att.exam_version_id)
    clean = _validate_body(body, rubric_mod.load(ev.manifest, resolver))

    def write() -> dict:
        now = attempts.get_attempt(conn, attempt_id)
        if now.state != AttemptState.ORAL_PENDING:
            raise StateConflict(f"口頭を記録できるのは ORAL_PENDING の間だけ（現在 {now.state.value}）")
        _check_targets(conn, attempt_id, clean, resolver)
        key = evidence.evidence_key(conn, attempt_id)
        oral_id = new_id("oral_")
        assessed = utc_now()
        note = canonical.dumps({"memo": clean["memo"], "parts": clean["parts"]}).decode("utf-8")
        conn.execute(
            "INSERT INTO orals(oral_id, evidence_key_json, question_id, clause_id, question_variant_id,"
            " target_spec_sha, target_code_sha, target_student_test_sha, examiner_id, assessed_at_utc,"
            " score_num, score_den, note, mode) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                oral_id, evidence.key_json(key), clean["question_id"], clean["clause_id"], clean["question_variant_id"],
                clean["target_spec_sha"], clean["target_code_sha"], clean["target_student_test_sha"], examiner_id,
                assessed, clean["score"].numerator, clean["score"].denominator, note, clean["mode"],
            ),
        )
        return {
            "oral_id": oral_id,
            "attempt_id": attempt_id,
            "question_id": clean["question_id"],
            "score": score_json(clean["score"]),
            "parts": clean["parts"],
            "assessed_at_utc": assessed,
            "evidence_key": evidence.key_dict(key),
        }

    return idempotent_write(
        conn,
        attempt_id=attempt_id,
        request_id=request_id,
        body_sha=body_sha,
        actor_id=examiner_id,
        operation=OPERATION,
        expected_revision=expected_revision,
        write=write,
    )


# ---------------------------------------------------------------- 読み出しと照合

def _latest_rows(conn: sqlite3.Connection, attempt_id: str) -> dict[str, sqlite3.Row]:
    rows = conn.execute(
        "SELECT rowid AS seq, * FROM orals WHERE json_extract(evidence_key_json, '$.attempt_id')=? ORDER BY rowid",
        (attempt_id,),
    ).fetchall()
    latest: dict[str, sqlite3.Row] = {}
    for row in rows:
        latest[row["question_id"]] = row
    return latest


def _row_problems(row: sqlite3.Row, key, target: Mapping, card: Mapping) -> list[str]:
    problems = []
    if not evidence.key_matches(row["evidence_key_json"], key):
        problems.append("EvidenceKey が今の版と違う")
    for column, name in (("target_spec_sha", "spec_sha"), ("target_code_sha", "code_sha"),
                         ("target_student_test_sha", "student_test_sha")):
        if row[column] != target[name]:
            problems.append(f"{column} が P2 snapshot と違う")
    if row["clause_id"] != card["clause_id"]:
        problems.append("条項 ID がカードの条項と違う")
    if row["question_variant_id"] not in card["variants"].get(row["question_id"], []):
        problems.append("質問版 ID がカードの版にない")
    if row["score_num"] is None or not row["score_den"]:
        problems.append("点がない")
    return problems


def oral_status(conn: sqlite3.Connection, attempt_id: str, resolver: Resolver | None = None) -> dict:
    """問ごとの今の記録と照合の結果。{"q1": {...}, "q2": {...}}。値は score（Score）を含む。"""
    try:
        key = evidence.evidence_key(conn, attempt_id)
        target = evidence.p2_target(conn, attempt_id)
        card = evidence.oral_card(evidence.oral_bank(conn, attempt_id, resolver), evidence.card_of(conn, attempt_id))
    except StateConflict as exc:
        return {q: {"score": Pending(f"口頭の対象が決まらない: {exc}"), "record": None, "problems": [str(exc)]}
                for q in ORAL_QUESTIONS}
    latest = _latest_rows(conn, attempt_id)
    out = {}
    for q in ORAL_QUESTIONS:
        row = latest.get(q)
        if row is None:
            out[q] = {"score": Pending(f"口頭 {q} が未記録"), "record": None, "problems": []}
            continue
        problems = _row_problems(row, key, target, card)
        record = _row_json(row)
        if problems:
            out[q] = {"score": Pending(f"口頭 {q} の記録が今の版と合わない"), "record": record, "problems": problems}
        else:
            out[q] = {"score": Fraction(row["score_num"], row["score_den"]), "record": record, "problems": []}
    return out


def _row_json(row: sqlite3.Row) -> dict:
    note = json.loads(row["note"]) if row["note"] else {}
    return {
        "oral_id": row["oral_id"],
        "question_id": row["question_id"],
        "clause_id": row["clause_id"],
        "question_variant_id": row["question_variant_id"],
        "target_spec_sha": row["target_spec_sha"],
        "target_code_sha": row["target_code_sha"],
        "target_student_test_sha": row["target_student_test_sha"],
        "examiner_id": row["examiner_id"],
        "assessed_at_utc": row["assessed_at_utc"],
        "score": fraction_json(Fraction(row["score_num"], row["score_den"])) if row["score_den"] else None,
        "parts": note.get("parts"),
        "memo": note.get("memo"),
        "mode": row["mode"],
    }


def oral_scores(status: Mapping[str, Mapping]) -> dict[str, Score]:
    return {q: s["score"] for q, s in status.items()}


def oral_card_view(conn: sqlite3.Connection, attempt_id: str, resolver: Resolver | None = None) -> dict:
    """教授の口頭カード：対象の SHA、条項、質問版（文面つき）、今の記録。"""
    target = evidence.p2_target(conn, attempt_id)
    card = evidence.oral_card(evidence.oral_bank(conn, attempt_id, resolver), evidence.card_of(conn, attempt_id))
    status = oral_status(conn, attempt_id, resolver)
    return {
        "attempt_id": attempt_id,
        "target": target,
        "card": card["card"],
        "clause_id": card["clause_id"],
        "variants": {q: [{"id": v, "text": card["texts"].get(v)} for v in ids] for q, ids in card["variants"].items()},
        "questions": {
            q: {"score": score_json(s["score"]), "record": s["record"], "problems": s["problems"]}
            for q, s in status.items()
        },
    }
