"""影響予測（CHANGE_OPEN → REVISING）と M5 の採点（設計 §3.2・§5）。

入力（POST の本文）
    {"change_set": ["R3", ...], "keep_set": ["A8", ...],
     "none_change": false, "none_keep": false,
     "reasons": {"change": "…", "keep": "…", "R3": "…"}}
- 集合の要素は、そのカードで提示した選択肢の全集合（台帳の options_presented）の ID。
- 「なし」は none_change / none_keep を true にした明示選択のときだけ。空の集合だけでは 422。
- 未知の ID、集合の中の重複、両方の集合への所属、「なし」と要素の併記は 422。
- 理由は 1 つ以上要る。キーは枠全体の理由（change・keep）か、提示した選択肢の ID（ID ごとの理由）。
  未知のキー、空白だけ、4000 字を超えるものは 422。
予測は改訂開始前に固定する。学生への応答に鍵・点を入れない。

Python の入口は 2 つ。HTTP は本文の dict を渡す submit_prediction_body、L6 の UI は
集合を引数で渡す submit_prediction（Attempt を返す）。どちらも同じ検証と同じ冪等の記録を通る。
"""

from __future__ import annotations

import json
import sqlite3
from fractions import Fraction
from typing import Any, Iterable, Mapping

from n1.change import publication as release_mod
from n1.change.eligibility import ledger_keys
from n1.change.materials import ExamMaterials, Resolver
from n1.change.public_labels import public_labels
from n1.contracts import Attempt, AttemptState, Forbidden, InvalidRequest, StateConflict
from n1.core import attempts, canonical
from n1.core.db import new_id, utc_now
from n1.core.manifest import get_exam_version

M5_EACH = 5
MAX_REASON_CHARS = 4000
_BODY_KEYS = {"change_set", "keep_set", "none_change", "none_keep", "reasons"}
REASON_SLOTS = {"change", "keep"}  # 枠全体の理由。選択肢の ID（R1… / A1…）とは重ならない


# ---------------------------------------------------------------- 採点

def jaccard_points(selected: Iterable[str], key: Iterable[str], each: int = M5_EACH) -> Fraction:
    """each × |S∩K| / |S∪K|。双方空なら満点、片方だけ空なら 0。"""
    s, k = set(selected), set(key)
    if not s and not k:
        return Fraction(each)
    if not s or not k:
        return Fraction(0)
    return Fraction(each * len(s & k), len(s | k))


def score_prediction(
    selected_change: Iterable[str],
    selected_keep: Iterable[str],
    key_change: Iterable[str],
    key_keep: Iterable[str],
) -> tuple[Fraction, Fraction]:
    """M5：(変更の枠の点, 維持の枠の点)。各 5 点（interfaces §7）。"""
    return jaccard_points(selected_change, key_change), jaccard_points(selected_keep, key_keep)


def fraction_json(value: Fraction) -> dict:
    return {"num": value.numerator, "den": value.denominator}


# ---------------------------------------------------------------- 入力の検証

def _id_list(body: Mapping, name: str, options: list[str]) -> list[str]:
    raw = body.get(name, [])
    if not isinstance(raw, list) or any(not isinstance(x, str) for x in raw):
        raise InvalidRequest(f"{name} は ID の文字列の配列")
    unknown = sorted({x for x in raw if x not in options})
    if unknown:
        raise InvalidRequest(f"{name} に未知の ID: {unknown}")
    if len(set(raw)) != len(raw):
        raise InvalidRequest(f"{name} に重複がある")
    return [x for x in options if x in raw]  # 提示順に正規化


def _none_flag(body: Mapping, name: str) -> bool:
    value = body.get(name, False)
    if not isinstance(value, bool):
        raise InvalidRequest(f"{name} は真偽値")
    return value


def validate(body: Any, options: list[str]) -> dict:
    """本文を検証し、正規化した {change_set, keep_set, reasons} を返す。不正は InvalidRequest（422）。"""
    if not isinstance(body, dict):
        raise InvalidRequest("本文は JSON オブジェクト")
    extra = sorted(set(body) - _BODY_KEYS)
    if extra:
        raise InvalidRequest(f"未知の項目: {extra}")
    change = _id_list(body, "change_set", options)
    keep = _id_list(body, "keep_set", options)
    for items, flag_name in ((change, "none_change"), (keep, "none_keep")):
        flag = _none_flag(body, flag_name)
        if not items and not flag:
            raise InvalidRequest(f"集合が空。「なし」なら {flag_name}: true を明示する")
        if items and flag:
            raise InvalidRequest(f"{flag_name} と ID の指定が両立しない")
    both = sorted(set(change) & set(keep))
    if both:
        raise InvalidRequest(f"両方の集合に入っている ID: {both}")
    reasons = body.get("reasons")
    if not isinstance(reasons, dict) or not reasons:
        raise InvalidRequest("reasons に理由を 1 つ以上書く")
    unknown = sorted(set(reasons) - REASON_SLOTS - set(options))
    if unknown:
        raise InvalidRequest(f"reasons に未知のキー: {unknown}")
    for slot, text in reasons.items():
        if not isinstance(text, str) or not text.strip():
            raise InvalidRequest(f"reasons.{slot} が空")
        if len(text) > MAX_REASON_CHARS:
            raise InvalidRequest(f"reasons.{slot} が長すぎる（{MAX_REASON_CHARS} 字まで）")
    return {"change_set": change, "keep_set": keep, "reasons": dict(reasons)}


# ---------------------------------------------------------------- 提出

OPERATION = attempts.operation_name(AttemptState.REVISING)


def get_prediction(conn: sqlite3.Connection, attempt_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM predictions WHERE attempt_id=? ORDER BY submitted_at_utc, prediction_id LIMIT 1", (attempt_id,)
    ).fetchone()
    if row is None:
        return None
    return {
        "prediction_id": row["prediction_id"],
        "attempt_id": row["attempt_id"],
        "change_release_id": row["change_release_id"],
        "change_set": json.loads(row["change_set_json"]),
        "keep_set": json.loads(row["keep_set_json"]),
        "reasons": json.loads(row["reasons_json"]) if row["reasons_json"] else None,
        "answer_key_version": row["answer_key_version"],
        "submitted_at_utc": row["submitted_at_utc"],
    }


def is_prediction_fixed(conn: sqlite3.Connection, attempt_id: str) -> bool:
    """予測が確定しているか。Part 2 の生成・改訂・実行結果・鍵を開ける前に他層が確かめる（設計 §3.2）。"""
    return conn.execute("SELECT 1 FROM predictions WHERE attempt_id=?", (attempt_id,)).fetchone() is not None


def require_prediction_fixed(conn: sqlite3.Connection, attempt_id: str) -> None:
    if not is_prediction_fixed(conn, attempt_id):
        raise StateConflict("影響予測が確定するまで Part 2 は開けない")


def _options_for(conn: sqlite3.Connection, attempt_id: str, resolver: Resolver | None) -> tuple[dict, list[str], dict]:
    att = attempts.get_attempt(conn, attempt_id)
    rel = release_mod.get_release(conn, att.exam_version_id)
    if rel is None:
        raise StateConflict("変更カードが公開されていない")
    ev = get_exam_version(conn, att.exam_version_id)
    ledger = ExamMaterials(ev.manifest, resolver).ledger()
    return rel, ledger_keys(ledger, rel["card"])["options_presented"], ledger


def options_presented(conn: sqlite3.Connection, attempt_id: str, resolver: Resolver | None = None) -> list[str]:
    return _options_for(conn, attempt_id, resolver)[1]


def _options_visible(conn: sqlite3.Connection, att, prediction_fixed: bool) -> bool:
    """対応案を見せてよいか。変更票の確定後。

    変更票が導入される前に P2 へ進んだ Attempt（変更票なしで PREDICTING 以降）は、予測の確定後なら今までどおり出す。
    """
    if conn.execute("SELECT 1 FROM change_tickets WHERE attempt_id=?", (att.attempt_id,)).fetchone():
        return True
    return prediction_fixed and att.state not in (AttemptState.CHANGE_OPEN, AttemptState.REVISING)


def card_for_attempt(conn: sqlite3.Connection, attempt_id: str, resolver: Resolver | None = None) -> dict | None:
    """公開後の学生向けカード（L6 の UI と HTTP で共通）。未公開か CHANGE_OPEN より前なら None。

    項目は card_id・title・variant・invariant・examples（各例は input・before・after）と、
    変更票の確定後だけ options（変更票の導入前に P2 へ進んだ Attempt は予測の確定後）。ほかに choice_ids（提示した選択肢の ID、提示順）、choice_labels（ID ごとの公開用の文）と prediction_fixed。
    影響する AC・維持する AC・適格の内訳・公開範囲・選択順は入れない。閲覧の記録は record_view が行う。
    """
    att = attempts.get_attempt(conn, attempt_id)
    rel = release_mod.get_release(conn, att.exam_version_id)
    if rel is None or att.state not in release_mod.OPEN_STATES:
        return None
    ev = get_exam_version(conn, att.exam_version_id)
    mats = ExamMaterials(ev.manifest, resolver)
    fixed = is_prediction_fixed(conn, attempt_id)
    out = release_mod.student_card(mats.card(rel["card"]), options_visible=_options_visible(conn, att, fixed))
    ledger = mats.ledger()
    out["choice_ids"] = list(ledger_keys(ledger, rel["card"])["options_presented"])
    out["choice_labels"] = public_labels(ledger, out["choice_ids"])
    out["prediction_fixed"] = fixed
    return out


def submit_prediction(
    conn: sqlite3.Connection,
    attempt_id: str,
    *,
    change_set: list[str],
    keep_set: list[str],
    reasons: Mapping[str, str],
    actor_id: str,
    request_id: str,
    expected_revision: int,
    none_change: bool = False,
    none_keep: bool = False,
    resolver: Resolver | None = None,
) -> Attempt:
    """L6 の UI 向けの入口。集合を引数で受け、遷移後の Attempt を返す（再送でも同じ）。

    「なし」は none_change / none_keep を True にして明示する。空の集合だけでは 422。
    """
    body = {
        "change_set": list(change_set),
        "keep_set": list(keep_set),
        "none_change": none_change,
        "none_keep": none_keep,
        "reasons": dict(reasons),
    }
    submit_prediction_body(
        conn, attempt_id, body,
        actor_id=actor_id, request_id=request_id, expected_revision=expected_revision, resolver=resolver,
    )
    return attempts.get_attempt(conn, attempt_id)


def submit_prediction_body(
    conn: sqlite3.Connection,
    attempt_id: str,
    body: Any,
    *,
    actor_id: str,
    request_id: str,
    expected_revision: int,
    resolver: Resolver | None = None,
) -> tuple[dict, bool]:
    """本人の影響予測を固定し、CHANGE_OPEN → REVISING。(応答, 再送か) を返す（HTTP 向け）。

    predictions の行は遷移と同じ取引（effects）で書く。再送は保存済みの応答を返す。
    """
    att = attempts.get_attempt(conn, attempt_id)
    if att.student_id != actor_id:
        raise Forbidden("影響予測を出せるのは本人だけ")
    try:
        body_sha = canonical.sha256(body)
    except (ValueError, TypeError) as exc:
        raise InvalidRequest(str(exc)) from exc
    replay = attempts.find_replay(conn, attempt_id, request_id, body_sha, actor_id=actor_id, operation=OPERATION)
    if replay is not None:
        return replay["response"], True
    if att.state != AttemptState.CHANGE_OPEN:
        raise StateConflict(f"影響予測を出せる状態ではない（{att.state.value}）")
    rel, options, _ledger = _options_for(conn, attempt_id, resolver)
    ev = get_exam_version(conn, att.exam_version_id)
    key_version = ExamMaterials(ev.manifest, resolver).key_version(rel["card"])
    clean = validate(body, options)

    prediction_id = new_id("pr_")
    now = utc_now()
    response = {
        "attempt_id": attempt_id,
        "state": AttemptState.REVISING.value,
        "revision": expected_revision + 1,
        "prediction_id": prediction_id,
        "change_set": clean["change_set"],
        "keep_set": clean["keep_set"],
        "submitted_at_utc": now,
    }
    effects = [(
        "INSERT INTO predictions(prediction_id, attempt_id, change_release_id, change_set_json, keep_set_json,"
        " reasons_json, answer_key_version, submitted_at_utc) VALUES (?,?,?,?,?,?,?,?)",
        (
            prediction_id,
            attempt_id,
            rel["change_release_id"],
            canonical.dumps(clean["change_set"]).decode(),
            canonical.dumps(clean["keep_set"]).decode(),
            canonical.dumps(clean["reasons"]).decode(),
            key_version,
            now,
        ),
    )]
    attempts.transition(
        conn,
        attempt_id,
        to_state=AttemptState.REVISING,
        expected_revision=expected_revision,
        request_id=request_id,
        body_sha=body_sha,
        actor_id=actor_id,
        effects=effects,
        response=response,
    )
    stored = attempts.find_replay(conn, attempt_id, request_id, body_sha, actor_id=actor_id, operation=OPERATION)
    final = stored["response"]
    return final, final["prediction_id"] != prediction_id


def score_attempt(conn: sqlite3.Connection, attempt_id: str, resolver: Resolver | None = None) -> dict | None:
    """教員向け：固定した予測の M5（各枠 5 点）。予測がなければ None。"""
    pred = get_prediction(conn, attempt_id)
    if pred is None:
        return None
    att = attempts.get_attempt(conn, attempt_id)
    rel = release_mod.get_release(conn, att.exam_version_id)
    ev = get_exam_version(conn, att.exam_version_id)
    keys = ledger_keys(ExamMaterials(ev.manifest, resolver).ledger(), rel["card"])
    change, keep = score_prediction(pred["change_set"], pred["keep_set"], keys["change_keys"], keys["keep_keys"])
    return {"change": fraction_json(change), "keep": fraction_json(keep), "total": fraction_json(change + keep)}
