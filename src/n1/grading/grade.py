"""成績の組み立てと、ORAL_PENDING → READY → FINAL（設計 §3.2・§6・§6.1）。

- 教授が付ける枠（P1 判断・仕様の改訂・転換判断）は `grades` に state='scoring' の行を追記して持つ。
  最新の行が今の入力で、送られなかった項目は直前の行の値を引き継ぐ。
- 機械の枠（P1 契約・F2P・P2P）は既定で `machine.runs_machine_inputs` が runs・run_cases から読む
  （interfaces §9.6 の `runs.purpose`）。`MachineInputs` を渡せば差し替えられる。P1 対応（P1-TRACE）は
  L3 の `n1.specgate.p1_trace` から読み、無ければ「未接続」の未判定になる。
- READY（教授だけ）：予測の確定、口頭2問（三点照合が通る今の記録）、Quiz 2問の採点（Q4 を含む）、
  教授の枠の入力がそろっていること。そろわなければ 409。state='ready' の成績の行を遷移と同じ取引で書く。
- FINAL（教授だけ）：READY の後。口頭を照合し直し、全枠が判定済みであること。state='final'・finalized_by の
  行を遷移と同じ取引で書く。M8・M9 の行（Day 4）が無ければ `attempts.transition` が 409 を返す。
- 認可・順序・版は `attempts.transition` が判定する（別コースの教授・学生は 403、順序違反・版違いは 409）。
"""

from __future__ import annotations

import json
import sqlite3
from fractions import Fraction
from typing import Any, Callable, Mapping

from n1.change import prediction as prediction_mod
from n1.change.materials import Resolver
from n1.contracts import AttemptState, Forbidden, InvalidRequest, RevisionConflict, StateConflict
from n1.core import attempts, canonical
from n1.core.db import new_id, utc_now
from n1.core.manifest import get_exam_version
from n1.grading import evidence, oral, points as points_mod, quiz, rubric as rubric_mod, written as written_mod
from n1.grading import amend_targets as amend_targets_mod
from n1.grading import keys as keys_mod
from n1.grading import m8 as m8_mod
from n1.grading import m9 as m9_mod
from n1.grading import machine as machine_mod
from n1.grading._store import idempotent_write, request_body_sha
from n1.grading.score import (
    P1_CONTRACT_DENOMINATOR,
    Pending,
    Score,
    compute_grade,
    grade_json,
    pending_slots,
    ratio_points,
    score_json,
    to_level,
)

MachineInputs = Callable[[sqlite3.Connection, str], Mapping[str, Any]]

SCORING_OPERATION = "grading.professor_inputs"
# 教授が段階を選ぶ sub。v1 の値（v2 は rubric.professor_fields() がマニフェストの rubric から出す）
PROFESSOR_FIELDS = rubric_mod.V1.professor_fields()
P2_FIELDS = ("p2_revision.spec_revision", "p2_turn_decision")


def _rubric_of(conn: sqlite3.Connection, exam_version_id: str, resolver: Resolver | None):
    ev = get_exam_version(conn, exam_version_id)
    return ev, rubric_mod.load(ev.manifest, resolver)


def no_machine_inputs(conn: sqlite3.Connection, attempt_id: str) -> Mapping[str, Any]:
    """既定：契約 Run（interfaces §9.6）が未接続。機械の枠はすべて未判定。"""
    return {}


def _machine_sub(raw: Mapping[str, Any]) -> dict[str, Score]:
    """MachineInputs の戻り値を枠の内訳にする。

    形：{"p1_contract": {"passed", "denominator"} か {"pending": 理由}, "p1_trace": {...}, "f2p": {...},
    "p2p": {...}, "p1_run_id": str, "p2_run_id": str|None, "f2p_run_id": str, "p2p_run_id": str,
    "runs": {...}, "fake_runner": bool}。
    欠けた項目は未判定。P1 契約の分母は 22 に固定し、違えば 409。
    """
    def ratio(name: str, points: int, label: str) -> Score:
        item = raw.get(name)
        if item is None:
            return Pending(f"{label} が未接続")
        if item.get("pending"):
            return Pending(str(item["pending"]))
        return ratio_points(item.get("passed"), item.get("denominator"), points, name=label)

    contract = raw.get("p1_contract")
    if contract is not None and contract.get("denominator") not in (None, P1_CONTRACT_DENOMINATOR):
        raise StateConflict(f"P1 契約の分母が {P1_CONTRACT_DENOMINATOR} ではない")
    return {
        "p1_contract": ratio("p1_contract", 10, "P1 契約"),
        "p1_trace": ratio("p1_trace", 10, "P1 追跡"),
        "p2_revision.f2p": ratio("f2p", 5, "F2P"),
        "p2_revision.p2p": ratio("p2p", 5, "P2P"),
    }


# ---------------------------------------------------------------- 教授の枠の入力

def _grade_rows(conn: sqlite3.Connection, attempt_id: str, state: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT rowid AS seq, * FROM grades WHERE attempt_id=? AND state=? ORDER BY rowid", (attempt_id, state)
    ).fetchall()


def professor_inputs(conn: sqlite3.Connection, attempt_id: str) -> dict[str, Fraction]:
    rows = _grade_rows(conn, attempt_id, "scoring")
    if not rows:
        return {}
    stored = json.loads(rows[-1]["components_json"]).get("professor_inputs", {})
    return {k: Fraction(v["num"], v["den"]) for k, v in stored.items()}


def record_professor_inputs(
    conn: sqlite3.Connection,
    attempt_id: str,
    body: Mapping[str, Any],
    *,
    actor_id: str,
    request_id: str,
    expected_revision: int,
    resolver: Resolver | None = None,
) -> tuple[dict, bool]:
    """教授の枠（段階は rubric の sub の 0・半分・満点）を記録する。FINAL の後は 409。P2 の枠は予測の確定が前提。"""
    att = attempts.get_attempt(conn, attempt_id)
    if not attempts.is_course_professor(conn, att.course_id, actor_id):
        raise Forbidden("教授の枠を採点できるのはコースの教授だけ")
    if not isinstance(body, Mapping) or not body:
        raise InvalidRequest("本文は採点する項目のオブジェクト")
    fields = _rubric_of(conn, att.exam_version_id, resolver)[1].professor_fields()
    unknown = set(body) - set(fields)
    if unknown:
        raise InvalidRequest(f"未知の項目: {sorted(unknown)}")
    body_sha = request_body_sha({"operation": SCORING_OPERATION, "attempt_id": attempt_id, "body": dict(body)})
    replay = attempts.find_replay(conn, attempt_id, request_id, body_sha, actor_id=actor_id, operation=SCORING_OPERATION)
    if replay is not None:
        return replay["response"], True
    if att.state in (AttemptState.DRAFT, AttemptState.AUTHORING, AttemptState.FINAL):
        raise StateConflict(f"{att.state.value} では教授の枠を採点しない")
    if any(k in P2_FIELDS for k in body):
        prediction_mod.require_prediction_fixed(conn, attempt_id)
    values = {k: to_level(v, fields[k], name=k) for k, v in body.items()}

    def write() -> dict:
        now = attempts.get_attempt(conn, attempt_id)
        if now.state == AttemptState.FINAL:
            raise StateConflict("FINAL の後は採点を変えない")
        merged = {**professor_inputs(conn, attempt_id), **values}
        stored = {k: {"num": v.numerator, "den": v.denominator} for k, v in sorted(merged.items())}
        grade_id = new_id("grade_")
        conn.execute(
            "INSERT INTO grades(grade_id, attempt_id, evidence_key_json, components_json, state) VALUES (?,?,?,?, 'scoring')",
            (grade_id, attempt_id, _key_json_or_partial(conn, attempt_id), canonical.dumps({"professor_inputs": stored}).decode("utf-8")),
        )
        return {"grade_id": grade_id, "attempt_id": attempt_id, "professor_inputs": stored}

    return idempotent_write(
        conn, attempt_id=attempt_id, request_id=request_id, body_sha=body_sha, actor_id=actor_id,
        operation=SCORING_OPERATION, expected_revision=expected_revision, write=write,
    )


def _key_json_or_partial(conn: sqlite3.Connection, attempt_id: str) -> str:
    """P2 の前（P1 判断だけを付けるとき）は P2・公開の欄を null にした EvidenceKey を書く。"""
    try:
        return evidence.key_json(evidence.evidence_key(conn, attempt_id))
    except StateConflict:
        att = attempts.get_attempt(conn, attempt_id)
        ev = get_exam_version(conn, att.exam_version_id)
        p1 = evidence.snapshot(conn, attempt_id, "P1")
        p2 = evidence.snapshot(conn, attempt_id, "P2")
        return canonical.dumps({
            "course_id": att.course_id,
            "exam_version_id": att.exam_version_id,
            "manifest_sha": ev.manifest_sha256,
            "attempt_id": attempt_id,
            "p1_snapshot_id": p1["snapshot_id"] if p1 else None,
            "p2_snapshot_id": p2["snapshot_id"] if p2 else None,
            "change_release_id": None,
        }).decode("utf-8")


# ---------------------------------------------------------------- 今の成績

def current_grade(
    conn: sqlite3.Connection,
    attempt_id: str,
    *,
    resolver: Resolver | None = None,
    machine_inputs: MachineInputs | None = None,
    key_through: str | None = None,
) -> dict:
    """今の記録から計算した成績（値は Score）と、その材料の状態。

    key_through：M5 の鍵をこの amendment_id までの追記に固定する（RubricAmendment の再計算用）。
    """
    att = attempts.get_attempt(conn, attempt_id)
    ev, rubric = _rubric_of(conn, att.exam_version_id, resolver)
    points = points_mod.current_points(conn, att.exam_version_id, rubric)  # v1 は None
    if machine_inputs is None:
        raw = machine_mod.runs_machine_inputs(conn, attempt_id, resolver=resolver)
    else:
        raw = machine_inputs(conn, attempt_id) or {}
    sub: dict[str, Score] = dict(_machine_sub(raw))

    # M5 は台帳の鍵に承認済みの RubricAmendment を重ねた今の鍵で採点する（設計 §3.1）
    m5 = keys_mod.score_m5(conn, attempt_id, resolver, through=key_through)
    if rubric.sub("p2_predict") is not None:
        sub["p2_predict"] = m5["total"] if m5 else Pending("影響予測がない")
    else:  # v2：変更集合と不変集合を別の sub にする
        sub["p2_predict.change_set"] = m5["change"] if m5 else Pending("影響予測がない")
        sub["p2_predict.keep_set"] = m5["keep"] if m5 else Pending("影響予測がない")

    prof = professor_inputs(conn, attempt_id)
    for name in rubric.professor_fields():
        sub[name] = prof.get(name, Pending(f"{name} が未採点"))
    written = written_mod.written_status(conn, attempt_id, ev.manifest, rubric, resolver) if rubric.has_items else {}
    for w in written.values():
        sub[w["sub_key"]] = w["score"]

    q_status = quiz.quiz_status(conn, attempt_id)
    sub["p2_mutation.slot1"] = q_status[1]["score"]
    sub["p2_mutation.slot2"] = q_status[2]["score"]

    o_status = oral.oral_status(conn, attempt_id, resolver)
    sub["p2_oral.q1"] = o_status["q1"]["score"]
    sub["p2_oral.q2"] = o_status["q2"]["score"]

    grade = compute_grade(sub, ev.manifest.get("grading"), rubric, points)
    return {
        "grade": grade,
        "rubric": rubric,
        "points": points,
        "written": written,
        "quiz": q_status,
        "oral": o_status,
        "professor_inputs": prof,
        "run_ids": {"p1": raw.get("p1_run_id"), "p2": raw.get("p2_run_id"),
                    "f2p": raw.get("f2p_run_id"), "p2p": raw.get("p2p_run_id")},
        "machine": {
            "runs": raw.get("runs") or {},
            "fake_runner": bool(raw.get("fake_runner")),
            "maintenance": raw.get("maintenance") or {},
        },
        "answer_key_version": _answer_key_version(conn, attempt_id, resolver),
        "key_amendments": list(m5["amendment_ids"]) if m5 else [],
    }


def _answer_key_version(conn: sqlite3.Connection, attempt_id: str, resolver: Resolver | None) -> str | None:
    try:
        return evidence.oral_bank(conn, attempt_id, resolver).get("answer_key_version")
    except StateConflict:
        return None


def grade_view(state: Mapping) -> dict:
    """教授向けの JSON。"""
    extra = {}
    if state["points"] is not None:
        extra = {"points": state["points"], "points_sha256": points_mod.points_sha(state["points"])}
    return {
        **grade_json(state["grade"]),
        **extra,
        "quiz": quiz.quiz_status_json(state["quiz"]),
        "oral": {q: {"score": score_json(s["score"]), "record": s["record"], "problems": s["problems"]}
                 for q, s in state["oral"].items()},
        "pending": pending_slots(state["grade"]),
        "machine": state["machine"],
        "answer_key_version": state["answer_key_version"],
        "key_amendments": state.get("key_amendments") or [],
    }


def _grade_effect(conn, attempt_id: str, state: Mapping, *, grade_state: str, finalized_by: str | None,
                  amendment_id: str | None = None, extra: Mapping | None = None) -> tuple[str, tuple, str]:
    """成績の1行。amendment_id と extra（前版の参照など）は RubricAmendment の再計算（amend.py）が渡す。"""
    key = evidence.evidence_key(conn, attempt_id)
    grade_id = new_id("grade_")
    components = grade_json(state["grade"])
    components["professor_inputs"] = {k: {"num": v.numerator, "den": v.denominator} for k, v in sorted(state["professor_inputs"].items())}
    components["oral_ids"] = {q: (s["record"] or {}).get("oral_id") for q, s in state["oral"].items()}
    components["quiz"] = {str(slot): {"quiz_id": s["quiz_id"], "answer_id": (s["record"] or {}).get("answer_id")}
                          for slot, s in state["quiz"].items()}
    # 偽の実行器（runner="fake"）の Run で採点したかを成績に残す（interfaces §9.6）
    components["machine"] = state["machine"]
    # grades の列は p1・p2 の2つ。F2P と P2P が別の Run なら p2_run_id は空で、個別の ID はここに残す
    components["run_ids"] = state["run_ids"]
    # M5 に重ねた RubricAmendment（無ければ空）
    components["key_amendments"] = list(state.get("key_amendments") or [])
    if state.get("points") is not None:
        # v2：使った配点とその SHA-256（interfaces §9.9）。v1 の成績の形は変えない
        components["points_json"] = dict(state["points"])
        components["points_sha256"] = points_mod.points_sha(state["points"])
        components["rubric_version"] = state["rubric"].version
    if extra:
        components.update(extra)
    sql = (
        "INSERT INTO grades(grade_id, attempt_id, evidence_key_json, p1_run_id, p2_run_id, answer_key_version,"
        " amendment_id, components_json, state, finalized_by, finalized_at_utc) VALUES (?,?,?,?,?,?,?,?,?,?,?)"
    )
    params = (
        grade_id, attempt_id, evidence.key_json(key), state["run_ids"]["p1"], state["run_ids"]["p2"],
        state["answer_key_version"], amendment_id, canonical.dumps(components).decode("utf-8"), grade_state,
        finalized_by, utc_now() if finalized_by else None,
    )
    return sql, params, grade_id


# ---------------------------------------------------------------- READY・FINAL

def _replay_or_none(conn, attempt_id: str, *, target: AttemptState, request_id: str, body_sha: str, actor_id: str):
    att = attempts.get_attempt(conn, attempt_id)
    if not (att.student_id == actor_id or attempts.is_course_professor(conn, att.course_id, actor_id)):
        raise Forbidden("この Attempt を操作する権限がない")
    return att, attempts.find_replay(conn, attempt_id, request_id, body_sha, actor_id=actor_id,
                                     operation=attempts.operation_name(target))


def _transition_body_sha(attempt_id: str, target: AttemptState) -> str:
    return canonical.sha256({"operation": attempts.operation_name(target), "attempt_id": attempt_id})


def _missing_for_ready(state: Mapping) -> list[str]:
    missing = []
    for q, s in state["oral"].items():
        if isinstance(s["score"], Pending):
            detail = "、".join(s["problems"]) if s["problems"] else s["score"].reason
            missing.append(f"口頭 {q}（{detail}）")
    for slot, s in state["quiz"].items():
        if isinstance(s["score"], Pending):
            missing.append(s["score"].reason)
    for name in state["rubric"].professor_fields():
        if name not in state["professor_inputs"]:
            missing.append(f"{name} が未採点")
    for item_id, w in state["written"].items():
        if w["decision"] is None:
            missing.append(f"{w['sub_key']} が未判定（教授の判定がない）")
    return missing


BLOCKER_NOT_READY = "not_ready"
BLOCKER_PREDICTION = "prediction_not_fixed"
BLOCKER_MISSING = "input_missing"
BLOCKER_GRADE_CHANGED = "grade_changed_since_ready"
BLOCKER_M9 = "m9_unclassified"
BLOCKER_AMENDMENT_PENDING = "amendment_pending"


def _finalize_checks(conn: sqlite3.Connection, att, state: Mapping) -> list[tuple[str, str]]:
    """FINAL にできない理由を、確かめる順に (コード, 409 の文) で返す。空なら確定できる（READY → FINAL の唯一の条件）。

    - not_ready：READY ではない（この場合ほかは数えない）
    - prediction_not_fixed：影響予測が固定されていない
    - amendment_pending：この答案を対象に含む承認済みの改訂で、再計算が済んでいないものがある（READY は止めない）
    - input_missing：口頭・Quiz・教授の枠・記述の判定・機械点のどれかが未判定
    - grade_changed_since_ready：最新の READY の成績と今の成績が違う（refresh_ready が要る）
    - m9_unclassified：M9 の①か②に入っていない
    """
    if att.state != AttemptState.READY:
        return [(BLOCKER_NOT_READY, f"{att.state.value} から FINAL へは遷移できない")]
    out: list[tuple[str, str]] = []
    try:
        prediction_mod.require_prediction_fixed(conn, att.attempt_id)
    except StateConflict as exc:
        out.append((BLOCKER_PREDICTION, str(exc)))
    pending_amendments = amend_targets_mod.pending_amendments(conn, att.attempt_id)
    if pending_amendments:
        out.append((BLOCKER_AMENDMENT_PENDING,
                    "再計算が済んでいない改訂がある。再計算してから確定する: " + "、".join(pending_amendments)))
    missing = _missing_for_ready(state) + pending_slots(state["grade"])
    if missing:
        out.append((BLOCKER_MISSING, "確定できない（未判定・欠測）: " + "、".join(dict.fromkeys(missing))))
    if not _same_as_latest_ready(conn, att.attempt_id, state):
        out.append((BLOCKER_GRADE_CHANGED, "READY のあとに成績が変わった。refresh_ready で M8 を取り直してから確定する"))
    # M9 は READY → M8 → 分類・精読／抽選 → FINAL（設計 §6.2）。①か②に入っていなければ確定しない
    cls = m9_mod.classification(conn, att.attempt_id)
    if cls is None or cls["category"] not in (m9_mod.FLAG, m9_mod.SAMPLE):
        out.append((BLOCKER_M9, "M9 の分類（①フラグか②抽選の母集団）に入っていない"))
    return out


def finalize_blockers(conn: sqlite3.Connection, attempt_id: str, state: Mapping) -> list[str]:
    """FINAL にできない理由のコード（空なら確定できる）。`finalize` と同じ条件。"""
    return [code for code, _ in _finalize_checks(conn, attempts.get_attempt(conn, attempt_id), state)]


def mark_ready(
    conn: sqlite3.Connection,
    attempt_id: str,
    *,
    actor_id: str,
    request_id: str,
    expected_revision: int,
    resolver: Resolver | None = None,
    machine_inputs: MachineInputs | None = None,
) -> tuple[dict, bool]:
    """ORAL_PENDING → READY。(応答, 再送か)。"""
    target = AttemptState.READY
    body_sha = _transition_body_sha(attempt_id, target)
    att, replay = _replay_or_none(conn, attempt_id, target=target, request_id=request_id, body_sha=body_sha, actor_id=actor_id)
    if replay is not None:
        return {**(replay["response"] or {}), "attempt": replay["attempt"]}, True
    if not attempts.is_course_professor(conn, att.course_id, actor_id):
        raise Forbidden("READY にできるのはコースの教授だけ")
    if att.state != AttemptState.ORAL_PENDING:
        raise StateConflict(f"{att.state.value} から READY へは遷移できない")
    prediction_mod.require_prediction_fixed(conn, attempt_id)
    state = current_grade(conn, attempt_id, resolver=resolver, machine_inputs=machine_inputs)
    missing = _missing_for_ready(state)
    if missing:
        raise StateConflict("READY へ進む採点が足りない: " + "、".join(missing))
    sql, params, grade_id = _grade_effect(conn, attempt_id, state, grade_state="ready", finalized_by=None)
    # READY → M8（設計 §6.2）：同じ成績に対する M8 を同じ取引で残す
    ev = get_exam_version(conn, att.exam_version_id)
    m8 = m8_mod.compute(conn, attempt_id, state["grade"], ev.manifest.get("rules") or {})
    response = {"grade_id": grade_id, "grade": grade_json(state["grade"]),
                "m8": {k: m8[k] for k in ("format_gap", "delta", "source", "fallback_reason")}}
    new_att = attempts.transition(
        conn, attempt_id, to_state=target, expected_revision=expected_revision, request_id=request_id,
        body_sha=body_sha, actor_id=actor_id, effects=[(sql, params), m8_mod.m8_effect(attempt_id, grade_id, m8)],
        response=response,
    )
    return {**response, "attempt": attempts.attempt_to_dict(new_att)}, False


def finalize(
    conn: sqlite3.Connection,
    attempt_id: str,
    *,
    actor_id: str,
    request_id: str,
    expected_revision: int,
    resolver: Resolver | None = None,
    machine_inputs: MachineInputs | None = None,
) -> tuple[dict, bool]:
    """READY → FINAL。(応答, 再送か)。全枠が判定済みでなければ 409（未判定を0で埋めない）。"""
    target = AttemptState.FINAL
    body_sha = _transition_body_sha(attempt_id, target)
    att, replay = _replay_or_none(conn, attempt_id, target=target, request_id=request_id, body_sha=body_sha, actor_id=actor_id)
    if replay is not None:
        return {**(replay["response"] or {}), "attempt": replay["attempt"]}, True
    if not attempts.is_course_professor(conn, att.course_id, actor_id):
        raise Forbidden("確定できるのはコースの教授だけ")
    if att.state != AttemptState.READY:
        raise StateConflict(f"{att.state.value} から FINAL へは遷移できない")
    state = current_grade(conn, attempt_id, resolver=resolver, machine_inputs=machine_inputs)
    # 確定の条件は finalize_blockers の1か所で決める（review_view の can_finalize も同じ関数を使う）
    blockers = _finalize_checks(conn, att, state)
    if blockers:
        raise StateConflict(blockers[0][1])
    sql, params, grade_id = _grade_effect(conn, attempt_id, state, grade_state="final", finalized_by=actor_id)
    response = {"grade_id": grade_id, "grade": grade_json(state["grade"])}
    new_att = attempts.transition(
        conn, attempt_id, to_state=target, expected_revision=expected_revision, request_id=request_id,
        body_sha=body_sha, actor_id=actor_id, effects=[(sql, params)], response=response,
    )
    return {**response, "attempt": attempts.attempt_to_dict(new_att)}, False


_GRADE_KEYS = ("slots", "p1", "p2", "total")


def _latest_ready(conn: sqlite3.Connection, attempt_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM grades WHERE attempt_id=? AND state='ready' ORDER BY rowid DESC LIMIT 1", (attempt_id,)
    ).fetchone()


def _same_as_latest_ready(conn: sqlite3.Connection, attempt_id: str, state: Mapping) -> bool:
    row = _latest_ready(conn, attempt_id)
    if row is None:
        return False
    stored = json.loads(row["components_json"])
    now = grade_json(state["grade"])
    return all(stored.get(k) == now[k] for k in _GRADE_KEYS)


def refresh_ready(
    conn: sqlite3.Connection,
    attempt_id: str,
    *,
    actor_id: str,
    resolver: Resolver | None = None,
    machine_inputs: MachineInputs | None = None,
) -> tuple[dict, bool]:
    """READY のまま、今の記録で成績と M8 を取り直す（P3-4）。(応答, 変化なしか)。

    READY では機械の枠が未判定でもよいので、READY のあとに Run が揃えば M8 の②が算出できるようになる。
    成績が最新の READY の行と同じで M8 もあれば何も書かない。違えば成績（state='ready'）と M8 を追記する。
    """
    resp, _ = _refresh(conn, attempt_id, actor_id=actor_id, resolver=resolver, machine_inputs=machine_inputs, idem=None)
    return {k: resp[k] for k in ("grade_id", "m8")}, resp["unchanged"]


REFRESH_OPERATION = "grading.refresh_ready"


def refresh_ready_request(
    conn: sqlite3.Connection,
    attempt_id: str,
    *,
    actor_id: str,
    request_id: str,
    expected_revision: int,
    resolver: Resolver | None = None,
    machine_inputs: MachineInputs | None = None,
) -> tuple[dict, bool]:
    """HTTP 向けの refresh_ready。X-Request-Id で冪等、If-Match の revision を照合する。(応答, 再送か)。

    応答は {"grade_id", "m8", "unchanged", "attempt_id"}。取り直しは Attempt の revision を進めない。
    """
    body_sha = request_body_sha({"operation": REFRESH_OPERATION, "attempt_id": attempt_id})
    replay = attempts.find_replay(conn, attempt_id, request_id, body_sha, actor_id=actor_id, operation=REFRESH_OPERATION)
    if replay is not None:
        return replay["response"], True
    return _refresh(conn, attempt_id, actor_id=actor_id, resolver=resolver, machine_inputs=machine_inputs,
                    idem=(request_id, body_sha, expected_revision))


def _refresh(conn, attempt_id: str, *, actor_id: str, resolver, machine_inputs, idem) -> tuple[dict, bool]:
    """(応答, 再送か)。idem = (request_id, body_sha, expected_revision) か None。"""
    att = attempts.get_attempt(conn, attempt_id)
    if not attempts.is_course_professor(conn, att.course_id, actor_id):
        raise Forbidden("成績を取り直せるのはコースの教授だけ")
    if idem is not None and att.revision != idem[2]:
        raise RevisionConflict(f"revision が一致しない（現在 {att.revision}）")
    if att.state != AttemptState.READY:
        raise StateConflict(f"{att.state.value} では成績を取り直せない（READY だけ）")
    if conn.in_transaction:
        raise RuntimeError("refresh_ready は取引の外から呼ぶ")
    state = current_grade(conn, attempt_id, resolver=resolver, machine_inputs=machine_inputs)
    latest = _latest_ready(conn, attempt_id)
    unchanged = latest is not None and _same_as_latest_ready(conn, attempt_id, state) \
        and m8_mod.m8_result(conn, attempt_id, latest["grade_id"]) is not None
    if unchanged:
        grade_id, writes = latest["grade_id"], []
    else:
        ev = get_exam_version(conn, att.exam_version_id)
        m8 = m8_mod.compute(conn, attempt_id, state["grade"], ev.manifest.get("rules") or {})
        sql, params, grade_id = _grade_effect(conn, attempt_id, state, grade_state="ready", finalized_by=None)
        writes = [
            (sql, params),
            m8_mod.m8_effect(attempt_id, grade_id, m8),
            ("INSERT INTO audit_events(event_id, actor_id, action, target, payload_json, server_time_utc)"
             " VALUES (?,?,?,?,?,?)",
             (new_id("ev_"), actor_id, "grade.refresh_ready", attempt_id,
              canonical.dumps({"grade_id": grade_id}).decode("utf-8"), utc_now())),
        ]
    if not writes and idem is None:
        return {"grade_id": grade_id, "m8": m8_mod.m8_result(conn, attempt_id, grade_id), "unchanged": True,
                "attempt_id": attempt_id}, False
    conn.execute("BEGIN IMMEDIATE")
    try:
        if idem is not None:
            replay = attempts.find_replay(conn, attempt_id, idem[0], idem[1], actor_id=actor_id, operation=REFRESH_OPERATION)
            if replay is not None:
                conn.execute("ROLLBACK")
                return replay["response"], True
        if attempts.get_attempt(conn, attempt_id).revision != att.revision:
            raise StateConflict("取り直しの途中で Attempt が変わった")
        for sql, params in writes:
            conn.execute(sql, params)
        response = {"grade_id": grade_id, "m8": m8_mod.m8_result(conn, attempt_id, grade_id),
                    "unchanged": unchanged, "attempt_id": attempt_id}
        if idem is not None:
            stored = {"response": response, "actor_id": actor_id, "operation": REFRESH_OPERATION}
            conn.execute("INSERT INTO idempotency(scope, request_id, body_sha, response_json) VALUES (?,?,?,?)",
                         (attempt_id, idem[0], idem[1], json.dumps(stored, ensure_ascii=False)))
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return response, False


def final_grade(conn: sqlite3.Connection, attempt_id: str) -> dict | None:
    """確定した成績（components_json）。無ければ None。"""
    rows = conn.execute(
        "SELECT * FROM grades WHERE attempt_id=? AND state='final' AND finalized_by IS NOT NULL ORDER BY rowid DESC LIMIT 1",
        (attempt_id,),
    ).fetchall()
    if not rows:
        return None
    row = rows[0]
    return {
        "grade_id": row["grade_id"],
        "finalized_by": row["finalized_by"],
        "finalized_at_utc": row["finalized_at_utc"],
        "components": json.loads(row["components_json"]),
    }
