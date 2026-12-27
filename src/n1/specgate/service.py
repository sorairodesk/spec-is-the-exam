"""L3 の service 関数（UI と HTTP の両方から呼ぶ）。

- save_spec: 作業中の仕様を一時保存する（状態は変えない。audit_events に追記する）。
- latest_spec: 一時保存した最新の仕様を返す。
- generate: 生成ガード（M2・§9.4）を通して生成物を返し、generation_artifacts に記録する（状態は変えない）。
- freeze: AUTHORING -> FROZEN。仕様・コード・テストを証拠の Git に置き、P1 snapshot と形式ゲートの記録を
  確定してから、取引の外で L2 の契約実行（p1_contract）を呼び、最後に attempts.transition で遷移する
  （interfaces §9.6）。DB の確定後に refs/attempts/<id>/P1 を張る。
- freeze_p2: REVISING -> PREDICTING。P2 snapshot と形式ゲートの記録を確定し、契約実行（p2_contract・f2p・p2p）と
  L4 の出題の準備（prepare_quiz）を取引の外で行い、quizzes・quiz_keys を遷移の effects にして遷移する。
  準備できなければ REVISING のまま凍結 P2 を残し、準備保留を返す（設計 §3.2）。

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
from n1.generation.guard import check_allowed_in, phase_for_state, require_part2_open
from n1.generation.provider import GenerationArtifact, default_provider

from .gate import GATE_LABEL
from .records import gate_for_snapshot, gate_run_effect
from .spec import parse

log = logging.getLogger(__name__)

OP_SAVE = "spec.save"
OP_GENERATE = "spec.generate"
SAVE_ACTION = "spec.save"
SPEC_STATES = (AttemptState.AUTHORING, AttemptState.REVISING)
FILE_LIMIT = 64
CONTRACT_PURPOSE_P1 = "p1_contract"
CONTRACT_PURPOSES_P2 = ("p2_contract", "f2p", "p2p")
QUIZ_PENDING_ACTION = "quiz.pending"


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


def append_without_transition(conn, att_id: str, *, user_id: str, request_id: str, revision: int | None,
                              body_sha: str, operation: str, check, build) -> tuple[dict, bool]:
    """状態を変えずに行を足す要求（一時保存・判断ログ・生成）を1取引で書く。

    check(att) は取引の中で状態を確かめ、build(att) は (effects, response) を返す。
    revision が None なら revision の一致を確かめない（UI のように If-Match を持たない呼び出し元向け）。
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
        if revision is not None and att.revision != revision:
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
        require_p2_editable(conn, current)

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


# ---------------------------------------------------------------- 生成（M2）

def _artifact_from_response(response: dict, *, replayed: bool) -> GenerationArtifact:
    """記録した応答から GenerationArtifact を組み直す（新規でも再送でも同じ形にする）。"""
    return GenerationArtifact(
        provider=response["provider"],
        is_replay=bool(response["is_replay"]),
        files=dict(response["files"]),
        test_files=dict(response.get("test_files") or {}),
        artifact_sha=response["artifact_sha"],
        replay_id=response.get("replay_id"),
        match=response.get("match"),
        meta={
            "artifact_id": response["artifact_id"],
            "attempt_id": response["attempt_id"],
            "phase": response["phase"],
            "spec_sha": response["spec_sha"],
            "request_id": response["request_id"],
            "replayed": replayed,
        },
    )


def generate(conn, attempt_id: str, *, actor_id: str, request_id: str, spec_json=None,
             expected_revision: int | None = None, provider=None) -> GenerationArtifact:
    """生成ガード（M2）を通った本人の要求にだけ生成物を返し、generation_artifacts に記録する。

    - ガード: 本人以外は 403、AUTHORING・REVISING 以外は 409。REVISING（Part 2）では L4 の予測確定も確かめる（§9.4）。
      仕様を読む前と、取引の中の両方で確かめる。
    - spec_json: 生成への入力（期待値・鍵・カードは渡さない）。None なら一時保存した最新の仕様（なければ 409）。
    - expected_revision: None なら revision を確かめない。HTTP は If-Match の値を渡す。
    - provider: 既定は n1.generation.default_provider()（保存済み生成物の再生。データがなければ 503 で記録しない）。
    - 冪等: 同じ request_id・同じ仕様の再送には記録済みの生成物を返し、行を増やさない。
      同じ request_id で仕様が違えば 409。

    戻り値の is_replay は「保存済み生成物の再生」かどうか。meta に artifact_id・attempt_id・phase・spec_sha・
    request_id と、要求の再送だったか（replayed）を入れる。
    """
    att = attempts.get_attempt(conn, attempt_id)
    check_allowed_in(conn, att, actor_id)  # 仕様を読む前に 403／409
    require_p2_editable(conn, att)
    if spec_json is None:
        spec_json = latest_spec(conn, attempt_id)
        if spec_json is None:
            raise StateConflict("保存した仕様がない（先に仕様を保存する）")
    spec = parse(spec_json)
    body_sha = sha_of({"spec": spec_json})
    if provider is None:
        provider = default_provider()

    def check(current: Attempt) -> None:
        check_allowed_in(conn, current, actor_id)
        require_p2_editable(conn, current)

    def build(current: Attempt):
        phase = phase_for_state(current.state)
        artifact = provider.generate(spec_json, attempt_id=current.attempt_id, phase=phase, request_id=request_id)
        artifact_id = new_id("gen_")
        effect = (
            "INSERT INTO generation_artifacts(artifact_id, attempt_id, snapshot_id, provider, artifact_sha,"
            " is_replay, request_id) VALUES (?,?,?,?,?,?,?)",
            (artifact_id, current.attempt_id, None, artifact.provider, artifact.artifact_sha,
             1 if artifact.is_replay else 0, request_id),
        )
        response = {
            "artifact_id": artifact_id, "attempt_id": current.attempt_id, "phase": phase,
            "spec_sha": spec.spec_sha, "request_id": request_id, **artifact.to_dict(),
        }
        return [effect], response

    response, replayed = append_without_transition(
        conn, att.attempt_id, user_id=actor_id, request_id=request_id, revision=expected_revision,
        body_sha=body_sha, operation=OP_GENERATE, check=check, build=build,
    )
    return _artifact_from_response(response, replayed=replayed)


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


SOURCE_PATH = "submission_source.json"


def _source(value, *, verified: bool = True) -> dict | None:
    """提出の出どころ（intake の Submission の source）。None か正規 JSON にできるオブジェクト。

    verified は、サーバーが取り込んだもの（ZIP・フォルダ・GitHub）なら True、HTTP の本文で渡された自己申告なら
    False（interfaces §9.14）。値に verified があっても使わず、呼び出し側の指定で置き換える。
    """
    if value is None:
        return None
    if not isinstance(value, dict):
        raise InvalidRequest("source はオブジェクト")
    value = {**value, "verified": bool(verified)}
    try:
        canonical.dumps(value)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest(f"source を正規 JSON にできない: {exc}") from exc
    return value


def _stored_source(store: EvidenceStore, commit: str) -> tuple[dict | None, bool]:
    """凍結版の commit に残っている source と、読み出しに失敗したか。戻り値は (source, unreadable)。

    途中で止まった凍結の snapshot を使い直すとき、再送で渡された source にかかわらず、すでにある commit の
    ものを応答に出す（interfaces §9.8 の冪等・§9.15）。保存がなければ (None, False)、読み出しに失敗したら
    (None, True)。
    """
    try:
        listed = store._git("ls-tree", "--name-only", commit, SOURCE_PATH)  # noqa: SLF001
    except EvidenceError:
        return None, True
    if not listed.strip():
        return None, False
    try:
        stored = json.loads(store.read(commit, SOURCE_PATH))
    except (EvidenceError, ValueError):
        return None, True
    return (stored, False) if isinstance(stored, dict) else (None, True)


def _put_stored_source(response: dict, store: EvidenceStore, commit: str, requested: dict | None) -> None:
    """応答の source を、commit に保存した値で決める（再送時の指定は使わない）。

    保存があればそれ、なければ null（再送で source を指定した場合）か、キーなし（どちらも source なし）。
    読み出しに失敗したら null に source_unreadable: true を付ける。
    """
    stored, unreadable = _stored_source(store, commit)
    if stored is not None:
        response["source"] = stored
    elif unreadable:
        response["source"] = None
        response["source_unreadable"] = True
    elif requested is not None:
        response["source"] = None


def _freeze_body(spec_json, code_files: dict, test_files: dict, source: dict | None) -> dict:
    """冪等の照合に使う本文。source がなければ従来と同じ形（1ファイルの提出の body_sha を変えない）。"""
    body = {"spec": spec_json, "code_files": code_files, "test_files": test_files}
    if source is not None:
        body["source"] = source
    return body


def _snapshot_tree(spec_json, code_files: dict, test_files: dict, source: dict | None) -> dict:
    """凍結版の commit の tree。spec.json・code/・tests/ と、source があれば submission_source.json。"""
    tree_files = {"spec.json": canonical.dumps(spec_json)}
    tree_files.update({"code/" + p: b for p, b in _encode(code_files).items()})
    tree_files.update({"tests/" + p: b for p, b in _encode(test_files).items()})
    if source is not None:
        tree_files[SOURCE_PATH] = canonical.dumps(source)
    return tree_files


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


_FREEZE_FROM = {"P1": AttemptState.AUTHORING, "P2": AttemptState.REVISING}


def _write_snapshot(conn, attempt_id: str, *, phase: str, expected_revision: int, spec_sha: str, code_sha: str,
                    test_sha: str, parent_snapshot_id: str, commit: str, gate_result: dict) -> tuple[str, str, str]:
    """P1・P2 の snapshot と形式ゲートの記録を1取引で確定する。戻り値は (snapshot_id, gate_run_id, git_ref)。

    前回の凍結が契約実行・出題の準備・遷移の途中で止まると、凍結前の状態のまま snapshot が残る（表は追記のみで
    消せない）。中身（spec・code・test の SHA）が同じならその行を使い直し、違えば 409 にする。
    """
    if conn.in_transaction:
        raise RuntimeError("取引の外から呼ぶ")
    conn.execute("BEGIN IMMEDIATE")
    try:
        att = attempts.get_attempt(conn, attempt_id)
        if att.revision != expected_revision:
            raise RevisionConflict(f"revision が一致しない（現在 {att.revision}）")
        if att.state != _FREEZE_FROM[phase]:
            raise StateConflict(f"{phase} を凍結できる状態ではない（{att.state.value}）")
        row = conn.execute(
            "SELECT snapshot_id, spec_sha, code_sha, student_test_sha, git_ref FROM snapshots"
            " WHERE attempt_id=? AND phase=?",
            (attempt_id, phase),
        ).fetchone()
        if row is not None:
            if (row["spec_sha"], row["code_sha"], row["student_test_sha"]) != (spec_sha, code_sha, test_sha):
                raise StateConflict(f"途中で止まった凍結の {phase} snapshot があり、中身が違う（同じ仕様・コード・テストで凍結し直す）")
            snapshot_id, commit = row["snapshot_id"], row["git_ref"]
            gate = conn.execute(
                "SELECT gate_run_id FROM gate_runs WHERE snapshot_id=? ORDER BY created_at_utc, gate_run_id LIMIT 1",
                (snapshot_id,),
            ).fetchone()
            if gate is None:  # snapshot と gate_run は同じ取引で書くので、ここには来ない
                raise StateConflict(f"{phase} snapshot に形式ゲートの記録がない")
            conn.execute("ROLLBACK")
            return snapshot_id, gate["gate_run_id"], commit
        snapshot_id = new_id("s_")
        gate_sql, gate_params, gate_run_id = gate_run_effect(attempt_id, snapshot_id, gate_result)
        conn.execute(
            "INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, code_sha, student_test_sha,"
            " parent_snapshot_id, git_ref) VALUES (?,?,?,?,?,?,?,?)",
            (snapshot_id, attempt_id, phase, spec_sha, code_sha, test_sha, parent_snapshot_id, commit),
        )
        conn.execute(gate_sql, tuple(gate_params))
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
    return snapshot_id, gate_run_id, commit


def _default_contract_run():
    from n1.runner.service import contract_run  # L2。循環 import を避けるため呼ぶときに読む

    return contract_run


def _run_contract(conn, attempt_id: str, snapshot_id: str, purpose: str, *, contract_run=None, runner=None) -> dict:
    """L2 の contract_run を取引の外で呼び、応答に載せる要約を返す。

    status が infra_error でも例外にしない（凍結は進め、画面はその点を準備保留と表示する）。
    contract_run が例外を投げたら、そのまま上げる（状態は凍結前のまま。再送で snapshot を使い直す）。
    """
    if conn.in_transaction:
        raise RuntimeError("契約実行の間は DB の取引を持たない")
    run = (contract_run or _default_contract_run())(
        conn, attempt_id=attempt_id, snapshot_id=snapshot_id, purpose=purpose, runner=runner,
    )
    run_id = getattr(run, "run_id", None)
    if run_id is None and isinstance(run, dict):
        run_id = run.get("run_id")
    row = conn.execute("SELECT status, result_json FROM runs WHERE run_id=?", (run_id,)).fetchone()
    if row is None:
        raise RuntimeError(f"契約実行の runs 行が見つからない: {run_id}")
    try:
        runner_kind = json.loads(row["result_json"]).get("runner")
    except (TypeError, ValueError, AttributeError):
        runner_kind = None
    return {
        "run_id": run_id,
        "purpose": purpose,
        "status": row["status"],
        "runner": runner_kind,
        "pending": row["status"] != "ok",
    }


def _run_p1_comparison(conn, attempt_id: str, p1_snapshot_id: str, *, contract_run=None, runner=None) -> None:
    """P1 の snapshot に purpose p2_contract の Run を作る（P1 と P2 の比較用。結果は診断だけに使う）。

    infra_error でも例外でも凍結・出題・遷移・点を止めない。例外はログに残し、取引を開いたままにしない。
    応答の contracts には入れない。再送では L2 が ok の Run を使い直す。
    """
    try:
        _run_contract(conn, attempt_id, p1_snapshot_id, "p2_contract", contract_run=contract_run, runner=runner)
    except Exception:  # 診断用の Run なので、失敗は凍結を止めない
        log.exception("P1 側の比較用 Run が失敗した: attempt=%s snapshot=%s", attempt_id, p1_snapshot_id)
        if conn.in_transaction:
            conn.rollback()


# 冪等記録に応答と一緒に置く、遷移を書いた要求の印。応答には出さない。
# 同じ要求 ID の2本が並行に来ると、後の1本は遷移の取引の中で再送と判定される。その1本にも
# Idempotent-Replay を付けるため、記録の印が自分の出したものかで再送かを決める。
ISSUE_KEY = "x_issue"


def _strip_issue(response: dict) -> dict:
    return {k: v for k, v in response.items() if k != ISSUE_KEY}


def _settle(stored: dict, issue: str) -> tuple[dict, bool]:
    """(応答, 再送かどうか)。記録の印が issue と違えば、別の要求が先に遷移を書いている（再送）。"""
    return _strip_issue(stored), stored.get(ISSUE_KEY) != issue


def freeze_p1(conn, attempt_id: str, *, actor_id: str, request_id: str, expected_revision: int,
              spec_json, code_files, test_files, store: EvidenceStore,
              require_tests: bool = True, contract_run=None, runner=None,
              source: dict | None = None, source_verified: bool = True) -> tuple[dict, bool]:
    """凍結の本体。戻り値は (応答, 再送かどうか)。

    判断ログ（P1）は先に確定しておく（足りなければ L1 の transition が 409）。
    曖昧語だけでは止めないが、重複 ID（F13 blocking）は 422 で凍結しない。
    コード・テストの SHA は証拠の Git に置いた tree の SHA、git_ref は実在する P1 commit。

    取引は3つに分ける（interfaces §9.6。コンテナの実行中に書き込みの取引を持たないため）。
    1. P1 snapshot と gate_run を確定する。
    2. 取引の外で L2 の contract_run（purpose='p1_contract'）を呼ぶ。runs への書き込みは L2 が行う。
    3. attempts.transition で FROZEN にする（証拠の確認・監査・冪等記録）。
    2・3 で止まっても AUTHORING のままで、同じ中身の再送は 1 の行を使い直して続きから進む。
    contract_run は L2 の関数の差し替え（テスト用）、runner は contract_run に渡す runner。
    source は提出の出どころ（intake の Submission の source）。渡せば commit に submission_source.json を置く。
    source_verified は、HTTP の本文の自己申告なら False（verified: false を付ける）。再送で commit がすでにあれば、
    応答の source はその commit のもの。
    """
    att = attempts.get_attempt(conn, attempt_id)
    _require_owner(att, actor_id)
    code_files = _text_files(code_files, "code_files", allow_empty=False)
    test_files = _text_files(test_files, "test_files", allow_empty=not require_tests)
    source = _source(source, verified=source_verified)
    body_sha = sha_of(_freeze_body(spec_json, code_files, test_files, source))
    operation = attempts.operation_name(AttemptState.FROZEN)

    replay = attempts.find_replay(conn, att.attempt_id, request_id, body_sha, actor_id=actor_id, operation=operation)
    if replay is not None:
        restore_refs_quietly(conn, store, att.attempt_id)
        return _strip_issue(replay["response"]), True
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
    # 遷移で必ず 409 になる凍結のために snapshot を残したり契約実行を走らせたりしない（判定は L1 の証拠要件と同じ）。
    if conn.execute("SELECT 1 FROM decisions WHERE attempt_id=? AND phase='P1'", (att.attempt_id,)).fetchone() is None:
        raise StateConflict("P1 の判断ログがない（先に判断を記録する）")

    try:
        code_sha = store.put_tree(_encode(code_files))
        test_sha = store.put_tree(_encode(test_files))
        tree = store.put_tree(_snapshot_tree(spec_json, code_files, test_files, source))
    except EvidenceError as exc:
        raise InvalidRequest(f"ファイルのパスが不正: {exc}") from exc
    commit = store.make_commit(tree, draft["git_ref"], f"p1 {att.attempt_id}")

    # 1. P1 snapshot と形式ゲートの記録を先に確定する（契約実行が snapshot_id を参照するため）。
    snapshot_id, gate_run_id, commit = _write_snapshot(
        conn, att.attempt_id, phase="P1", expected_revision=expected_revision, spec_sha=spec.spec_sha,
        code_sha=code_sha, test_sha=test_sha, parent_snapshot_id=draft["snapshot_id"], commit=commit,
        gate_result=result,
    )
    # 2. 取引の外で契約実行（P1）。infra_error でも凍結は進める（interfaces §9.6）。
    contract = _run_contract(conn, att.attempt_id, snapshot_id, CONTRACT_PURPOSE_P1, contract_run=contract_run,
                             runner=runner)

    # 3. 遷移。証拠（snapshot・gate_run・runs）は 1・2 で書いてあるので effects はない。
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
        "contract": contract,
    }
    _put_stored_source(response, store, commit, source)
    issue = new_id("iss_")
    attempts.transition(
        conn, att.attempt_id, to_state=AttemptState.FROZEN, expected_revision=expected_revision,
        request_id=request_id, body_sha=body_sha, actor_id=actor_id, effects=(),
        response={**response, ISSUE_KEY: issue},
    )
    stored = attempts.find_replay(conn, att.attempt_id, request_id, body_sha, actor_id=actor_id, operation=operation)
    final, replayed = _settle(stored["response"], issue)
    try:
        store.publish_ref(att.attempt_id, "P1", final["git_commit"])
    except EvidenceError:
        log.exception("DB の確定後に ref を張れなかった: attempt=%s", att.attempt_id)
    return final, replayed


# ---------------------------------------------------------------- P2 凍結と出題の準備

def _recorded_mutation_run(conn, attempt_id: str, snapshot_id: str, run_id) -> bool:
    """run_id が、この attempt・P2 snapshot の変異の Run として runs にあるか。"""
    if not isinstance(run_id, str) or not run_id:
        return False
    return conn.execute(
        "SELECT 1 FROM runs WHERE run_id=? AND attempt_id=? AND snapshot_id=? AND purpose='mutation'",
        (run_id, attempt_id, snapshot_id),
    ).fetchone() is not None


def _prepare_quiz_pair(conn, att: Attempt, store: EvidenceStore, code_sha: str, snapshot_id: str, *,
                       prepare=None, quiz_runner=None, runner=None, resolver=None):
    """L4 の prepare_quiz で変異ペアを作り、(pair, template, order) を返す。

    変異の Run は L2 の mutation_runner（中身は contract_run(purpose='mutation')）で動かし、runs に記録する
    （interfaces §9.6）。quiz_runner はその実行器（L2 の実行器のオブジェクトか方式の文字列）で、
    省けば runner（契約実行と同じ方式）を使う。
    準備できなければ PreparationPending を送出する（L4 の UndecidedPolicy・TemplateInvalid も同じ扱い）。
    原版・変異版の run_id が runs にない場合も、quizzes に入れずに準備保留にする。
    学生の P2 コードはバイト列のまま L4 へ渡すだけで、ホストでは実行しない。
    """
    from n1.change.materials import ExamMaterials, default_resolver
    from n1.core.manifest import get_exam_version
    from n1.mutation import (PreparationPending, TemplateInvalid, UndecidedPolicy, candidate_order,
                             load_template, manifest_reader, prepare_quiz, slot_order)
    from n1.runner.service import mutation_runner, read_code_tree

    try:
        ev = get_exam_version(conn, att.exam_version_id)
        resolver = resolver or default_resolver()
        read = manifest_reader(ev.manifest, resolver)
        templates = {tid: load_template(doc, read)
                     for tid, doc in ExamMaterials(ev.manifest, resolver).templates().items()}
        candidates = candidate_order(list(templates.values()), ev.selected_card)
    except (StateConflict, TemplateInvalid) as exc:
        raise PreparationPending("materials_unavailable", str(exc)) from exc
    files, _skipped = read_code_tree(store, code_sha)
    exec_runner = mutation_runner(conn, attempt_id=att.attempt_id, snapshot_id=snapshot_id,
                                  runner=quiz_runner if quiz_runner is not None else runner, store=store)
    try:
        pair = (prepare or prepare_quiz)(conn, att.attempt_id, files, candidates, read, runner=exec_runner)
        template = templates[pair.template_id]
        order = slot_order(template)
    except UndecidedPolicy as exc:
        raise PreparationPending(exc.reason, exc.detail) from exc
    except InvalidRequest as exc:  # mutation_runner が台本・limits の不一致を返した
        raise PreparationPending("mutation_run_invalid", str(exc)) from exc
    missing = [rid for rid in (pair.original_run_id, pair.mutant_run_id)
               if not _recorded_mutation_run(conn, att.attempt_id, snapshot_id, rid)]
    if missing:
        raise PreparationPending("mutation_run_unrecorded", {"run_ids": missing})
    return pair, template, order


def _record_quiz_pending(conn, attempt_id: str, *, actor_id: str, snapshot_id: str, reason: str, detail) -> None:
    """準備保留を audit_events に追記する（状態は REVISING のまま。再送で続きから準備し直す）。"""
    payload = {"snapshot_id": snapshot_id, "reason": reason, "detail": detail}
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "INSERT INTO audit_events(event_id, actor_id, action, target, payload_json, server_time_utc)"
            " VALUES (?,?,?,?,?,?)",
            (new_id("ev_"), actor_id, QUIZ_PENDING_ACTION, attempt_id,
             json.dumps(payload, ensure_ascii=False, default=str, sort_keys=True), utc_now()),
        )
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def p2_snapshot_exists(conn, attempt_id: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM snapshots WHERE attempt_id=? AND phase='P2'", (attempt_id,)
    ).fetchone() is not None


def require_p2_editable(conn, att: Attempt) -> None:
    """凍結した P2 は変えない。REVISING で P2 snapshot があれば（準備保留中）、改訂と生成は 409。"""
    if AttemptState(att.state) == AttemptState.REVISING and p2_snapshot_exists(conn, att.attempt_id):
        raise StateConflict("P2 は凍結済み（出題の準備を待っている。同じ内容で凍結を再送する）")


def freeze_p2(conn, attempt_id: str, *, actor_id: str, request_id: str, expected_revision: int,
              spec_json, code_files, test_files, store: EvidenceStore, require_tests: bool = True,
              contract_run=None, runner=None, quiz_runner=None, prepare=None,
              materials_resolver=None, source: dict | None = None, source_verified: bool = True) -> tuple[dict, bool]:
    """REVISING -> PREDICTING（P2 の凍結）。戻り値は (応答, 再送かどうか)。

    設計 §3.2「P2を不変保存し、YES/NOのペアと鍵参照が揃ってから遷移」。手順は次のとおり。
    1. P2 snapshot（親は P1）と gate_run を1取引で確定する。
    2. 取引の外で L2 の contract_run を p2_contract・f2p・p2p の順に呼ぶ（infra_error でも先へ進む）。
    3. L4 の prepare_quiz で変異ペアを作り、slot_order で表示順を決め、quiz_effects を遷移の effects にする。
    4. attempts.transition で PREDICTING にする（quizzes・quiz_keys・監査・冪等記録を同じ取引で書く）。
    3 で準備できなければ遷移せず、REVISING のまま凍結 P2 を残して準備保留を返す（応答の quiz.pending が
    True、state は REVISING）。同じ中身の再送は 1 の行と ok の Run を使い直し、3 からやり直す。
    変異の Run は L2 の mutation_runner で動かして runs に記録し、quizzes の run_id は runs の run_id にする。
    quiz_runner は変異の Run の実行器（省けば runner）、prepare は L4 の prepare_quiz の差し替え（テスト用）。
    source は freeze_p1 と同じ（渡せば commit に submission_source.json を置く）。
    """
    from n1.mutation import PreparationPending, quiz_effects

    att = attempts.get_attempt(conn, attempt_id)
    _require_owner(att, actor_id)
    code_files = _text_files(code_files, "code_files", allow_empty=False)
    test_files = _text_files(test_files, "test_files", allow_empty=not require_tests)
    source = _source(source, verified=source_verified)
    body_sha = sha_of(_freeze_body(spec_json, code_files, test_files, source))
    operation = attempts.operation_name(AttemptState.PREDICTING)

    replay = attempts.find_replay(conn, att.attempt_id, request_id, body_sha, actor_id=actor_id, operation=operation)
    if replay is not None:
        restore_refs_quietly(conn, store, att.attempt_id)
        return _strip_issue(replay["response"]), True
    if att.revision != expected_revision:
        raise RevisionConflict(f"revision が一致しない（現在 {att.revision}）")
    if att.state != AttemptState.REVISING:
        raise StateConflict(f"P2 を凍結できる状態ではない（{att.state.value}）")
    require_part2_open(conn, att)
    # 変更票（M1 の転換時の判断。interfaces §9.10）がなければ、snapshot も Run も作らずに 409。
    # 凍結済みの P2 の再送（出題の準備の保留）は、求める前に凍結した Attempt を遡って止めないよう確かめない。
    if (not p2_snapshot_exists(conn, att.attempt_id)
            and conn.execute("SELECT 1 FROM change_tickets WHERE attempt_id=?", (att.attempt_id,)).fetchone() is None):
        raise StateConflict("変更票を出してから P2 を凍結する（change-ticket）")

    spec = parse(spec_json)
    result = gate_for_snapshot(spec, phase="p2")
    f13 = next(r for r in result["rules"] if r["rule_id"] == "F13")
    if f13["evidence"].get("blocking"):
        raise InvalidRequest("要件・AC の ID が重複しているので凍結できない（F13）")

    p1 = conn.execute(
        "SELECT snapshot_id, git_ref FROM snapshots WHERE attempt_id=? AND phase='P1'", (att.attempt_id,)
    ).fetchone()
    if p1 is None:
        raise StateConflict("P1 の snapshot がない")

    try:
        code_sha = store.put_tree(_encode(code_files))
        test_sha = store.put_tree(_encode(test_files))
        tree = store.put_tree(_snapshot_tree(spec_json, code_files, test_files, source))
    except EvidenceError as exc:
        raise InvalidRequest(f"ファイルのパスが不正: {exc}") from exc
    commit = store.make_commit(tree, p1["git_ref"], f"p2 {att.attempt_id}")

    # 1. P2 snapshot と形式ゲートの記録。
    snapshot_id, gate_run_id, commit = _write_snapshot(
        conn, att.attempt_id, phase="P2", expected_revision=expected_revision, spec_sha=spec.spec_sha,
        code_sha=code_sha, test_sha=test_sha, parent_snapshot_id=p1["snapshot_id"], commit=commit,
        gate_result=result,
    )
    # 2. 取引の外で契約実行（P2・F2P・P2P）。
    contracts = {
        purpose: _run_contract(conn, att.attempt_id, snapshot_id, purpose, contract_run=contract_run, runner=runner)
        for purpose in CONTRACT_PURPOSES_P2
    }
    # 2b. P1 の snapshot にも p2_contract を1回動かす（比較の診断だけ。interfaces §9.17）。
    _run_p1_comparison(conn, att.attempt_id, p1["snapshot_id"], contract_run=contract_run, runner=runner)
    base = {
        "attempt_id": att.attempt_id,
        "snapshot_id": snapshot_id,
        "parent_snapshot_id": p1["snapshot_id"],
        "spec_sha": spec.spec_sha,
        "code_sha": code_sha,
        "student_test_sha": test_sha,
        "git_commit": commit,
        "gate_run_id": gate_run_id,
        "gate": {"label": GATE_LABEL, **result},
        "contracts": contracts,
    }
    _put_stored_source(base, store, commit, source)
    # 3. 出題の準備（取引の外。変異の Run を動かす）。
    try:
        pair, template, order = _prepare_quiz_pair(
            conn, att, store, code_sha, snapshot_id, prepare=prepare, quiz_runner=quiz_runner, runner=runner,
            resolver=materials_resolver,
        )
    except PreparationPending as exc:
        _record_quiz_pending(conn, att.attempt_id, actor_id=actor_id, snapshot_id=snapshot_id,
                             reason=exc.reason, detail=exc.detail)
        _publish_quietly(store, att.attempt_id, "P2", commit)
        pending = {**base, "state": AttemptState.REVISING.value, "revision": expected_revision,
                   "quiz": {"pending": True, "reason": exc.reason}}
        return pending, False

    # 4. 遷移。quizzes・quiz_keys は遷移の effects として同じ取引で書く。
    quiz_ids = (new_id("q_"), new_id("q_"))
    effects, views = quiz_effects(pair, template, order, attempt_id=att.attempt_id, p2_snapshot_id=snapshot_id,
                                  quiz_ids=quiz_ids)
    response = {**base, "state": AttemptState.PREDICTING.value, "revision": expected_revision + 1,
                "quiz": {"pending": False, "quiz_ids": list(quiz_ids), "problems": views}}
    issue = new_id("iss_")
    attempts.transition(
        conn, att.attempt_id, to_state=AttemptState.PREDICTING, expected_revision=expected_revision,
        request_id=request_id, body_sha=body_sha, actor_id=actor_id, effects=effects,
        response={**response, ISSUE_KEY: issue},
    )
    stored = attempts.find_replay(conn, att.attempt_id, request_id, body_sha, actor_id=actor_id, operation=operation)
    final, replayed = _settle(stored["response"], issue)
    _publish_quietly(store, att.attempt_id, "P2", final["git_commit"])
    return final, replayed


def _publish_quietly(store: EvidenceStore, attempt_id: str, phase: str, commit: str) -> None:
    try:
        store.publish_ref(attempt_id, phase, commit)
    except EvidenceError:
        log.exception("DB の確定後に ref を張れなかった: attempt=%s phase=%s", attempt_id, phase)


# ---------------------------------------------------------------- 凍結の振り分け

_FREEZE_OPERATIONS = {
    attempts.operation_name(AttemptState.FROZEN): "P1",
    attempts.operation_name(AttemptState.PREDICTING): "P2",
}


def recorded_freeze_phase(conn, attempt_id: str, request_id: str) -> str | None:
    """この要求 ID で記録済みの凍結の段階（"P1"・"P2"）。記録がない・凍結以外の操作なら None。

    凍結の再送は、今の状態ではなく記録した操作の種別で P1・P2 に振り分ける。P2 の凍結のあとは
    PREDICTING なので、状態で振り分けると再送が P1 の凍結へ回って 409 になるため。
    実行者・本文の照合は振り分け先の find_replay が行う。
    """
    row = conn.execute(
        "SELECT response_json FROM idempotency WHERE scope=? AND request_id=?", (attempt_id, request_id)
    ).fetchone()
    if row is None:
        return None
    try:
        operation = json.loads(row["response_json"]).get("operation")
    except (TypeError, ValueError, AttributeError):
        return None
    return _FREEZE_OPERATIONS.get(operation)


def freeze_phase_for(conn, att: Attempt, request_id: str) -> str:
    """凍結の要求を P1・P2 のどちらで扱うか。記録済みの要求 ID はその種別、そうでなければ今の状態で決める。"""
    recorded = recorded_freeze_phase(conn, att.attempt_id, request_id)
    if recorded is not None:
        return recorded
    return "P2" if AttemptState(att.state) == AttemptState.REVISING else "P1"


# ---------------------------------------------------------------- UI 向けの凍結

def freeze(conn, attempt_id: str, *, actor_id: str, request_id: str, expected_revision: int,
           spec_json: dict | None = None, code_files: dict | None = None, test_files: dict | None = None,
           store: EvidenceStore | None = None, provider=None, contract_run=None, runner=None,
           quiz_runner=None, source: dict | None = None, source_verified: bool = True,
          use_stored_artifact: bool = False) -> Attempt:
    """AUTHORING -> FROZEN、または REVISING -> PREDICTING（UI 向けの形）。凍結後の Attempt を返す。

    REVISING では freeze_p2 を呼ぶ。出題の準備が保留になったら REVISING のままの Attempt を返す。

    spec_json を省くと latest_spec（一時保存がなければ 409）、store を省くと evidence_store_for(conn) を使う。
    code_files と test_files は両方とも必須で、どちらかが None なら 422（何も記録せず、状態も変えない。
    interfaces §9.19）。
    use_stored_artifact=True のときだけ、保存した仕様を provider（既定は n1.generation.default_provider()）で
    再生した生成物を split_generated で分けて使う。学生テストには再生データの x_test_files も加え、生成物に
    テストがなければ空の tree として固定する。このとき code_files・test_files・source を一緒に渡すと 422。
    contract_run・runner は freeze_p1 にそのまま渡す（既定は L2 の contract_run と Config.runner_mode）。
    source（intake の Submission の source）は freeze_p1・freeze_p2 にそのまま渡す。
    """
    att = attempts.get_attempt(conn, attempt_id)
    _require_owner(att, actor_id)
    if use_stored_artifact:
        if code_files is not None or test_files is not None or source is not None:
            raise InvalidRequest("保存済みの生成物を使う指定と、code_files・test_files・source は同時に渡せない")
    elif code_files is None or test_files is None:
        raise InvalidRequest("code_files と test_files が必要（提出するファイルがない）")
    p2 = freeze_phase_for(conn, att, request_id) == "P2"
    if spec_json is None:
        spec_json = latest_spec(conn, attempt_id)
        if spec_json is None:
            raise StateConflict("保存した仕様がない（先に仕様を保存する）")
    require_tests = True
    if use_stored_artifact:
        if provider is None:
            provider = default_provider()
        artifact = provider.generate(spec_json, attempt_id=attempt_id, phase="P2" if p2 else "P1",
                                     request_id=request_id)
        code_files, test_files = split_generated(dict(artifact.files))
        test_files.update(artifact.test_files)  # 再生データの x_test_files（student_test_sha の元）
        require_tests = False
    store = store or evidence_store_for(conn)
    if p2:
        freeze_p2(conn, attempt_id, actor_id=actor_id, request_id=request_id, expected_revision=expected_revision,
                  spec_json=spec_json, code_files=code_files, test_files=test_files, store=store,
                  require_tests=require_tests, contract_run=contract_run, runner=runner, quiz_runner=quiz_runner,
                  source=source, source_verified=source_verified)
        return attempts.get_attempt(conn, attempt_id)
    freeze_p1(conn, attempt_id, actor_id=actor_id, request_id=request_id, expected_revision=expected_revision,
              spec_json=spec_json, code_files=code_files, test_files=test_files, store=store,
              require_tests=require_tests, contract_run=contract_run, runner=runner, source=source,
              source_verified=source_verified)
    return attempts.get_attempt(conn, attempt_id)


def freeze_revised(conn, attempt_id: str, *, actor_id: str, request_id: str, expected_revision: int,
                   use_stored_artifact: bool = False, **options) -> Attempt:
    """REVISING -> PREDICTING（UI 向けの形）。n1.specgate.freeze_p2 として公開する。

    REVISING 以外は 409（ただし P2 の凍結として記録済みの要求 ID の再送は、冪等の再送として通す）。
    そのほかは freeze と同じ（code_files・test_files が必須で、保存済みの生成物を使うのは
    use_stored_artifact=True のときだけ）。options は freeze にそのまま渡す。
    出題の準備が保留になったら、REVISING のままの Attempt を返す（audit に quiz.pending が残る）。
    """
    att = attempts.get_attempt(conn, attempt_id)
    _require_owner(att, actor_id)
    if freeze_phase_for(conn, att, request_id) != "P2":
        raise StateConflict(f"P2 の凍結は REVISING でだけできる（今は {att.state}）")
    return freeze(conn, attempt_id, actor_id=actor_id, request_id=request_id,
                  expected_revision=expected_revision, use_stored_artifact=use_stored_artifact, **options)
