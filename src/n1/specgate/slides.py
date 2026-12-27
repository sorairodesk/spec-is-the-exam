"""発表用スライドの PDF の提出（interfaces §9.9「スライドの PDF（L3）」）。

- 本文は証拠の Git に置き、提出ごとに不変の ref refs/attempts/<id>/SLIDES-<n> で指す（interfaces §9.14）。
  n は提出の順に 1 から増える番号で、最新は audit_events の記録の順（時刻ではなく rowid）で決める。
  中身は読まない・変換しない・実行しない。
- 受け付ける状態は FROZEN・CHANGE_OPEN・REVISING（P1 の凍結のあとから P2 の凍結の前まで）。
  P2 の snapshot があれば（REVISING のまま準備待ちでも）、PREDICTING 以降と同じく 409。
- 同じ内容の再送は今の版をそのまま返し、違う内容は新しい番号の版として足す。新しい commit は親に前の
  commit を持ち、前の版の ref もそのまま残る（ref を書き換えない）。メタ情報（uploaded_at など）は audit_events（action "slides.upload"）に書く。
- Git の ref は DB の確定のあとに作る。DB が正本で、ref が欠けていれば読み出しのときに同じ commit で作り直す
  （既存の ref は動かさない。GET が ref を書き換えることはない）。
"""

from __future__ import annotations

import hashlib
import json
import logging

from n1.contracts import Attempt, AttemptState, InvalidRequest, NotFound, StateConflict
from n1.core import attempts, canonical
from n1.core.db import new_id, utc_now
from n1.core.evidence import EvidenceError, EvidenceStore, ref_name

from . import service

log = logging.getLogger(__name__)

OP_SLIDES = "slides.upload"
ACTION = "slides.upload"
PHASE = "SLIDES"
FILE_NAME = "slides.pdf"
MAX_BYTES = 10 * 1024 * 1024
MAGIC = b"%PDF-"
OPEN_STATES = (AttemptState.FROZEN, AttemptState.CHANGE_OPEN, AttemptState.REVISING)


def validate(data) -> bytes:
    """形の検査（空・%PDF- で始まらない・10 MiB 超は 422）。"""
    if not isinstance(data, (bytes, bytearray)) or len(data) == 0:
        raise InvalidRequest("スライドの PDF が空")
    if len(data) > MAX_BYTES:
        raise InvalidRequest(f"スライドの PDF が大きすぎる（{MAX_BYTES} バイトまで）")
    if not bytes(data).startswith(MAGIC):
        raise InvalidRequest("PDF ではない（先頭が %PDF- でない）")
    return bytes(data)


def _info_from_row(row) -> dict | None:
    if row is None:
        return None
    payload = json.loads(row[0])
    return payload if isinstance(payload, dict) else None


def _latest_payload(conn, attempt_id: str) -> dict | None:
    row = conn.execute(
        "SELECT payload_json FROM audit_events WHERE action=? AND target=?"
        " ORDER BY rowid DESC LIMIT 1",  # 時刻は時計の巻き戻りで逆転しうる。記録の順で決める
        (ACTION, attempt_id),
    ).fetchone()
    payload = _info_from_row(row)
    if payload is not None and "n" not in payload:  # 番号を持たない古い記録
        payload["n"] = conn.execute(
            "SELECT COUNT(*) FROM audit_events WHERE action=? AND target=?", (ACTION, attempt_id)).fetchone()[0]
    return payload


def _all_payloads(conn, attempt_id: str) -> list[dict]:
    """提出の記録を、記録の順（rowid）に全部。番号 n を持たない古い記録には、順番を n とする。"""
    rows = conn.execute(
        "SELECT payload_json FROM audit_events WHERE action=? AND target=? ORDER BY rowid",
        (ACTION, attempt_id),
    ).fetchall()
    payloads = []
    for ordinal, row in enumerate(rows, start=1):
        payload = _info_from_row(row)
        if payload is not None:
            payload.setdefault("n", ordinal)
            payloads.append(payload)
    return payloads


def _public(payload: dict) -> dict:
    return {"sha256": payload["sha256"], "size": payload["size"], "uploaded_at": payload["uploaded_at"]}


def slides_info(conn, attempt_id: str, *, store: EvidenceStore | None = None) -> dict | None:
    """提出済みなら {"sha256", "size", "uploaded_at"}、なければ None（教授の画面用）。

    store を渡すと、DB にあって ref が欠けているときに張り直す。PDF の中身は読まない。
    """
    payload = _latest_payload(conn, attempt_id)
    if payload is None:
        return None
    if store is not None:
        _publish_all_quietly(store, conn, attempt_id)
    return _public(payload)


def read_slides(conn, attempt_id: str, *, store: EvidenceStore | None = None) -> tuple[dict, bytes]:
    """(メタ情報, PDF のバイト列)。ないときは NotFound（404）。"""
    payload = _latest_payload(conn, attempt_id)
    if payload is None:
        raise NotFound("スライドはまだ提出されていない")
    store = store or service.evidence_store_for(conn)
    _publish_all_quietly(store, conn, attempt_id)
    try:
        data = store.read(payload["commit"], FILE_NAME)
    except EvidenceError as exc:
        raise NotFound("スライドの本文が証拠の Git にない") from exc
    return _public(payload), data


def _publish_quietly(store: EvidenceStore, attempt_id: str, payload: dict) -> None:
    """この版の ref（SLIDES-<n>）を作る。すでにあれば何もしない。別の commit を指していても動かさない。失敗は記録する。"""
    try:
        store.publish_ref(attempt_id, f"{PHASE}-{payload['n']}", payload["commit"])  # 中で attempt_lock を取る
    except EvidenceError:
        log.exception("SLIDES の ref を作れない: attempt=%s n=%s", attempt_id, payload["n"])


def _publish_all_quietly(store: EvidenceStore, conn, attempt_id: str) -> None:
    """DB に記録のある全版の ref を作る。欠けた旧版（並行提出や途中の停止で残ったもの）もここで復旧する。"""
    for payload in _all_payloads(conn, attempt_id):
        _publish_quietly(store, attempt_id, payload)


def upload_slides(conn, attempt_id: str, data, *, actor_id: str, request_id: str, expected_revision: int | None,
                  store: EvidenceStore | None = None) -> tuple[dict, bool]:
    """スライドの PDF を保存する。戻り値は ({"sha256", "size", "uploaded_at"}, 再送かどうか)。

    本人以外は 403、形の誤りは 422、状態の外は 409、revision の不一致は 409。
    同じ内容なら今の版をそのまま返し（行も commit も増やさない）、違う内容なら置き換える。
    """
    att = attempts.get_attempt(conn, attempt_id)
    service._require_owner(att, actor_id)
    body = validate(data)
    sha = hashlib.sha256(body).hexdigest()
    store = store or service.evidence_store_for(conn)
    request_sha = canonical.sha256({"sha256": sha, "size": len(body)})
    made: dict = {}

    def check(current: Attempt) -> None:
        state = AttemptState(current.state)
        if state not in OPEN_STATES:
            raise StateConflict(f"この状態ではスライドを提出できない（{state.value}）")
        if service.p2_snapshot_exists(conn, current.attempt_id):
            raise StateConflict("P2 は凍結済みなので、スライドは提出できない")

    def build(current: Attempt):
        latest = _latest_payload(conn, current.attempt_id)
        if latest is not None and latest["sha256"] == sha:
            made["commit"] = latest["commit"]
            return [], _public(latest)
        parent = latest["commit"] if latest is not None else None
        tree = store.put_tree({FILE_NAME: body})
        commit = store.make_commit(tree, parent, f"slides {sha}")  # ref はまだ動かさない
        made["commit"] = commit
        now = utc_now()
        n = (latest["n"] if latest is not None else 0) + 1
        payload = {"sha256": sha, "size": len(body), "uploaded_at": now, "commit": commit, "request_id": request_id,
                   "n": n}
        effect = (
            "INSERT INTO audit_events(event_id, actor_id, action, target, payload_json, server_time_utc)"
            " VALUES (?,?,?,?,?,?)",
            (new_id("ev_"), actor_id, ACTION, current.attempt_id, canonical.dumps(payload).decode("utf-8"), now),
        )
        return [effect], _public(payload)

    response, replayed = service.append_without_transition(
        conn, attempt_id, user_id=actor_id, request_id=request_id, revision=expected_revision,
        body_sha=request_sha, operation=OP_SLIDES, check=check, build=build,
    )
    _publish_all_quietly(store, conn, attempt_id)  # 自分の版も、先に確定した他の提出の版も（欠けていれば）作る
    return response, replayed
