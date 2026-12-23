"""RubricAmendment：正解鍵の公開後の別解・訂正を、鍵を上書きせず追記して再採点する（設計 §3.1・§5、P3-4）。

    plan(conn, exam_version_id, body, *, actor_id, resolver=None) -> RecalcPlan     書かない（教授の確認用）
    amend(conn, exam_version_id, body, *, actor_id, request_id, expected_count, resolver=None) -> (dict, 再送か)
    recalc(conn, amendment_id, *, actor_id, resolver=None, machine_inputs=None) -> dict
    get_amendment(conn, amendment_id) -> dict
    list_amendments(conn, exam_version_id) -> list[dict]
    notices(conn, attempt_id, *, for_student) -> list[dict]

対象の設問は今は M5（item_id "M5:<公開したカード>"）だけ。受理の形は {"change_keys": [...], "keep_keys": [...]}
で、ID は提示した選択肢の全集合の中、2つの集合は交わらない。ほかの item_id は 422。

流れ
1. 教授が plan で影響対象（同じ ExamVersion で予測を出した答案。FINAL を含む）の数と、答案ごとの M5 の
   新旧を確かめる。応答の plan_sha が、確かめた計画の指紋になる。
2. 教授が amend に plan_sha を付けて承認する。計画が変わっていれば 409。rubric_amendments に1行と監査を
   同じ取引で書く。X-Request-Id で冪等、If-Match はその ExamVersion の追記の数。
3. recalc が対象を1件ずつ同じ鍵で再計算する（attempt_id + amendment_id で冪等。失敗した答案は未完として
   残し、呼び直すと続きから再試行する）。
   - READY：成績（state='ready'、amendment_id 付き、前版の grade_id を参照）と M8 を同じ取引で追記する（P3-4）。
   - FINAL：確定点（state='final'、amendment_id 付き、前版の参照）と M8 を追記する。final_grade は最新の行を
     返すので、これが現行ポインタの更新になる。未判定の枠があれば書かずに未完にする（旧確定点を飛ばさない）。
   - それより前（REVISING〜ORAL_PENDING）：成績の行はまだ無い。今の成績は新しい鍵で計算される。通知だけ残す。
   - M9 は引き直さない。新しい M8 での区分と保存済みの区分が違えば m9.needs_review を立て、教授の確認に回す。
   - 全対象の本人への通知（改訂理由・新旧・異議の窓口。点が変わらない場合も）を監査に残し、notices で読む。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Mapping

from n1.change import prediction as prediction_mod
from n1.change.materials import Resolver
from n1.contracts import (AttemptState, Forbidden, IdempotencyConflict, InvalidRequest, NotFound, RevisionConflict,
                          StateConflict)
from n1.core import attempts, canonical
from n1.core.db import new_id, utc_now
from n1.core.manifest import get_exam_version
from n1.grading import grade as grade_mod
from n1.grading import keys as keys_mod
from n1.grading import m8 as m8_mod
from n1.grading import m9 as m9_mod
from n1.grading.amend_targets import amend_scope, frozen_targets, recalc_scope  # noqa: F401（再公開）
from n1.grading._store import request_body_sha
from n1.grading.score import fraction_json, pending_slots

OPERATION = "rubric.amend"
RECALC_OPERATION = "rubric.recalc"
NOTICE_ACTION = "grade.amend_notice"
MAX_REASON_CHARS = 4000
APPEAL = "異議はコースの教授に申し出る"
_BODY_KEYS = {"item_id", "new_acceptance", "reason"}

ACTION_READY, ACTION_FINAL, ACTION_LIVE = "regrade_ready", "regrade_final", "live"


def amendment_count(conn: sqlite3.Connection, exam_version_id: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM rubric_amendments WHERE exam_version_id=?", (exam_version_id,)).fetchone()[0]


def _require_professor(conn: sqlite3.Connection, exam_version_id: str, actor_id: str):
    ev = get_exam_version(conn, exam_version_id)
    if not attempts.is_course_professor(conn, ev.course_id, actor_id):
        raise Forbidden("鍵の追記と再計算はコースの教授だけ")
    return ev


# ---------------------------------------------------------------- 入力

def _id_list(raw: Any, name: str, options: list[str]) -> list[str]:
    if not isinstance(raw, list) or any(not isinstance(x, str) for x in raw):
        raise InvalidRequest(f"new_acceptance.{name} は ID の文字列の配列")
    unknown = sorted({x for x in raw if x not in options})
    if unknown:
        raise InvalidRequest(f"new_acceptance.{name} に提示していない ID: {unknown}")
    if len(set(raw)) != len(raw):
        raise InvalidRequest(f"new_acceptance.{name} に重複がある")
    return [x for x in options if x in raw]


def _validate(body: Any, current: Mapping) -> dict:
    if not isinstance(body, Mapping):
        raise InvalidRequest("本文は JSON オブジェクト")
    extra = sorted(set(body) - _BODY_KEYS)
    if extra:
        raise InvalidRequest(f"未知の項目: {extra}")
    if body.get("item_id") != current["item_id"]:
        raise InvalidRequest(f"追記できる設問は {current['item_id']}（公開したカードの M5）だけ")
    acc = body.get("new_acceptance")
    if not isinstance(acc, Mapping) or set(acc) != {"change_keys", "keep_keys"}:
        raise InvalidRequest("new_acceptance は {change_keys, keep_keys}")
    options = current["options_presented"]
    new = {"change_keys": _id_list(acc["change_keys"], "change_keys", options),
           "keep_keys": _id_list(acc["keep_keys"], "keep_keys", options)}
    both = sorted(set(new["change_keys"]) & set(new["keep_keys"]))
    if both:
        raise InvalidRequest(f"変更キーと維持キーの両方にある ID: {both}")
    old = {"change_keys": list(current["change_keys"]), "keep_keys": list(current["keep_keys"])}
    if {k: set(v) for k, v in new.items()} == {k: set(v) for k, v in old.items()}:
        raise InvalidRequest("今の鍵と同じ（追記する差分がない）")
    reason = body.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise InvalidRequest("reason（改訂理由）が要る")
    if len(reason) > MAX_REASON_CHARS:
        raise InvalidRequest(f"reason が長すぎる（{MAX_REASON_CHARS} 字まで）")
    return {"item_id": current["item_id"], "old": old, "new": new, "reason": reason}


def _diff(old: Mapping, new: Mapping) -> dict:
    return {k: {"added": [x for x in new[k] if x not in old[k]], "removed": [x for x in old[k] if x not in new[k]]}
            for k in ("change_keys", "keep_keys")}


# ---------------------------------------------------------------- 計画

def _targets(conn: sqlite3.Connection, exam_version_id: str) -> list[sqlite3.Row]:
    """予測を出した答案（FINAL を含む）。予測が無い答案は M5 の鍵に影響されない。"""
    return conn.execute(
        "SELECT a.attempt_id, a.state FROM attempts a WHERE a.exam_version_id=?"
        " AND EXISTS (SELECT 1 FROM predictions p WHERE p.attempt_id=a.attempt_id) ORDER BY a.attempt_id",
        (exam_version_id,),
    ).fetchall()


def _action(state: str) -> str:
    if state == AttemptState.READY.value:
        return ACTION_READY
    if state == AttemptState.FINAL.value:
        return ACTION_FINAL
    return ACTION_LIVE


def _plan(conn: sqlite3.Connection, exam_version_id: str, body: Any, resolver: Resolver | None) -> dict:
    current = keys_mod.effective_prediction_keys(conn, exam_version_id, resolver)
    clean = _validate(body, current)
    targets = []
    for row in _targets(conn, exam_version_id):
        pred = prediction_mod.get_prediction(conn, row["attempt_id"])
        before = keys_mod.m5_points(pred, current)["total"]
        after = keys_mod.m5_points(pred, {**current, **clean["new"]})["total"]
        targets.append({"attempt_id": row["attempt_id"], "state": row["state"], "action": _action(row["state"]),
                        "m5_old": fraction_json(before), "m5_new": fraction_json(after), "changed": before != after})
    by_action: dict[str, int] = {}
    for t in targets:
        by_action[t["action"]] = by_action.get(t["action"], 0) + 1
    out = {
        "exam_version_id": exam_version_id,
        "item_id": clean["item_id"],
        "parent_key_version": keys_mod.key_version(conn, exam_version_id, resolver),
        "old_acceptance": clean["old"],
        "new_acceptance": clean["new"],
        "diff": _diff(clean["old"], clean["new"]),
        "reason": clean["reason"],
        "targets": targets,
        "counts": {"targets": len(targets), "changed": sum(t["changed"] for t in targets), "by_action": by_action},
    }
    out["plan_sha"] = canonical.sha256(out)
    return out


def plan(conn: sqlite3.Connection, exam_version_id: str, body: Any, *, actor_id: str,
         resolver: Resolver | None = None) -> dict:
    """RecalcPlan（書かない）。影響対象と M5 の新旧、鍵の差分、plan_sha。"""
    _require_professor(conn, exam_version_id, actor_id)
    return _plan(conn, exam_version_id, body, resolver)


# ---------------------------------------------------------------- 承認（追記）

def _record_sha(record: Mapping) -> str:
    return canonical.sha256({k: record[k] for k in (
        "amendment_id", "exam_version_id", "parent_key_version", "item_id", "old_acceptance", "new_acceptance",
        "reason", "approved_by", "approved_at_utc")})


def amend(
    conn: sqlite3.Connection,
    exam_version_id: str,
    body: Any,
    *,
    actor_id: str,
    request_id: str,
    expected_count: int,
    resolver: Resolver | None = None,
) -> tuple[dict, bool]:
    """教授が確かめた計画（body.plan_sha）を承認し、RubricAmendment を1行追記する。(応答, 再送か)。

    応答は {"amendment": {...}, "plan": RecalcPlan}。再計算は recalc で行う。
    """
    _require_professor(conn, exam_version_id, actor_id)
    if conn.in_transaction:
        raise RuntimeError("amend は取引の外から呼ぶ")
    if not isinstance(body, Mapping):
        raise InvalidRequest("本文は JSON オブジェクト")
    body_sha = request_body_sha({"operation": OPERATION, "exam_version_id": exam_version_id, "body": dict(body)})
    scope = amend_scope(exam_version_id)
    replay = attempts.find_replay(conn, scope, request_id, body_sha, actor_id=actor_id, operation=OPERATION)
    if replay is not None:
        return replay["response"], True
    plan_sha = body.get("plan_sha")
    if not isinstance(plan_sha, str) or not plan_sha:
        raise InvalidRequest("plan_sha（確かめた計画の指紋）が要る")
    if expected_count != amendment_count(conn, exam_version_id):
        raise RevisionConflict(f"追記の数が一致しない（現在 {amendment_count(conn, exam_version_id)}）")
    current = _plan(conn, exam_version_id, {k: v for k, v in body.items() if k != "plan_sha"}, resolver)
    if current["plan_sha"] != plan_sha:
        raise StateConflict("確かめた計画と今の計画が違う（対象・鍵が変わった）。計画を取り直す")
    conn.execute("BEGIN IMMEDIATE")
    try:
        replay = attempts.find_replay(conn, scope, request_id, body_sha, actor_id=actor_id, operation=OPERATION)
        if replay is not None:
            conn.execute("ROLLBACK")
            return replay["response"], True
        if amendment_count(conn, exam_version_id) != expected_count:
            raise RevisionConflict("承認の途中で別の追記が入った")
        # 書き込み取引の中で計画を取り直して照合する（確かめたあとに予測提出・READY 遷移が入った古い計画を承認しない）
        current = _plan(conn, exam_version_id, {k: v for k, v in body.items() if k != "plan_sha"}, resolver)
        if current["plan_sha"] != plan_sha:
            raise StateConflict("確かめた計画と今の計画が違う（対象・状態が変わった）。計画を取り直す")
        record = {
            "amendment_id": new_id("amd_"),
            "exam_version_id": exam_version_id,
            "parent_key_version": current["parent_key_version"],
            "item_id": current["item_id"],
            "old_acceptance": current["old_acceptance"],
            "new_acceptance": current["new_acceptance"],
            "reason": current["reason"],
            "approved_by": actor_id,
            "approved_at_utc": utc_now(),
        }
        record["sha256"] = _record_sha(record)
        response = {"amendment": record, "plan": current}
        conn.execute(
            "INSERT INTO rubric_amendments(amendment_id, exam_version_id, parent_key_version, item_id,"
            " old_acceptance_json, new_acceptance_json, reason, approved_by, approved_at_utc, sha256)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (record["amendment_id"], exam_version_id, record["parent_key_version"], record["item_id"],
             canonical.dumps(record["old_acceptance"]).decode("utf-8"),
             canonical.dumps(record["new_acceptance"]).decode("utf-8"),
             record["reason"], actor_id, record["approved_at_utc"], record["sha256"]),
        )
        # 承認時の対象を固定する（再計算・進捗・通知はこの集合だけを使う）
        for t in current["targets"]:
            conn.execute(
                "INSERT INTO rubric_amendment_targets(amendment_id, attempt_id, state, m5_old_json, m5_new_json, changed)"
                " VALUES (?,?,?,?,?,?)",
                (record["amendment_id"], t["attempt_id"], t["state"],
                 canonical.dumps(t["m5_old"]).decode("utf-8"), canonical.dumps(t["m5_new"]).decode("utf-8"),
                 1 if t["changed"] else 0),
            )
        _audit(conn, actor_id, "rubric.amend", record["amendment_id"], {
            "exam_version_id": exam_version_id, "item_id": record["item_id"], "plan_sha": plan_sha,
            "parent_key_version": record["parent_key_version"], "counts": current["counts"],
            "sha256": record["sha256"],
        })
        stored = {"response": response, "actor_id": actor_id, "operation": OPERATION}
        conn.execute("INSERT INTO idempotency(scope, request_id, body_sha, response_json) VALUES (?,?,?,?)",
                     (scope, request_id, body_sha, json.dumps(stored, ensure_ascii=False)))
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return response, False


def _audit(conn: sqlite3.Connection, actor_id: str, action: str, target: str, payload: Mapping) -> None:
    conn.execute(
        "INSERT INTO audit_events(event_id, actor_id, action, target, payload_json, server_time_utc) VALUES (?,?,?,?,?,?)",
        (new_id("ev_"), actor_id, action, target, canonical.dumps(payload).decode("utf-8"), utc_now()),
    )


def get_amendment(conn: sqlite3.Connection, amendment_id: str) -> dict:
    row = conn.execute("SELECT exam_version_id FROM rubric_amendments WHERE amendment_id=?", (amendment_id,)).fetchone()
    if row is None:
        raise NotFound("RubricAmendment が見つからない")
    view = next(a for a in keys_mod.amendments(conn, row["exam_version_id"]) if a["amendment_id"] == amendment_id)
    view["sha256_ok"] = _record_sha(view) == view["sha256"]
    view["recalc"] = recalc_status(conn, amendment_id)
    view["recalc_requests"] = recalc_request_count(conn, amendment_id)   # POST recalc の If-Match に使う
    return view


def list_amendments(conn: sqlite3.Connection, exam_version_id: str) -> list[dict]:
    return keys_mod.amendments(conn, exam_version_id)


# ---------------------------------------------------------------- 再計算

def _done(conn: sqlite3.Connection, amendment_id: str) -> dict[str, dict]:
    rows = conn.execute("SELECT request_id, response_json FROM idempotency WHERE scope=?",
                        (recalc_scope(amendment_id),)).fetchall()
    return {r["request_id"]: json.loads(r["response_json"])["response"] for r in rows}


def recalc_status(conn: sqlite3.Connection, amendment_id: str) -> dict:
    """済んだ答案と、まだの答案（どちらも承認時に固定した対象の中だけ）。"""
    row = conn.execute("SELECT exam_version_id FROM rubric_amendments WHERE amendment_id=?", (amendment_id,)).fetchone()
    if row is None:
        raise NotFound("RubricAmendment が見つからない")
    done = _done(conn, amendment_id)
    pending = [t["attempt_id"] for t in frozen_targets(conn, amendment_id) if t["attempt_id"] not in done]
    return {"done": sorted(done), "pending": pending, "complete": not pending,
            "m9_review": sorted(a for a, r in done.items() if (r.get("m9") or {}).get("needs_review"))}


def _latest_grade(conn: sqlite3.Connection, attempt_id: str, state: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM grades WHERE attempt_id=? AND state=? ORDER BY rowid DESC LIMIT 1",
                        (attempt_id, state)).fetchone()


def _m9_diff(conn: sqlite3.Connection, attempt_id: str, m8_new: Mapping | None) -> dict:
    """M9 は引き直さない。新しい M8 での区分と保存済みの区分を並べ、違えば教授の確認に回す。"""
    cls = m9_mod.classification(conn, attempt_id)
    stored = cls["category"] if cls else None
    would_be = m9_mod.category_for(m8_new) if m8_new is not None else None
    placed = stored in (m9_mod.FLAG, m9_mod.SAMPLE)
    return {"stored": stored, "would_be": would_be, "batch_id": cls["batch_id"] if cls else None,
            "needs_review": bool(placed and would_be is not None and would_be != stored)}


def _scaled_m5(state: Mapping, m5: Mapping):
    """素点の M5（change・keep）に、成績と同じ配点の比をかけた点。"""
    rubric = state["rubric"]
    factors = rubric.factors(state["points"])
    if rubric.sub("p2_predict") is not None:       # v1：配点なし
        return m5["total"] * factors["p2_predict"]
    return m5["change"] * factors["p2_predict.change_set"] + m5["keep"] * factors["p2_predict.keep_set"]


def _recalc_one(conn, amendment: Mapping, target: Mapping, *, actor_id: str, resolver, machine_inputs) -> dict:
    """1件の再計算。書く行（成績・M8・通知・冪等）は同じ取引。

    鍵はこの改訂までの追記に固定する（後の改訂が承認済みでも、この改訂の計画どおりの点になる）。
    """
    attempt_id = target["attempt_id"]
    att = attempts.get_attempt(conn, attempt_id)
    action = _action(att.state.value)
    state = grade_mod.current_grade(conn, attempt_id, resolver=resolver, machine_inputs=machine_inputs,
                                    key_through=amendment["amendment_id"])
    if state["key_amendments"][-1:] != [amendment["amendment_id"]]:
        raise StateConflict("この追記までの鍵で計算できていない")
    m5_new = state["grade"]["slots"]["P2-PREDICT"]["value"]
    # 通知の M5 は新旧とも同じ配点を適用した点にする（旧だけ素点だと、配点しだいで減点が増点に見える）
    m5_old = _scaled_m5(state, keys_mod.m5_points(prediction_mod.get_prediction(conn, attempt_id),
                                                  amendment["old_acceptance"]))
    m5_changed = m5_old != m5_new
    result: dict[str, Any] = {"attempt_id": attempt_id, "action": action, "state": att.state.value,
                              "key_amendments": state["key_amendments"], "m5_new": fraction_json(m5_new),
                              "m5_old": fraction_json(m5_old), "m5_changed": m5_changed}
    writes: list[tuple[str, tuple]] = []
    m8_new = None
    if action in (ACTION_READY, ACTION_FINAL):
        prev = _latest_grade(conn, attempt_id, "ready" if action == ACTION_READY else "final")
        if prev is None:
            raise StateConflict("前版の成績の行がない")
        if action == ACTION_FINAL:
            missing = pending_slots(state["grade"])
            if missing:
                raise StateConflict("未判定の枠があるので確定点を書き換えない: " + "、".join(missing))
        prev_comp = json.loads(prev["components_json"])
        extra = {"amendment": {"amendment_id": amendment["amendment_id"], "supersedes_grade_id": prev["grade_id"]}}
        sql, params, grade_id = grade_mod._grade_effect(
            conn, attempt_id, state, grade_state="ready" if action == ACTION_READY else "final",
            finalized_by=actor_id if action == ACTION_FINAL else None,
            amendment_id=amendment["amendment_id"], extra=extra,
        )
        ev = get_exam_version(conn, att.exam_version_id)
        m8_new = m8_mod.compute(conn, attempt_id, state["grade"], ev.manifest.get("rules") or {})
        writes += [(sql, params), m8_mod.m8_effect(attempt_id, grade_id, m8_new)]
        new_comp = grade_mod.grade_json(state["grade"])
        result.update({
            "grade_id": grade_id,
            "prev_grade_id": prev["grade_id"],
            "supersedes_grade_id": prev["grade_id"],
            "total_old": prev_comp.get("total"),
            "total_new": new_comp["total"],
            "changed": prev_comp.get("total") != new_comp["total"],
            "m8": {k: m8_new[k] for k in ("format_gap", "delta")},
        })
    else:
        # 成績の行はまだ無い。今の成績は新しい鍵で計算される（READY のときに反映される）。
        # 通知には、承認時の計画の M5 の新旧と変更の有無を残す（公開できる時点で本人に見せる）
        result["changed"] = m5_changed
    result["m9"] = _m9_diff(conn, attempt_id, m8_new)
    return {"result": result, "writes": writes}


def _notice(amendment: Mapping, result: Mapping) -> dict:
    return {
        "amendment_id": amendment["amendment_id"],
        "item_id": amendment["item_id"],
        "reason": amendment["reason"],
        "old_acceptance": amendment["old_acceptance"],
        "new_acceptance": amendment["new_acceptance"],
        "action": result["action"],
        "total_old": result.get("total_old"),
        "total_new": result.get("total_new"),
        "changed": result.get("changed"),
        # 承認時の計画の M5 の新旧と、変更の有無（READY 前の答案でも残す。点が変わらない場合も説明できる）
        "m5_old": result.get("m5_old"),
        "m5_new": result.get("m5_new"),
        "m5_changed": result.get("m5_changed"),
        "appeal": APPEAL,
    }


def _require_earlier_done(conn: sqlite3.Connection, exam_version_id: str, amendment_id: str) -> dict:
    """先の改訂の再計算が終わるまで、後の改訂は再計算できない（鍵の適用順と、答案ごとの前版の連鎖を守る）。"""
    all_amendments = keys_mod.amendments(conn, exam_version_id)
    amendment = next(a for a in all_amendments if a["amendment_id"] == amendment_id)
    for earlier in all_amendments:
        if earlier["amendment_id"] == amendment_id:
            break
        if not recalc_status(conn, earlier["amendment_id"])["complete"]:
            raise StateConflict(f"先の改訂 {earlier['amendment_id']} の再計算が終わっていない")
    return amendment


def recalc(
    conn: sqlite3.Connection,
    amendment_id: str,
    *,
    actor_id: str,
    resolver: Resolver | None = None,
    machine_inputs: grade_mod.MachineInputs | None = None,
) -> dict:
    """影響対象を同じ鍵で再計算する。済んだ答案は飛ばし（attempt_id + amendment_id で冪等）、失敗は未完に残す。

    応答は {"amendment_id", "results": [...], "failed": [{attempt_id, reason}], "complete", "m9_review"}。
    """
    row = conn.execute("SELECT exam_version_id FROM rubric_amendments WHERE amendment_id=?", (amendment_id,)).fetchone()
    if row is None:
        raise NotFound("RubricAmendment が見つからない")
    exam_version_id = row["exam_version_id"]
    _require_professor(conn, exam_version_id, actor_id)
    if conn.in_transaction:
        raise RuntimeError("recalc は取引の外から呼ぶ")
    amendment = _require_earlier_done(conn, exam_version_id, amendment_id)
    scope = recalc_scope(amendment_id)
    results, failed = [], []
    for target in frozen_targets(conn, amendment_id):
        attempt_id = target["attempt_id"]
        done = _done(conn, amendment_id).get(attempt_id)
        if done is not None:
            results.append({**done, "replayed": True})
            continue
        try:
            one = _recalc_one(conn, amendment, target, actor_id=actor_id, resolver=resolver,
                              machine_inputs=machine_inputs)
        except (StateConflict, NotFound, InvalidRequest) as exc:
            failed.append({"attempt_id": attempt_id, "reason": str(exc)})
            continue
        result = one["result"]
        conn.execute("BEGIN IMMEDIATE")
        try:
            if conn.execute("SELECT 1 FROM idempotency WHERE scope=? AND request_id=?", (scope, attempt_id)).fetchone():
                conn.execute("ROLLBACK")
                results.append({**_done(conn, amendment_id)[attempt_id], "replayed": True})
                continue
            if attempts.get_attempt(conn, attempt_id).state.value != result["state"]:
                raise StateConflict("再計算の途中で Attempt の状態が変わった")
            if result["action"] in (ACTION_READY, ACTION_FINAL):
                # 前版として読んだ成績が今も最新か（別の接続が先に書いた結果を、古い前版のまま上書きしない）
                latest = _latest_grade(conn, attempt_id, "ready" if result["action"] == ACTION_READY else "final")
                if latest is None or latest["grade_id"] != result["prev_grade_id"]:
                    raise StateConflict("再計算の途中で成績が更新された（前版が最新ではない）")
            for sql, params in one["writes"]:
                conn.execute(sql, params)
            # 本人への通知（改訂理由・新旧・異議の窓口。点が変わらなくても残す）
            _audit(conn, actor_id, NOTICE_ACTION, attempt_id, _notice(amendment, result))
            stored = {"response": result, "actor_id": actor_id, "operation": RECALC_OPERATION}
            conn.execute("INSERT INTO idempotency(scope, request_id, body_sha, response_json) VALUES (?,?,?,?)",
                         (scope, attempt_id, amendment["sha256"], json.dumps(stored, ensure_ascii=False)))
            conn.execute("COMMIT")
        except StateConflict as exc:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            failed.append({"attempt_id": attempt_id, "reason": str(exc)})
            continue
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        results.append({**result, "replayed": False})
    status = recalc_status(conn, amendment_id)
    conn.execute("BEGIN IMMEDIATE")
    try:
        _audit(conn, actor_id, RECALC_OPERATION, amendment_id, {
            "done": len(status["done"]), "failed": [f["attempt_id"] for f in failed], "complete": status["complete"],
        })
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return {"amendment_id": amendment_id, "results": results, "failed": failed,
            "complete": status["complete"], "m9_review": status["m9_review"]}


RECALC_REQUEST_OPERATION = "rubric.recalc_request"


def recalc_request_scope(amendment_id: str) -> str:
    return f"amend_recalc_req:{amendment_id}"


def recalc_request_count(conn: sqlite3.Connection, amendment_id: str) -> int:
    """この改訂へ出した再計算の要求の数（If-Match の版）。確保した要求（recalc_claims）と、
    確保の表ができる前に完了した要求（idempotency の行）を、要求 ID で重ねずに数える。
    答案単位の冪等（recalc_scope）とは別に数える。"""
    return conn.execute(
        "SELECT COUNT(*) FROM (SELECT request_id FROM recalc_claims WHERE amendment_id=?"
        " UNION SELECT request_id FROM idempotency WHERE scope=?)",
        (amendment_id, recalc_request_scope(amendment_id))).fetchone()[0]


def _claim_recalc(conn: sqlite3.Connection, amendment_id: str, scope: str, request_id: str, body_sha: str, *,
                  actor_id: str, expected_count: int) -> dict | None:
    """要求 ID と版を、成績・通知を書く前に1つの取引で確保する。完了済みの応答があれば返す（再送）。

    - 同じ要求 ID の確保が残っていれば、再開（実行者と本文が同じときだけ）。
    - 新しい要求 ID は、If-Match が今の要求の数と一致するときだけ確保できる。並行した別の要求が先に
      確保していれば 409（何も書かない）。
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        replay = attempts.find_replay(conn, scope, request_id, body_sha, actor_id=actor_id,
                                      operation=RECALC_REQUEST_OPERATION)
        if replay is not None:
            conn.execute("ROLLBACK")
            return replay
        claim = conn.execute("SELECT body_sha, actor_id FROM recalc_claims WHERE amendment_id=? AND request_id=?",
                             (amendment_id, request_id)).fetchone()
        if claim is not None:
            if claim["actor_id"] != actor_id:
                raise Forbidden("この X-Request-Id は別の利用者の要求で使われている")
            if claim["body_sha"] != body_sha:
                raise IdempotencyConflict("同じ X-Request-Id で本文が異なる")
        else:
            count = recalc_request_count(conn, amendment_id)
            if count != expected_count:
                raise RevisionConflict(f"再計算の要求の数が一致しない（現在 {count}）")
            conn.execute("INSERT INTO recalc_claims(amendment_id, request_id, seq, body_sha, actor_id) VALUES (?,?,?,?,?)",
                         (amendment_id, request_id, count + 1, body_sha, actor_id))
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return None


def recalc_request(
    conn: sqlite3.Connection,
    amendment_id: str,
    body: Any,
    *,
    actor_id: str,
    request_id: str,
    expected_count: int,
    resolver: Resolver | None = None,
    machine_inputs: grade_mod.MachineInputs | None = None,
) -> tuple[dict, bool]:
    """HTTP 向けの再計算（interfaces §8）。X-Request-Id で冪等、If-Match は要求の数。(応答, 再送か)。

    要求 ID と版は、成績・通知を書く前に確保する（recalc_claims）。並行した別の要求は 409 で何も書かない。
    確保したあとに止まった要求は、同じ要求 ID の再送で続きから再開する（答案ごとの冪等で二重に書かない）。
    再送は版の照合より先に返す。答案ごとの再試行（recalc）は、新しい要求 ID と新しい版で行う。
    """
    row = conn.execute("SELECT exam_version_id FROM rubric_amendments WHERE amendment_id=?", (amendment_id,)).fetchone()
    if row is None:
        raise NotFound("RubricAmendment が見つからない")
    _require_professor(conn, row["exam_version_id"], actor_id)
    if conn.in_transaction:
        raise RuntimeError("recalc_request は取引の外から呼ぶ")
    scope = recalc_request_scope(amendment_id)
    body_sha = request_body_sha({"operation": RECALC_REQUEST_OPERATION, "amendment_id": amendment_id, "body": body})
    replay = attempts.find_replay(conn, scope, request_id, body_sha, actor_id=actor_id, operation=RECALC_REQUEST_OPERATION)
    if replay is not None:
        return replay["response"], True
    _require_earlier_done(conn, row["exam_version_id"], amendment_id)    # 何も書かない前提の失敗では版を使わない
    replay = _claim_recalc(conn, amendment_id, scope, request_id, body_sha, actor_id=actor_id,
                           expected_count=expected_count)
    if replay is not None:
        return replay["response"], True
    response = recalc(conn, amendment_id, actor_id=actor_id, resolver=resolver, machine_inputs=machine_inputs)
    conn.execute("BEGIN IMMEDIATE")
    try:
        replay = attempts.find_replay(conn, scope, request_id, body_sha, actor_id=actor_id,
                                      operation=RECALC_REQUEST_OPERATION)
        if replay is not None:
            conn.execute("ROLLBACK")
            return replay["response"], True
        stored = {"response": response, "actor_id": actor_id, "operation": RECALC_REQUEST_OPERATION}
        conn.execute("INSERT INTO idempotency(scope, request_id, body_sha, response_json) VALUES (?,?,?,?)",
                     (scope, request_id, body_sha, json.dumps(stored, ensure_ascii=False)))
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return response, False


# ---------------------------------------------------------------- 通知

def notices(conn: sqlite3.Connection, attempt_id: str, *, for_student: bool) -> list[dict]:
    """答案への改訂の通知（記録順）。

    本人向けは FINAL の後だけ点と鍵の新旧を入れる。確定前は改訂理由と異議の窓口だけにし、点も鍵も見せない
    （まだ予測を出していない他の学生へ鍵が漏れないようにする）。
    """
    att = attempts.get_attempt(conn, attempt_id)
    rows = conn.execute(
        "SELECT payload_json, server_time_utc FROM audit_events WHERE target=? AND action=? ORDER BY rowid",
        (attempt_id, NOTICE_ACTION),
    ).fetchall()
    out = []
    for r in rows:
        n = {**json.loads(r["payload_json"]), "notified_at_utc": r["server_time_utc"]}
        if for_student and att.state != AttemptState.FINAL:
            n["total_old"] = n["total_new"] = n["changed"] = None
            n["m5_old"] = n["m5_new"] = n["m5_changed"] = None
            n["old_acceptance"] = n["new_acceptance"] = None
        out.append(n)
    return out
