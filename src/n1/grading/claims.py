"""記述の答えの「主張の確かめ」（AI の判定）の実行と保存。今回は replay（保存済みの結果の再生）だけ。

- 点を決めるのは教授の判定だけ。ここの結果は点・Ready・Finalize に影響しない。
- 結果がないか失敗なら、例外にせず outcome=unavailable として保存する（教授は今までどおり採点できる）。
- checker の呼び出しは取引の外。保存だけを idempotent_write の write の中で行う。
- 引用の照合は claims_base.verify が実行時に行う（保存済みの結果は AI の返事のまま）。
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path
from typing import Any, Callable, Mapping

import n1
from n1.change.materials import Resolver
from n1.contracts import AttemptState, Forbidden, InvalidRequest, StateConflict
from n1.core import attempts, canonical
from n1.core.db import utc_now
from n1.core.evidence import EvidenceStore
from n1.core.manifest import get_exam_version
from n1.grading import claims_base as base
from n1.grading import rubric as rubric_mod
from n1.grading import written as written_mod
from n1.grading._store import idempotent_write, request_body_sha
from n1.grading.claims_base import ClaimCheckError
from n1.specgate import m3

CLAIM_CHECK_OPERATION = "grading.claim_check"
MODES = ("off", "replay", "live")
REASONS = ("no_saved_result", "input_too_large", "bad_output", "failed", "timeout")
_FORBIDDEN_STATES = (AttemptState.DRAFT, AttemptState.AUTHORING, AttemptState.FINAL)
_ANSWER_STATES = (AttemptState.DRAFT, AttemptState.AUTHORING)

Checker = Callable[[dict], Mapping[str, Any]]


def default_directory() -> Path:
    return Path(n1.__file__).resolve().parents[2] / "materials" / "grading" / "claim-checks"


def replay_checker(directory: Path | None = None) -> Checker:
    """入力の SHA-256 で保存済みの結果を探す checker。なければ ClaimCheckError("no_saved_result")。"""
    root = Path(directory) if directory is not None else default_directory()

    def check(check_input: dict) -> dict:
        sha = base.input_sha256(check_input)
        path = root / f"{sha}.json"
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise ClaimCheckError("no_saved_result") from None
        except (OSError, ValueError):
            raise ClaimCheckError("bad_output") from None
        if not isinstance(doc, Mapping) or doc.get("schema") != base.SCHEMA \
                or doc.get("item_id") != check_input["item_id"] or doc.get("input_sha256") != sha \
                or not base.is_storable_text(doc.get("model")) or not base.is_storable_text(doc.get("generated_at_utc")) \
                or not isinstance(doc.get("output"), Mapping):
            raise ClaimCheckError("bad_output")
        return {"mode": "replay", "model": doc["model"], "generated_at_utc": doc["generated_at_utc"],
                "output": doc["output"]}

    return check


# ---------------------------------------------------------------- 取り出し

def _current_p1(conn: sqlite3.Connection, attempt_id: str):
    return conn.execute(
        "SELECT snapshot_id, code_sha FROM snapshots WHERE attempt_id=? AND phase='P1'", (attempt_id,)
    ).fetchone()


def _matching_row(conn: sqlite3.Connection, attempt_id: str, item_id: str):
    """最新の保存行。今の答えか P1 の snapshot が保存時と違えば None（古い判定を今のものとして見せない）。"""
    row = conn.execute(
        "SELECT snapshot_id, code_sha, answer_sha256, result_json FROM claim_checks"
        " WHERE attempt_id=? AND item_id=? ORDER BY rowid DESC LIMIT 1",
        (attempt_id, item_id),
    ).fetchone()
    if row is None:
        return None
    if attempts.get_attempt(conn, attempt_id).state in _ANSWER_STATES:
        return None
    answer = written_mod.latest_answer(conn, attempt_id, item_id)
    snap = _current_p1(conn, attempt_id)
    if answer is None or snap is None or answer["sha256"] != row["answer_sha256"] \
            or snap["snapshot_id"] != row["snapshot_id"] or snap["code_sha"] != row["code_sha"]:
        return None
    return row


def latest_check(conn: sqlite3.Connection, attempt_id: str, item_id: str) -> dict | None:
    """最新の結果。今の答えか P1 の snapshot が保存時と違えば None。"""
    row = _matching_row(conn, attempt_id, item_id)
    return None if row is None else json.loads(row["result_json"])


def read_checked_code(conn: sqlite3.Connection, attempt_id: str, item_id: str, store: EvidenceStore) -> dict[str, str] | None:
    """latest_check が返す結果の根拠になったコード全体（{パス: 本文}）。画面が行番号つきで見せるための、読むだけの関数。

    latest_check と同じ一致の確認（snapshot_id・code_sha・answer_sha256）を通ったときだけ読む。
    読めないときは None（画面は引用だけを出す）。何も書かない。
    """
    if _matching_row(conn, attempt_id, item_id) is None:
        return None
    try:
        info = m3.find_snapshot(conn, attempt_id, "P1")
        return {p: text for p, text in m3.read_snapshot(store, info)[1].items() if p.startswith(m3.CODE_PREFIX)}
    except Exception:  # noqa: BLE001 - 読めなくても画面は引用だけで出す
        return None


# ---------------------------------------------------------------- 実行

def _result(*, attempt_id, item_id, outcome, reason, mode, model, generated_at_utc, checked_at,
            snapshot_id, code_sha, answer_sha, input_sha, claims) -> dict:
    doc = {
        "schema": base.SCHEMA, "attempt_id": attempt_id, "item_id": item_id,
        "outcome": outcome, "reason": reason, "mode": mode, "model": model,
        "generated_at_utc": generated_at_utc, "checked_at": checked_at,
        "snapshot_id": snapshot_id, "code_sha": code_sha, "answer_sha256": answer_sha,
        "input_sha256": input_sha, "claims": claims,
    }
    doc["result_sha256"] = canonical.sha256(doc)
    return doc


def _reason_of(exc: BaseException) -> str:
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
        return "timeout"
    if isinstance(exc, ClaimCheckError):
        code = exc.args[0] if exc.args else None
        return code if code in REASONS else "failed"
    return "failed"


def _execute(check_input: dict, checker: Checker, mode: str) -> tuple[str, str | None, dict | None, list]:
    """(outcome, reason, 結果のメタ, claims)。例外は理由の符号にして返し、文やパスは外へ出さない。"""
    try:
        base.ensure_size(check_input)
        got = checker(check_input)
        if not isinstance(got, Mapping) or got.get("mode") != mode \
                or not base.is_storable_text(got.get("model")) or not base.is_storable_text(got.get("generated_at_utc")):
            raise ClaimCheckError("bad_output")
        claims = base.verify(got.get("output"), check_input)
        return "ok", None, {"model": got["model"], "generated_at_utc": got["generated_at_utc"]}, claims
    except Exception as exc:  # noqa: BLE001 - 失敗は「判定なし」にする
        return "unavailable", _reason_of(exc), None, []


def run_check(
    conn: sqlite3.Connection,
    attempt_id: str,
    item_id: str,
    body: Any,
    *,
    actor_id: str,
    request_id: str,
    expected_revision: int,
    store: EvidenceStore,
    checker: Checker | None,
    mode: str = "replay",
    resolver: Resolver | None = None,
) -> tuple[dict, bool]:
    """教授が主張の確かめを実行する。(応答, 再送か)。失敗は unavailable として保存し、例外にしない。"""
    if mode not in MODES:
        raise ValueError(f"mode は {MODES} のどれか: {mode!r}")
    att = attempts.get_attempt(conn, attempt_id)
    if not attempts.is_course_professor(conn, att.course_id, actor_id):
        raise Forbidden("主張を確かめられるのはコースの教授だけ")
    if item_id not in written_mod.WRITTEN_ITEMS:
        raise InvalidRequest(f"item_id は {', '.join(written_mod.WRITTEN_ITEMS)} のどれか")
    if not isinstance(body, Mapping) or len(body) != 0:
        raise InvalidRequest("本文は {} だけ")
    body_sha = request_body_sha({"operation": CLAIM_CHECK_OPERATION, "attempt_id": attempt_id, "item_id": item_id})
    replay = attempts.find_replay(conn, attempt_id, request_id, body_sha, actor_id=actor_id,
                                  operation=CLAIM_CHECK_OPERATION)
    if replay is not None:
        return replay["response"], True
    if mode == "off":
        raise StateConflict("主張の確かめは止めてある")
    if mode == "live":
        raise ValueError("live は未実装")
    ev = get_exam_version(conn, att.exam_version_id)
    if not rubric_mod.load(ev.manifest, resolver).has_items:
        raise StateConflict("この試験の rubric（v1）に記述の採点はない")
    if att.state in _FORBIDDEN_STATES:
        raise StateConflict(f"{att.state.value} では主張を確かめない")
    answer = written_mod.latest_answer(conn, attempt_id, item_id)
    if answer is None:
        raise StateConflict("答えがない")
    snap = _current_p1(conn, attempt_id)
    if snap is None:
        raise StateConflict("P1 の snapshot がない")
    snapshot_id, code_sha, answer_sha = snap["snapshot_id"], snap["code_sha"], answer["sha256"]

    # 入力を組む。P1 の snapshot の code/… だけを入れる。ここと checker は取引の外。
    check_input: dict | None = None
    try:
        info = m3.find_snapshot(conn, attempt_id, "P1")
        files = {p: t for p, t in m3.read_snapshot(store, info)[1].items() if p.startswith(m3.CODE_PREFIX)}
        check_input = base.build_input(item_id, base.QUESTIONS[item_id], answer["body"], files)
    except Exception:  # noqa: BLE001
        outcome, reason, meta, claims = "unavailable", "failed", None, []
        input_sha = None
    else:
        input_sha = base.input_sha256(check_input)
        outcome, reason, meta, claims = _execute(check_input, checker or replay_checker(), mode)

    def write() -> dict:
        cur = attempts.get_attempt(conn, attempt_id)
        if cur.state in _FORBIDDEN_STATES:
            raise StateConflict("この状態では主張を確かめない")
        now_answer = written_mod.latest_answer(conn, attempt_id, item_id)
        now_snap = _current_p1(conn, attempt_id)
        if now_answer is None or now_answer["sha256"] != answer_sha or now_snap is None \
                or now_snap["snapshot_id"] != snapshot_id or now_snap["code_sha"] != code_sha:
            raise StateConflict("確かめている間に答えか P1 の snapshot が変わった")
        checked_at = utc_now()
        result = _result(
            attempt_id=attempt_id, item_id=item_id, outcome=outcome, reason=reason, mode=mode,
            model=meta["model"] if meta else None, generated_at_utc=meta["generated_at_utc"] if meta else None,
            checked_at=checked_at, snapshot_id=snapshot_id, code_sha=code_sha, answer_sha=answer_sha,
            input_sha=input_sha, claims=claims,
        )
        conn.execute(
            "INSERT INTO claim_checks(attempt_id, item_id, snapshot_id, code_sha, answer_sha256, input_sha256, mode,"
            " outcome, reason, model, generated_at_utc, actor_id, checked_at, result_json, result_sha256)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (attempt_id, item_id, snapshot_id, code_sha, answer_sha, input_sha, mode, outcome, reason,
             result["model"], result["generated_at_utc"], actor_id, checked_at,
             canonical.dumps(result).decode("utf-8"), result["result_sha256"]),
        )
        return result

    return idempotent_write(
        conn, attempt_id=attempt_id, request_id=request_id, body_sha=body_sha, actor_id=actor_id,
        operation=CLAIM_CHECK_OPERATION, expected_revision=expected_revision, write=write,
    )
