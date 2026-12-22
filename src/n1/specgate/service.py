"""L3 の service 関数（UI と HTTP の両方から呼ぶ）。

- save_spec: 作業中の仕様を一時保存する（状態は変えない。audit_events に追記する）。
- latest_spec: 一時保存した最新の仕様を返す。
- freeze: AUTHORING -> FROZEN。仕様・コード・テストを証拠の Git に置き、P1 snapshot と形式ゲートの記録を
  attempts.transition(effects=...) で同じ取引に書く。DB の確定後に refs/attempts/<id>/P1 を張る。

schema に作業中の仕様を置く表がないため、一時保存は audit_events（action "spec.save"）の payload に
仕様の正規 JSON を入れる。凍結した仕様の正本は Git の P1 commit。
"""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path

from n1.contracts import Attempt, AttemptState, Forbidden, InvalidRequest, RevisionConflict, StateConflict
from n1.core import attempts, canonical, evidence
from n1.core.db import new_id, utc_now
from n1.core.evidence import EvidenceError, EvidenceStore
from n1.generation.guard import require_part2_open

from .gate import GATE_LABEL
from .records import gate_for_snapshot, gate_run_effect
from .spec import parse

log = logging.getLogger(__name__)

OP_SAVE = "spec.save"
SAVE_ACTION = "spec.save"
SPEC_STATES = (AttemptState.AUTHORING, AttemptState.REVISING)
FILE_LIMIT = 64


# ---------------------------------------------------------------- 共通

def sha_of(obj) -> str:
    try:
        return canonical.sha256(obj)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest(f"正規 JSON にできない値がある: {exc}") from exc


def store_idempotent(conn, scope: str, request_id: str, body_sha: str, *, actor_id: str, operation: str,
                     response: dict) -> None:
    """attempts.find_replay が読める形で冪等の記録を書く（取引の中で呼ぶ）。"""
    stored = {"attempt": None, "response": response, "actor_id": actor_id, "operation": operation}
    conn.execute(
        "INSERT INTO idempotency(scope, request_id, body_sha, response_json) VALUES (?,?,?,?)",
        (scope, request_id, body_sha, json.dumps(stored, ensure_ascii=False)),
    )


def append_without_transition(conn, att_id: str, *, user_id: str, request_id: str, revision: int,
                              body_sha: str, operation: str, check, build) -> tuple[dict, bool]:
    """状態を変えずに行を足す要求（一時保存・判断ログ・生成）を1取引で書く。

    check(att) は取引の中で状態を確かめ、build(att) は (effects, response) を返す。
    戻り値は (応答, 再送かどうか)。
    """
    if conn.in_transaction:
        raise RuntimeError("取引の外から呼ぶ")
    conn.execute("BEGIN IMMEDIATE")
    try:
        att = attempts.get_attempt(conn, att_id)
        replay = attempts.find_replay(conn, att_id, request_id, body_sha, actor_id=user_id, operation=operation)
        if replay is not None:
            conn.execute("ROLLBACK")
            return replay["response"], True
        if att.revision != revision:
            raise RevisionConflict(f"revision が一致しない（現在 {att.revision}）")
        check(att)
        effects, response = build(att)
        for sql, params in effects:
            conn.execute(sql, tuple(params))
        store_idempotent(conn, att_id, request_id, body_sha, actor_id=user_id, operation=operation, response=response)
    except sqlite3.IntegrityError as exc:
        conn.execute("ROLLBACK")
        raise InvalidRequest(f"記録できない行: {exc}") from exc
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
    return response, False


def _require_owner(att: Attempt, actor_id: str) -> None:
    if att.student_id != actor_id:
        raise Forbidden("本人だけが操作できる")


def evidence_store_for(conn) -> EvidenceStore:
    """conn の DB と同じデータディレクトリにある証拠の Git（AppContext と同じ置き方）。

    そこになければ evidence.configure() 済みの既定を使う。どちらもなければ RuntimeError（設定の誤り）。
    新しいリポジトリは作らない（別の場所に証拠を書き始めないため）。
    """
    for row in conn.execute("PRAGMA database_list").fetchall():
        if row[1] == "main" and row[2]:
            repo = Path(row[2]).parent / "evidence.git"
            if (repo / "HEAD").exists():
                return EvidenceStore(repo)
    configured = getattr(evidence, "_default", None)
    if configured is not None:
        return configured
    raise RuntimeError("証拠の Git が見つからない（store を渡すか evidence.configure を呼ぶ）")


def restore_refs_quietly(conn, store: EvidenceStore, attempt_id: str) -> None:
    try:
        evidence.restore_refs(conn, store, attempt_id)
    except EvidenceError:
        log.exception("ref の張り直しに失敗: attempt=%s", attempt_id)


# ---------------------------------------------------------------- 一時保存

def save_spec(conn, attempt_id: str, spec_json, *, actor_id: str, request_id: str, expected_revision: int) -> dict:
    """作業中の仕様を一時保存する（AUTHORING・REVISING の本人だけ）。状態と revision は変えない。

    形の誤りは 422、本人以外は 403、ほかの状態は 409、revision の不一致は 409。
    同じ request_id・同じ仕様の再送には保存済みの応答を返す（応答の replayed が True）。
    """
    att = attempts.get_attempt(conn, attempt_id)
    _require_owner(att, actor_id)
    spec = parse(spec_json)
    body_sha = sha_of({"spec": spec_json})

    def check(current: Attempt) -> None:
        _require_owner(current, actor_id)
        if current.state not in SPEC_STATES:
            raise StateConflict(f"仕様を保存できるのは AUTHORING・REVISING だけ（今は {current.state.value}）")
        require_part2_open(conn, current)  # REVISING（Part 2）の改訂は予測の確定後だけ

    def build(current: Attempt):
        now = utc_now()
        payload = {"spec": spec_json, "spec_sha": spec.spec_sha, "request_id": request_id,
                   "state": current.state.value, "revision": current.revision}
        effect = (
            "INSERT INTO audit_events(event_id, actor_id, action, target, payload_json, server_time_utc)"
            " VALUES (?,?,?,?,?,?)",
            (new_id("ev_"), actor_id, SAVE_ACTION, current.attempt_id,
             canonical.dumps(payload).decode("utf-8"), now),
        )
        response = {"attempt_id": current.attempt_id, "spec_sha": spec.spec_sha,
                    "saved_at_utc": now, "revision": current.revision, "warnings": list(spec.warnings)}
        return [effect], response

    response, replayed = append_without_transition(
        conn, att.attempt_id, user_id=actor_id, request_id=request_id, revision=expected_revision,
        body_sha=body_sha, operation=OP_SAVE, check=check, build=build,
    )
    return {**response, "replayed": replayed}


def latest_spec(conn, attempt_id: str) -> dict | None:
    """一時保存した最新の仕様（なければ None）。権限の確認は呼ぶ側で行う。"""
    row = conn.execute(
        "SELECT payload_json FROM audit_events WHERE action=? AND target=?"
        " ORDER BY server_time_utc DESC, rowid DESC LIMIT 1",
        (SAVE_ACTION, attempt_id),
    ).fetchone()
    if row is None:
        return None
    payload = json.loads(row[0])
    spec = payload.get("spec") if isinstance(payload, dict) else None
    return spec if isinstance(spec, dict) else None


# ---------------------------------------------------------------- P1 凍結

def _text_files(value, name: str, *, allow_empty: bool) -> dict:
    if not isinstance(value, dict) or (not value and not allow_empty):
        raise InvalidRequest(f"{name} はパス→本文の{'' if allow_empty else '空でない'}オブジェクト")
    if len(value) > FILE_LIMIT:
        raise InvalidRequest(f"{name} のファイルが多すぎる（{FILE_LIMIT} まで）")
    for path, text in value.items():
        if not isinstance(path, str) or not isinstance(text, str):
            raise InvalidRequest(f"{name} はパス→本文（文字列）")
    return value


def _encode(files: dict) -> dict:
    return {p: canonical.normalize(t).encode("utf-8") for p, t in files.items()}


def split_generated(files: dict) -> tuple[dict, dict]:
    """生成物をコードとテストに分ける。tests/ の下か test_ で始まるファイルをテストとみなす。"""
    code, tests = {}, {}
    for path, text in files.items():
        base = path.rsplit("/", 1)[-1]
        if path.startswith("tests/"):
            tests[path[len("tests/"):]] = text
        elif base.startswith("test_"):
            tests[path] = text
        else:
            code[path] = text
    return code, tests


def freeze_p1(conn, attempt_id: str, *, actor_id: str, request_id: str, expected_revision: int,
              spec_json, code_files, test_files, store: EvidenceStore,
              require_tests: bool = True) -> tuple[dict, bool]:
    """凍結の本体。戻り値は (応答, 再送かどうか)。

    判断ログ（P1）は先に確定しておく（足りなければ L1 の transition が 409）。
    曖昧語だけでは止めないが、重複 ID（F13 blocking）は 422 で凍結しない。
    コード・テストの SHA は証拠の Git に置いた tree の SHA、git_ref は実在する P1 commit。
    """
    att = attempts.get_attempt(conn, attempt_id)
    _require_owner(att, actor_id)
    code_files = _text_files(code_files, "code_files", allow_empty=False)
    test_files = _text_files(test_files, "test_files", allow_empty=not require_tests)
    body_sha = sha_of({"spec": spec_json, "code_files": code_files, "test_files": test_files})
    operation = attempts.operation_name(AttemptState.FROZEN)

    replay = attempts.find_replay(conn, att.attempt_id, request_id, body_sha, actor_id=actor_id, operation=operation)
    if replay is not None:
        restore_refs_quietly(conn, store, att.attempt_id)
        return replay["response"], True
    if att.revision != expected_revision:
        raise RevisionConflict(f"revision が一致しない（現在 {att.revision}）")
    if att.state != AttemptState.AUTHORING:
        raise StateConflict(f"P1 を凍結できる状態ではない（{att.state.value}）")

    spec = parse(spec_json)
    result = gate_for_snapshot(spec, phase="p1")
    f13 = next(r for r in result["rules"] if r["rule_id"] == "F13")
    if f13["evidence"].get("blocking"):
        raise InvalidRequest("要件・AC の ID が重複しているので凍結できない（F13）")

    draft = conn.execute(
        "SELECT snapshot_id, git_ref FROM snapshots WHERE attempt_id=? AND phase='DRAFT0'", (att.attempt_id,)
    ).fetchone()
    if draft is None:
        raise StateConflict("初稿の snapshot がない")

    try:
        code_sha = store.put_tree(_encode(code_files))
        test_sha = store.put_tree(_encode(test_files))
        tree_files = {"spec.json": canonical.dumps(spec_json)}
        tree_files.update({"code/" + p: b for p, b in _encode(code_files).items()})
        tree_files.update({"tests/" + p: b for p, b in _encode(test_files).items()})
        tree = store.put_tree(tree_files)
    except EvidenceError as exc:
        raise InvalidRequest(f"ファイルのパスが不正: {exc}") from exc
    commit = store.make_commit(tree, draft["git_ref"], f"p1 {att.attempt_id}")

    snapshot_id = new_id("s_")
    gate_sql, gate_params, gate_run_id = gate_run_effect(att.attempt_id, snapshot_id, result)
    effects = [
        (
            "INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, code_sha, student_test_sha,"
            " parent_snapshot_id, git_ref) VALUES (?,?,?,?,?,?,?,?)",
            (snapshot_id, att.attempt_id, "P1", spec.spec_sha, code_sha, test_sha, draft["snapshot_id"], commit),
        ),
        (gate_sql, gate_params),
    ]
    response = {
        "attempt_id": att.attempt_id,
        "state": AttemptState.FROZEN.value,
        "revision": expected_revision + 1,
        "snapshot_id": snapshot_id,
        "parent_snapshot_id": draft["snapshot_id"],
        "spec_sha": spec.spec_sha,
        "code_sha": code_sha,
        "student_test_sha": test_sha,
        "git_commit": commit,
        "gate_run_id": gate_run_id,
        "gate": {"label": GATE_LABEL, **result},
    }
    attempts.transition(
        conn, att.attempt_id, to_state=AttemptState.FROZEN, expected_revision=expected_revision,
        request_id=request_id, body_sha=body_sha, actor_id=actor_id, effects=effects, response=response,
    )
    stored = attempts.find_replay(conn, att.attempt_id, request_id, body_sha, actor_id=actor_id, operation=operation)
    final = stored["response"]
    try:
        store.publish_ref(att.attempt_id, "P1", final["git_commit"])
    except EvidenceError:
        log.exception("DB の確定後に ref を張れなかった: attempt=%s", att.attempt_id)
    return final, final["snapshot_id"] != snapshot_id


def freeze(conn, attempt_id: str, *, actor_id: str, request_id: str, expected_revision: int,
           spec_json: dict | None = None, code_files: dict | None = None, test_files: dict | None = None,
           store: EvidenceStore | None = None, provider=None) -> Attempt:
    """AUTHORING -> FROZEN（UI 向けの形）。凍結後の Attempt を返す。

    省いた入力は次で補う。
    - spec_json: latest_spec（一時保存がなければ 409）。
    - code_files・test_files: 保存した仕様を provider（既定は n1.generation.default_provider()）で再生した
      生成物を split_generated で分けたもの。生成物にテストがなければ、テストは空の tree として固定する。
    - store: evidence_store_for(conn)。
    """
    att = attempts.get_attempt(conn, attempt_id)
    _require_owner(att, actor_id)
    if spec_json is None:
        spec_json = latest_spec(conn, attempt_id)
        if spec_json is None:
            raise StateConflict("保存した仕様がない（先に仕様を保存する）")
    require_tests = True
    if code_files is None or test_files is None:
        if provider is None:
            from n1.generation import default_provider

            provider = default_provider()
        artifact = provider.generate(spec_json, attempt_id=attempt_id, phase="P1", request_id=request_id)
        gen_code, gen_tests = split_generated(dict(artifact.files))
        if code_files is None:
            code_files = gen_code
        if test_files is None:
            test_files = gen_tests
            require_tests = False
    store = store or evidence_store_for(conn)
    freeze_p1(conn, attempt_id, actor_id=actor_id, request_id=request_id, expected_revision=expected_revision,
              spec_json=spec_json, code_files=code_files, test_files=test_files, store=store,
              require_tests=require_tests)
    return attempts.get_attempt(conn, attempt_id)
