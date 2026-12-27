"""Attempt の状態機械・冪等・版管理（設計 §3.2、interfaces.md §7）。

Git のオブジェクトを書いた後に、SQLite の 1 取引で状態・証拠参照（effects）・監査イベント・冪等記録を確定する。
Git だけ成功した孤立物は、この取引が成功するまで証拠にならない。

遷移に要る証拠（設計 §3.2 の表。effects を実行した後、同じ取引の中で確かめ、欠ければ StateConflict＝409）

| 遷移 | 要る記録 | 設計 §3.2 の該当行 |
|---|---|---|
| DRAFT → AUTHORING | DRAFT0 の snapshot（spec_sha あり） | 「本人の空でない初稿を受領して固定」 |
| AUTHORING → FROZEN | P1 の snapshot（spec・code・student_test の SHA）、P1 の decision、P1 snapshot の gate_run、P1 snapshot の runs（purpose='p1_contract'、status は問わない。interfaces §9.6） | 「判断ログ・仕様・コード・テスト・形式Runの版を確定」 |
| FROZEN → CHANGE_OPEN | この ExamVersion の change_release | 「封印済みカードを各AttemptのP1と束縛。初回公開時刻を記録」 |
| CHANGE_OPEN → REVISING | この Attempt の prediction | 「変更・維持の集合指定と理由を先に固定」 |
| REVISING → PREDICTING | この Attempt の change_tickets（変更票。interfaces §9.10）、P2 の snapshot（親＝P1）、P2 に結び付く有効な Quiz の slot 1・2 と各 quiz_keys | 「P2を不変保存し、YES/NOのペアと鍵参照が揃ってから遷移」 |
| PREDICTING → ORAL_PENDING | 有効な Quiz 2 問それぞれの quiz_answers | 「2問の個人回答」 |
| ORAL_PENDING → READY | 2 問の答案それぞれの最新の seq の quiz_scores（q4_effect が pending でない）、この Attempt の orals | 「口頭・教員採点完了」 |
| READY → FINAL | finalized_by のある grade、その m8_results、この Attempt の m9_classifications | 「M8・M9確認→教授が明示確定」 |

「有効な Quiz」は superseded_by が NULL のもの（再出題で置き換えた旧 Quiz を除く）。
orals は attempt_id の列を持たないため、evidence_key_json の attempt_id で結び付ける（interfaces §6）。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Iterable, Sequence

from n1.contracts import (
    Attempt,
    AttemptState,
    Forbidden,
    IdempotencyConflict,
    InvalidRequest,
    NotFound,
    RevisionConflict,
    StateConflict,
)
from n1.core import canonical
from n1.core.db import new_id, utc_now

# 状態 -> (次の状態, 実行できる役割)。設計 §3.2 の遷移表。
TRANSITIONS: dict[AttemptState, tuple[AttemptState, str]] = {
    AttemptState.DRAFT: (AttemptState.AUTHORING, "student"),
    AttemptState.AUTHORING: (AttemptState.FROZEN, "student"),
    AttemptState.FROZEN: (AttemptState.CHANGE_OPEN, "professor"),
    AttemptState.CHANGE_OPEN: (AttemptState.REVISING, "student"),
    AttemptState.REVISING: (AttemptState.PREDICTING, "student"),
    AttemptState.PREDICTING: (AttemptState.ORAL_PENDING, "student"),
    AttemptState.ORAL_PENDING: (AttemptState.READY, "professor"),
    AttemptState.READY: (AttemptState.FINAL, "professor"),
}

# effects の 1 要素: (SQL, パラメータ)。同じ取引で実行する。
Effect = tuple[str, Sequence[Any]]

# 遷移先 -> [(説明, 1 行以上を返せば満たす SQL)]。パラメータは attempt_id ひとつ（? の数だけ繰り返す）。
# 先頭の docstring の表と同じ内容。
EVIDENCE_REQUIREMENTS: dict[AttemptState, list[tuple[str, str]]] = {
    AttemptState.AUTHORING: [
        ("DRAFT0 の snapshot", "SELECT 1 FROM snapshots WHERE attempt_id=? AND phase='DRAFT0' AND spec_sha IS NOT NULL"),
    ],
    AttemptState.FROZEN: [
        ("P1 の snapshot（spec・code・test の SHA）",
         "SELECT 1 FROM snapshots WHERE attempt_id=? AND phase='P1'"
         " AND spec_sha IS NOT NULL AND code_sha IS NOT NULL AND student_test_sha IS NOT NULL"),
        ("P1 の判断ログ", "SELECT 1 FROM decisions WHERE attempt_id=? AND phase='P1'"),
        ("P1 の形式ゲートの記録",
         "SELECT 1 FROM gate_runs g JOIN snapshots s ON s.snapshot_id=g.snapshot_id"
         " WHERE g.attempt_id=? AND s.phase='P1' AND s.attempt_id=g.attempt_id"),
        # status は問わない。infra_error でも凍結は進め、点は準備保留にする（interfaces §9.6）
        ("P1 の契約 Run の記録",
         "SELECT 1 FROM runs r JOIN snapshots s ON s.snapshot_id=r.snapshot_id"
         " WHERE r.attempt_id=? AND r.purpose='p1_contract' AND s.phase='P1' AND s.attempt_id=r.attempt_id"),
    ],
    AttemptState.CHANGE_OPEN: [
        ("変更カードの公開記録",
         "SELECT 1 FROM change_releases c JOIN attempts a ON a.exam_version_id=c.exam_version_id WHERE a.attempt_id=?"),
    ],
    AttemptState.REVISING: [
        ("影響予測", "SELECT 1 FROM predictions WHERE attempt_id=?"),
    ],
    AttemptState.PREDICTING: [
        # 設計 §2.2・§4 M1：転換時の判断（変更票）が要る（interfaces §9.10）。P2 の判断ログも同じ取引で書かれる
        # 変更票の導入前に P2 を凍結した Attempt（変更票がないまま P2 の snapshot がある）は、遡って要求しない（§9.14）。
        # 新しい Attempt は、変更票がないと freeze_p2 が snapshot を作らないので、この抜け道では通れない。
        ("変更票",
         "SELECT 1 FROM change_tickets WHERE attempt_id=?"
         " UNION ALL SELECT 1 FROM snapshots WHERE attempt_id=? AND phase='P2'"),
        ("P2 の snapshot（親は P1）",
         "SELECT 1 FROM snapshots p2 JOIN snapshots p1 ON p1.snapshot_id=p2.parent_snapshot_id"
         " WHERE p2.attempt_id=? AND p2.phase='P2' AND p1.phase='P1' AND p1.attempt_id=p2.attempt_id"),
        ("P2 に結び付く有効な Quiz の slot 1・2 と鍵",
         "SELECT 1 FROM (SELECT COUNT(DISTINCT q.slot) AS n FROM quizzes q"
         " JOIN snapshots s ON s.snapshot_id=q.p2_snapshot_id AND s.phase='P2' AND s.attempt_id=q.attempt_id"
         " JOIN quiz_keys k ON k.quiz_id=q.quiz_id"
         " WHERE q.attempt_id=? AND q.superseded_by IS NULL) WHERE n=2"),
    ],
    AttemptState.ORAL_PENDING: [
        ("有効な Quiz 2 問の回答",
         "SELECT 1 FROM (SELECT COUNT(DISTINCT q.slot) AS n FROM quizzes q JOIN quiz_answers a ON a.quiz_id=q.quiz_id"
         " WHERE q.attempt_id=? AND q.superseded_by IS NULL) WHERE n=2"),
    ],
    AttemptState.READY: [
        ("有効な Quiz 2 問の採点（保留なし）",
         "SELECT 1 FROM (SELECT COUNT(DISTINCT q.slot) AS n FROM quizzes q"
         " JOIN quiz_scores s ON s.quiz_id=q.quiz_id"
         # 点の訂正は seq を進めた追記なので、(quiz_id, answer_id) ごとに最新の seq だけを見る
         " AND s.seq=(SELECT MAX(s2.seq) FROM quiz_scores s2 WHERE s2.quiz_id=s.quiz_id AND s2.answer_id=s.answer_id)"
         " WHERE q.attempt_id=? AND q.superseded_by IS NULL AND s.q4_effect IS NOT NULL AND s.q4_effect <> 'pending') WHERE n=2"),
        ("口頭の記録", "SELECT 1 FROM orals WHERE json_extract(evidence_key_json, '$.attempt_id')=?"),
    ],
    AttemptState.FINAL: [
        ("確定者のある成績", "SELECT 1 FROM grades WHERE attempt_id=? AND finalized_by IS NOT NULL"),
        ("M8 の結果", "SELECT 1 FROM m8_results WHERE attempt_id=?"),
        ("M9 の区分", "SELECT 1 FROM m9_classifications WHERE attempt_id=?"),
    ],
}


def missing_evidence(conn: sqlite3.Connection, attempt_id: str, target: AttemptState) -> list[str]:
    """target へ進むのに欠けている記録の説明の一覧（空なら満たしている）。"""
    missing = []
    for label, sql in EVIDENCE_REQUIREMENTS.get(target, []):
        params = (attempt_id,) * sql.count("?")
        if conn.execute(sql, params).fetchone() is None:
            missing.append(label)
    return missing


def operation_name(target: AttemptState | str) -> str:
    """冪等記録の操作種別。"""
    return f"attempt.transition:{AttemptState(target).value}"


def _row_to_attempt(row: sqlite3.Row) -> Attempt:
    return Attempt(
        attempt_id=row["attempt_id"],
        course_id=row["course_id"],
        exam_version_id=row["exam_version_id"],
        student_id=row["student_id"],
        state=AttemptState(row["state"]),
        revision=row["revision"],
        deadline_utc=row["deadline_utc"],
    )


def attempt_to_dict(att: Attempt) -> dict:
    return {
        "attempt_id": att.attempt_id,
        "course_id": att.course_id,
        "exam_version_id": att.exam_version_id,
        "student_id": att.student_id,
        "state": att.state.value,
        "revision": att.revision,
        "deadline_utc": att.deadline_utc,
    }


def _dict_to_attempt(d: dict) -> Attempt:
    return Attempt(**{**d, "state": AttemptState(d["state"])})


def get_attempt(conn: sqlite3.Connection, attempt_id: str) -> Attempt:
    row = conn.execute("SELECT * FROM attempts WHERE attempt_id = ?", (attempt_id,)).fetchone()
    if row is None:
        raise NotFound("attempt が見つからない")
    return _row_to_attempt(row)


def is_course_professor(conn: sqlite3.Connection, course_id: str, user_id: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM enrollments WHERE course_id=? AND user_id=? AND role='professor'",
        (course_id, user_id),
    ).fetchone() is not None


def can_read(conn: sqlite3.Connection, att: Attempt, user_id: str) -> bool:
    """学生は自分の Attempt、教授は自分のコースの Attempt だけ。"""
    return att.student_id == user_id or is_course_professor(conn, att.course_id, user_id)


def find_replay(
    conn: sqlite3.Connection,
    scope: str,
    request_id: str,
    body_sha: str,
    *,
    actor_id: str,
    operation: str,
) -> dict | None:
    """同じ request_id が記録済みなら保存済みの記録を返す。

    実行者が違えば Forbidden（他人の要求 ID で結果を得させない）、操作種別か本文が違えば
    IdempotencyConflict。実行者と操作種別は response_json の中に保存している（表の列は増やさない）。
    """
    row = conn.execute(
        "SELECT body_sha, response_json FROM idempotency WHERE scope=? AND request_id=?",
        (scope, request_id),
    ).fetchone()
    if row is None:
        return None
    stored = json.loads(row["response_json"])
    if stored.get("actor_id") != actor_id:
        raise Forbidden("この X-Request-Id は別の利用者の要求で使われている")
    if stored.get("operation") != operation:
        raise IdempotencyConflict("同じ X-Request-Id で操作が異なる")
    if row["body_sha"] != body_sha:
        raise IdempotencyConflict("同じ X-Request-Id で本文が異なる")
    return stored


def transition(
    conn: sqlite3.Connection,
    attempt_id: str,
    *,
    to_state: AttemptState | str,
    expected_revision: int,
    request_id: str,
    body_sha: str,
    actor_id: str,
    effects: Iterable[Effect] = (),
    response: dict | None = None,
) -> Attempt:
    """状態を 1 つ進める。effects・監査・冪等記録を同じ取引で書く。

    response は冪等の再送で返す追加の応答（任意）。保存したものは find_replay で取り出す。
    """
    if not isinstance(request_id, str) or not request_id:
        raise InvalidRequest("request_id が空")
    if not isinstance(body_sha, str) or not body_sha:
        raise InvalidRequest("body_sha が空")
    if not isinstance(expected_revision, int) or isinstance(expected_revision, bool) or expected_revision < 0:
        raise InvalidRequest("expected_revision が不正")
    try:
        target = AttemptState(to_state)
    except ValueError as exc:
        raise InvalidRequest(f"未知の状態: {to_state!r}") from exc
    if conn.in_transaction:
        raise RuntimeError("transition は取引の外から呼ぶ")

    conn.execute("BEGIN IMMEDIATE")
    try:
        result = _transition_locked(
            conn, attempt_id, target, expected_revision, request_id, body_sha, actor_id, list(effects), response
        )
    except sqlite3.IntegrityError as exc:
        conn.execute("ROLLBACK")
        raise InvalidRequest(f"記録できない行: {exc}") from exc
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
    return result


def _transition_locked(conn, attempt_id, target, expected_revision, request_id, body_sha, actor_id, effects, response):
    att = get_attempt(conn, attempt_id)

    # 認可（非所有は 403）。存在しない・無関係な利用者は冪等の中身を見せない。
    is_owner = att.student_id == actor_id
    is_prof = is_course_professor(conn, att.course_id, actor_id)
    if not (is_owner or is_prof):
        raise Forbidden("この Attempt を操作する権限がない")

    replay = find_replay(conn, attempt_id, request_id, body_sha, actor_id=actor_id, operation=operation_name(target))
    if replay is not None:
        return _dict_to_attempt(replay["attempt"])

    if att.revision != expected_revision:
        raise RevisionConflict(f"revision が一致しない（現在 {att.revision}）")

    edge = TRANSITIONS.get(att.state)
    if edge is None or edge[0] != target:
        raise StateConflict(f"{att.state.value} から {target.value} へは遷移できない")
    next_state, role = edge
    if (role == "student" and not is_owner) or (role == "professor" and not is_prof):
        raise Forbidden(f"この遷移は{role}だけが実行できる")

    for sql, params in effects:
        conn.execute(sql, tuple(params))

    missing = missing_evidence(conn, attempt_id, next_state)
    if missing:
        raise StateConflict(f"{next_state.value} へ進む証拠が足りない: " + "、".join(missing))

    updated = conn.execute(
        "UPDATE attempts SET state=?, revision=revision+1 WHERE attempt_id=? AND revision=?",
        (next_state.value, attempt_id, expected_revision),
    )
    if updated.rowcount != 1:
        raise RevisionConflict("revision の比較更新に失敗")

    new_att = get_attempt(conn, attempt_id)
    now = utc_now()
    conn.execute(
        "INSERT INTO audit_events(event_id, actor_id, action, target, payload_json, server_time_utc) VALUES (?,?,?,?,?,?)",
        (
            new_id("ev_"),
            actor_id,
            f"attempt.transition:{att.state.value}->{next_state.value}",
            attempt_id,
            canonical.dumps({"request_id": request_id, "revision": new_att.revision}).decode(),
            now,
        ),
    )
    stored = {
        "attempt": attempt_to_dict(new_att),
        "response": response,
        "actor_id": actor_id,
        "operation": operation_name(next_state),
    }
    conn.execute(
        "INSERT INTO idempotency(scope, request_id, body_sha, response_json) VALUES (?,?,?,?)",
        (attempt_id, request_id, body_sha, json.dumps(stored, ensure_ascii=False)),
    )
    return new_att
