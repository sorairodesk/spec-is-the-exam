"""変更カードの公開（FROZEN → CHANGE_OPEN）と初回閲覧の記録（設計 §2.2・§3.2）。

- 公開できるのはこのコースの教授だけ。ExamVersion は承認済みで、選ばれたカードと台帳が
  マニフェストの封印（sha256）と一致し、カードが適格であることを求める。
- 公開は ExamVersion ごとに 1 回だけ。change_releases の行を先行の取引で書き、初回の公開時刻を残す。
  再び呼んでも新しい行を作らない（再配布しない）。まだ束縛していない FROZEN の Attempt だけを束縛する。
- 束縛：各 Attempt の P1 snapshot（spec・code・student_test の SHA と git_ref）とカードの対応を、
  遷移と同じ取引で audit_events（action = change.bind）に書く。schema に束縛専用の表がないため。
- 初回閲覧は本人が最初にカードを読んだ時刻を change_views に一度だけ書く。
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any, Mapping

from n1.change import eligibility
from n1.change.materials import ExamMaterials, Resolver
from n1.contracts import (
    AttemptState,
    Forbidden,
    RevisionConflict,
    StateConflict,
)
from n1.core import attempts, canonical
from n1.core.db import new_id, utc_now
from n1.core.manifest import get_exam_version

BIND_ACTION = "change.bind"
RELEASE_ACTION = "change.release"

# 学生に見せるカードの項目（設計 §5。影響する AC・維持する AC・適格の内訳・選択肢は見せない）
STUDENT_CARD_FIELDS = ("card_id", "title", "variant", "invariant", "examples")
# 任意の一覧の欄（C7 の条件の表と貸出の区分）。各項目も、ここに挙げた鍵だけを出す。ないカードでは欄を出さない
STUDENT_CARD_LIST_FIELDS = {
    "terms": ("id", "label", "value", "note"),
    "loan_groups": ("id", "title", "rule", "due", "returned", "fee"),
}
# 予測の確定後に見せる項目（変更票の 3 案・推奨・代償。設計 §5）
AFTER_PREDICTION_FIELDS = ("options",)


@dataclass(frozen=True)
class ChangeRelease:
    """公開記録（interfaces §7 の戻り値。contracts に型がないため L4 で定義）。"""

    change_release_id: str
    exam_version_id: str
    card: str
    released_by: str
    released_at_utc: str
    bound_attempt_ids: tuple[str, ...] = ()
    created: bool = False

    def to_dict(self) -> dict:
        return {
            "change_release_id": self.change_release_id,
            "exam_version_id": self.exam_version_id,
            "card": self.card,
            "released_by": self.released_by,
            "released_at_utc": self.released_at_utc,
            "bound_attempt_ids": list(self.bound_attempt_ids),
        }


def get_release(conn: sqlite3.Connection, exam_version_id: str) -> dict | None:
    row = conn.execute(
        "SELECT change_release_id, exam_version_id, card, released_by, released_at_utc FROM change_releases"
        " WHERE exam_version_id=? ORDER BY released_at_utc, change_release_id LIMIT 1",
        (exam_version_id,),
    ).fetchone()
    return dict(row) if row else None


def bound_attempts(conn: sqlite3.Connection, change_release_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT target FROM audit_events WHERE action=? AND json_extract(payload_json, '$.change_release_id')=?"
        " ORDER BY target",
        (BIND_ACTION, change_release_id),
    ).fetchall()
    return [r["target"] for r in rows]


def binding(conn: sqlite3.Connection, attempt_id: str) -> dict | None:
    row = conn.execute(
        "SELECT payload_json, server_time_utc FROM audit_events WHERE action=? AND target=? ORDER BY server_time_utc LIMIT 1",
        (BIND_ACTION, attempt_id),
    ).fetchone()
    if row is None:
        return None
    return {**json.loads(row["payload_json"]), "bound_at_utc": row["server_time_utc"]}


def _p1_snapshot(conn: sqlite3.Connection, attempt_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT snapshot_id, spec_sha, code_sha, student_test_sha, git_ref FROM snapshots WHERE attempt_id=? AND phase='P1'",
        (attempt_id,),
    ).fetchone()
    if row is None:
        raise StateConflict(f"P1 の snapshot がない: {attempt_id}")
    return row


def check_releasable(ev, resolver: Resolver | None) -> dict:
    """承認済み・封印と一致・適格を確かめ、選ばれたカードを返す。満たさなければ StateConflict。"""
    if ev.approved_by is None:
        raise StateConflict("ExamVersion が承認されていない")
    mats = ExamMaterials(ev.manifest, resolver)
    card = mats.card(ev.selected_card)
    ledger = mats.ledger()
    templates = mats.templates()
    if not eligibility.evaluate(card, ledger, templates)["eligible"]:
        raise StateConflict(f"選ばれたカード {ev.selected_card} が適格ではない")
    return card


def _record_idempotency(conn, idempotency: tuple[str, str, str] | None, actor: str, rel: Mapping[str, Any]) -> None:
    if idempotency is None:
        return
    scope, request_id, body_sha = idempotency
    stored = {"response": {"change_release_id": rel["change_release_id"]}, "actor_id": actor, "operation": RELEASE_ACTION}
    conn.execute(
        "INSERT INTO idempotency(scope, request_id, body_sha, response_json) VALUES (?,?,?,?)",
        (scope, request_id, body_sha, json.dumps(stored, ensure_ascii=False)),
    )


def _create_release(conn, ev, actor: str, expected_count: int | None, idempotency) -> tuple[dict, bool]:
    """change_releases の行を 1 つだけ作る（先行の取引）。既にあればそれを返す。

    idempotency=(scope, request_id, body_sha) を渡すと、同じ取引で冪等の記録を書く。
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        existing = get_release(conn, ev.exam_version_id)
        if idempotency is not None and existing is not None:
            scope, request_id, body_sha = idempotency
            if attempts.find_replay(conn, scope, request_id, body_sha, actor_id=actor, operation=RELEASE_ACTION):
                conn.execute("COMMIT")  # 同じ要求の同時の再送。記録済み
                return existing, False
        count = 0 if existing is None else 1
        if expected_count is not None and expected_count != count:
            raise RevisionConflict(f"公開の版が一致しない（現在 {count}）")
        if existing is not None:
            _record_idempotency(conn, idempotency, actor, existing)
            conn.execute("COMMIT")
            return existing, False
        now = utc_now()
        rel = {
            "change_release_id": new_id("cr_"),
            "exam_version_id": ev.exam_version_id,
            "card": ev.selected_card,
            "released_by": actor,
            "released_at_utc": now,
        }
        conn.execute(
            "INSERT INTO change_releases(change_release_id, exam_version_id, card, released_by, released_at_utc)"
            " VALUES (?,?,?,?,?)",
            (rel["change_release_id"], rel["exam_version_id"], rel["card"], actor, now),
        )
        conn.execute(
            "INSERT INTO audit_events(event_id, actor_id, action, target, payload_json, server_time_utc) VALUES (?,?,?,?,?,?)",
            (
                new_id("ev_"),
                actor,
                RELEASE_ACTION,
                ev.exam_version_id,
                canonical.dumps({"change_release_id": rel["change_release_id"], "card": rel["card"],
                                 "manifest_sha256": ev.manifest_sha256}).decode(),
                now,
            ),
        )
        _record_idempotency(conn, idempotency, actor, rel)
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
    return rel, True


def _bind(conn, rel: Mapping[str, Any], card: Mapping[str, Any], attempt_id: str, actor: str) -> bool:
    """FROZEN の Attempt を P1 と束縛して CHANGE_OPEN へ。束縛したら True。"""
    att = attempts.get_attempt(conn, attempt_id)
    if att.state != AttemptState.FROZEN:
        return False
    p1 = _p1_snapshot(conn, attempt_id)
    payload = {
        "change_release_id": rel["change_release_id"],
        "card": rel["card"],
        "card_sha256": canonical.sha256(card),
        "p1_snapshot_id": p1["snapshot_id"],
        "p1_spec_sha": p1["spec_sha"],
        "p1_code_sha": p1["code_sha"],
        "p1_student_test_sha": p1["student_test_sha"],
        "p1_git_ref": p1["git_ref"],
    }
    payload["binding_sha"] = canonical.sha256(payload)
    effects = [(
        "INSERT INTO audit_events(event_id, actor_id, action, target, payload_json, server_time_utc) VALUES (?,?,?,?,?,?)",
        (new_id("ev_"), actor, BIND_ACTION, attempt_id, canonical.dumps(payload).decode(), utc_now()),
    )]
    try:
        attempts.transition(
            conn,
            attempt_id,
            to_state=AttemptState.CHANGE_OPEN,
            expected_revision=att.revision,
            request_id=f"release:{rel['change_release_id']}",
            body_sha=payload["binding_sha"],
            actor_id=actor,
            effects=effects,
            response={"binding": payload},
        )
    except (RevisionConflict, StateConflict):
        # 同時の公開や本人の操作と競合した。今の状態で判断し直す（束縛済みなら数えない）。
        if attempts.get_attempt(conn, attempt_id).state == AttemptState.FROZEN:
            raise
        return False
    return True


def release(
    conn: sqlite3.Connection,
    exam_version_id: str,
    actor: str,
    *,
    resolver: Resolver | None = None,
    expected_release_count: int | None = None,
    idempotency: tuple[str, str, str] | None = None,
) -> ChangeRelease:
    """クラス一律の封印済みカードを公開し、FROZEN の各 Attempt を P1 と束縛する（interfaces §7）。

    expected_release_count（HTTP の If-Match）を渡すと、既存の公開の件数（0 か 1）と照合する。
    idempotency は HTTP の冪等記録 (scope, request_id, body_sha)。公開の行と同じ取引で書く。
    束縛の途中で止まっても、再び呼べば残りの FROZEN を束縛する。
    """
    if conn.in_transaction:
        raise RuntimeError("release は取引の外から呼ぶ")
    ev = get_exam_version(conn, exam_version_id)
    if not attempts.is_course_professor(conn, ev.course_id, actor):
        raise Forbidden("変更カードを公開できるのはこのコースの教授だけ")
    card = check_releasable(ev, resolver)
    rel, created = _create_release(conn, ev, actor, expected_release_count, idempotency)

    frozen = [
        r["attempt_id"]
        for r in conn.execute(
            "SELECT attempt_id FROM attempts WHERE exam_version_id=? AND state=? ORDER BY attempt_id",
            (exam_version_id, AttemptState.FROZEN.value),
        )
    ]
    for attempt_id in frozen:
        _bind(conn, rel, card, attempt_id, actor)
    return ChangeRelease(**rel, bound_attempt_ids=tuple(bound_attempts(conn, rel["change_release_id"])), created=created)


# ---------------------------------------------------------------- 閲覧

OPEN_STATES = frozenset(AttemptState) - {AttemptState.DRAFT, AttemptState.AUTHORING, AttemptState.FROZEN}


def record_view(conn: sqlite3.Connection, attempt_id: str) -> str:
    """本人の初回閲覧を一度だけ記録し、初回の時刻を返す（interfaces §7）。"""
    att = attempts.get_attempt(conn, attempt_id)
    rel = get_release(conn, att.exam_version_id)
    if rel is None or att.state not in OPEN_STATES:
        raise StateConflict("変更カードはまだ公開されていない")
    # OR REPLACE は削除を伴い、追記のみのトリガーに当たる。初回だけ書くので OR IGNORE。
    conn.execute(
        "INSERT OR IGNORE INTO change_views(attempt_id, change_release_id, first_viewed_at_utc) VALUES (?,?,?)",
        (attempt_id, rel["change_release_id"], utc_now()),
    )
    row = conn.execute(
        "SELECT first_viewed_at_utc FROM change_views WHERE attempt_id=? AND change_release_id=?",
        (attempt_id, rel["change_release_id"]),
    ).fetchone()
    return row["first_viewed_at_utc"]


def first_view(conn: sqlite3.Connection, attempt_id: str) -> str | None:
    row = conn.execute(
        "SELECT first_viewed_at_utc FROM change_views WHERE attempt_id=? ORDER BY first_viewed_at_utc LIMIT 1", (attempt_id,)
    ).fetchone()
    return row["first_viewed_at_utc"] if row else None


def student_card(card: Mapping[str, Any], *, options_visible: bool) -> dict:
    """学生向けのカード。鍵（影響する AC・維持する AC）と適格の内訳は出さない。

    対応案（options：title・cost・recommended）は、学生が変更票を確定したあとにだけ出す
    （確定前に出すと、変更票を書く前に答えの例が見える。interfaces §9.10）。
    """
    out = {k: card[k] for k in STUDENT_CARD_FIELDS if k in card}
    for name, allowed in STUDENT_CARD_LIST_FIELDS.items():
        if name in card:
            out[name] = [{k: item[k] for k in allowed if k in item} for item in card[name]]
    if options_visible:
        out.update({k: card[k] for k in AFTER_PREDICTION_FIELDS if k in card})
    return out
