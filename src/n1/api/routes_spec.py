"""L3 の HTTP: 形式ゲート（M7）、判断ログ（M1）、生成ガードと再生（M2）、仕様の一時保存、P1・P2 の凍結。

状態を変える要求は X-Request-Id と If-Match を必須にし、同じ要求 ID の再送には保存済みの応答を返す。
学生向けの応答には、仕様・判定・生成物だけを入れ、期待値・鍵・カードは入れない。
"""

from __future__ import annotations

import json

from n1.api.deps import mutation_headers, open_db, require_user
from n1.api.render import escape, join_raw, render
from n1.api.router import Request, Response, Router
from n1.contracts import Attempt, AttemptState, Forbidden, InvalidRequest, StateConflict
from n1.core import attempts, canonical
from n1.core.db import new_id, utc_now
from n1.generation import (
    GenerationProvider,
    check_allowed_in,
    default_provider,
    require_part2_open,
)
from n1.specgate import GATE_LABEL, parse, run_gate
from n1.specgate import assets as gate_assets
from n1.specgate import decisions as m1
from n1.specgate import m3, service, slides

router = Router()

OP_DECISION = "spec.decision"
OP_GENERATE = service.OP_GENERATE
REPLAY_LABEL = "Replayed artifact (saved output, not generated now)"


# ---------------------------------------------------------------- 共通

def _load_attempt_for_read(req: Request, conn) -> tuple[object, Attempt]:
    user = require_user(req, conn)
    att = attempts.get_attempt(conn, req.path_params["attempt_id"])
    if not attempts.can_read(conn, att, user.user_id):
        raise Forbidden("この Attempt を読む権限がない")
    return user, att


def _load_attempt_for_owner(req: Request, conn) -> tuple[object, Attempt]:
    user = require_user(req, conn)
    att = attempts.get_attempt(conn, req.path_params["attempt_id"])
    if att.student_id != user.user_id:
        raise Forbidden("本人だけが操作できる")
    return user, att


def _body_object(req: Request) -> dict:
    body = req.json()
    if not isinstance(body, dict):
        raise InvalidRequest("本文は JSON オブジェクト")
    return body


_sha = service.sha_of
_append_without_transition = service.append_without_transition


def _provider(req: Request) -> GenerationProvider:
    """ctx.generation_provider があればそれを使う。なければ再生データの置き場所を
    ctx.replay_dir → 環境変数 N1_REPLAY_DIR → 既定の順に決めて作る（データがなければ生成は 503）。"""
    provider = getattr(req.ctx, "generation_provider", None)
    if provider is None:
        provider = default_provider(getattr(req.ctx, "replay_dir", None))
        req.ctx.generation_provider = provider
    return provider


def _json_response(body: dict, *, replayed: bool = False, status: int = 200) -> Response:
    headers = []
    if replayed:
        headers.append(("Idempotent-Replay", "true"))
    return Response.json(body, status, headers)


def _default_gate_phase(state: AttemptState) -> str:
    if state == AttemptState.DRAFT:
        return "draft"
    if state in (AttemptState.REVISING, AttemptState.PREDICTING, AttemptState.ORAL_PENDING,
                 AttemptState.READY, AttemptState.FINAL):
        return "p2"
    return "p1"


# ---------------------------------------------------------------- 形式ゲート（M7）

@router.post("/attempts/{attempt_id}/gate")
def gate_preview(req: Request) -> Response:
    """作業中の仕様を判定して返す（記録しない）。記録は凍結のときに snapshot と結び付けて書く。"""
    with open_db(req) as conn:
        _, att = _load_attempt_for_read(req, conn)
        body = _body_object(req)
        spec = parse(body.get("spec"))
        phase = body.get("phase") or _default_gate_phase(att.state)
        a = gate_assets.default()
        result = run_gate(spec, phase=phase, ruleset_version=a.ruleset_version,
                          dictionary_version=a.dictionary_version, assets=a)
        return Response.json({"label": GATE_LABEL, "spec_sha": spec.spec_sha, "phase": phase, "recorded": False, **result})


def _gate_runs(conn, attempt_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT g.gate_run_id, g.snapshot_id, s.phase, s.spec_sha, g.ruleset_version, g.dictionary_version,"
        " g.result_json, g.created_at_utc FROM gate_runs g JOIN snapshots s ON s.snapshot_id=g.snapshot_id"
        " WHERE g.attempt_id=? ORDER BY g.created_at_utc, g.gate_run_id",
        (attempt_id,),
    ).fetchall()
    out = []
    for r in rows:
        result = json.loads(r["result_json"])
        out.append({
            "gate_run_id": r["gate_run_id"], "snapshot_id": r["snapshot_id"], "phase": r["phase"],
            "spec_sha": r["spec_sha"], "created_at_utc": r["created_at_utc"], **result,
        })
    return out


@router.get("/attempts/{attempt_id}/gate_runs")
def list_gate_runs(req: Request) -> Response:
    with open_db(req) as conn:
        _, att = _load_attempt_for_read(req, conn)
        return Response.json({"label": GATE_LABEL, "gate_runs": _gate_runs(conn, att.attempt_id)})


_STATUS_TEXT = {"pass": "pass", "missing": "missing", "flag": "flag", "na": "N/A"}

_GATE_PAGE = """<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><title>Format gate</title></head>
<body>
<h1>形式ゲート</h1>
<p><strong>$label</strong></p>
<p>Attempt $attempt_id</p>
$runs
</body></html>
"""


def _render_gate_run(run: dict) -> str:
    rows = []
    for rule in run["rules"]:
        locs = ", ".join(f'{l["path"]} {l["start"]}–{l["end"]}' for l in rule["locations"])
        rows.append(
            "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>"
            % (escape(rule["rule_id"]), escape(_STATUS_TEXT.get(rule["status"], rule["status"])),
               escape(locs), escape(rule.get("suggestion") or ""))
        )
    rate = run.get("format_rate")
    rate_text = f'{rate["num"]}/{rate["den"]}' if rate else "N/A"
    return (
        "<section><h2>%s（%s）</h2><p>ruleset %s / dictionary %s / 形式の充足 %s</p>"
        "<table><thead><tr><th>規則</th><th>状態</th><th>位置</th><th>提案</th></tr></thead><tbody>%s</tbody></table></section>"
        % (escape(run["phase"]), escape(run["spec_sha"]), escape(run["ruleset_version"]),
           escape(run["dictionary_version"]), escape(rate_text), "".join(rows))
    )


@router.get("/attempts/{attempt_id}/gate.html")
def gate_page(req: Request) -> Response:
    with open_db(req) as conn:
        _, att = _load_attempt_for_read(req, conn)
        runs = _gate_runs(conn, att.attempt_id)
    body = join_raw([_render_gate_run(r) for r in runs]) if runs else join_raw(["<p>記録された判定はまだない。</p>"])
    return Response.html(render(_GATE_PAGE, label=GATE_LABEL, attempt_id=att.attempt_id, runs=body))


# ---------------------------------------------------------------- 判断ログ（M1）

_DECISION_STATES = {AttemptState.AUTHORING: "P1", AttemptState.REVISING: "P2"}


@router.post("/attempts/{attempt_id}/decisions/check")
def check_decision(req: Request) -> Response:
    """一時保存の前の確認。保存はせず、確定に足りない点だけを返す。"""
    with open_db(req) as conn:
        _load_attempt_for_owner(req, conn)
        body = _body_object(req)
    found = m1.problems(body)
    return Response.json({"complete": not found, "problems": found, "missing_fields": m1.missing_fields(body)})


@router.post("/attempts/{attempt_id}/decisions")
def add_decision(req: Request) -> Response:
    """4欄のそろった判断を確定して追記する。サーバー日時はここで付ける。"""
    with open_db(req) as conn:
        user, att = _load_attempt_for_owner(req, conn)
        request_id, revision = mutation_headers(req)
        body = _body_object(req)
        body_sha = _sha(body)

        def check(current: Attempt) -> None:
            if current.state not in _DECISION_STATES:
                raise StateConflict(f"この状態では判断ログを確定できない（{current.state.value}）")
            require_part2_open(conn, current)  # REVISING（Part 2）は予測の確定後だけ

        def build(current: Attempt):
            values = m1.validate(body)
            decision_id = new_id("d_")
            now = utc_now()
            phase = _DECISION_STATES[current.state]
            refs = canonical.dumps(values["requirement_refs"]).decode("utf-8")
            effect = (
                "INSERT INTO decisions(decision_id, attempt_id, phase, reason, requirement_refs,"
                " rejected_alternative, cost, server_time_utc) VALUES (?,?,?,?,?,?,?,?)",
                (decision_id, current.attempt_id, phase, values["reason"], refs,
                 values["rejected_alternative"], values["cost"], now),
            )
            response = {
                "decision_id": decision_id, "attempt_id": current.attempt_id, "phase": phase,
                "reason": values["reason"], "requirement_refs": values["requirement_refs"],
                "rejected_alternative": values["rejected_alternative"], "cost": values["cost"],
                "server_time_utc": now, "revision": current.revision,
            }
            return [effect], response

        response, replayed = _append_without_transition(
            conn, att.attempt_id, user_id=user.user_id, request_id=request_id, revision=revision,
            body_sha=body_sha, operation=OP_DECISION, check=check, build=build,
        )
        return _json_response(response, replayed=replayed, status=200 if replayed else 201)


@router.get("/attempts/{attempt_id}/decisions")
def list_decisions(req: Request) -> Response:
    with open_db(req) as conn:
        _, att = _load_attempt_for_read(req, conn)
        rows = conn.execute(
            "SELECT * FROM decisions WHERE attempt_id=? ORDER BY server_time_utc, decision_id", (att.attempt_id,)
        ).fetchall()
        return Response.json({"decisions": [m1.row_to_dict(r) for r in rows]})


# ---------------------------------------------------------------- 生成（M2）

@router.post("/attempts/{attempt_id}/generate")
def generate(req: Request) -> Response:
    """生成ガードを通った本人の要求にだけ、保存済み生成物を再生して返す。

    生成への入力は本文の spec だけ（期待値・鍵・カードは渡さない）。応答の is_replay で再生を示す。
    """
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = attempts.get_attempt(conn, req.path_params["attempt_id"])
        check_allowed_in(conn, att, user.user_id)  # 本文を読む前に 403／409（REVISING は予測の確定も）
        request_id, revision = mutation_headers(req)
        body = _body_object(req)
        if body.get("spec") is None:
            raise InvalidRequest("spec が要る")
        artifact = service.generate(
            conn, att.attempt_id, actor_id=user.user_id, request_id=request_id, spec_json=body["spec"],
            expected_revision=revision, provider=_provider(req),
        )
        meta = artifact.meta
        response = {
            "artifact_id": meta["artifact_id"], "attempt_id": meta["attempt_id"], "phase": meta["phase"],
            "spec_sha": meta["spec_sha"], **artifact.to_dict(),
            "label": REPLAY_LABEL if artifact.is_replay else "Generated",
        }
        replayed = meta["replayed"]
        return _json_response(response, replayed=replayed, status=200 if replayed else 201)


@router.get("/attempts/{attempt_id}/generations")
def list_generations(req: Request) -> Response:
    with open_db(req) as conn:
        _, att = _load_attempt_for_read(req, conn)
        rows = conn.execute(
            "SELECT artifact_id, snapshot_id, provider, artifact_sha, is_replay, request_id, created_at_utc"
            " FROM generation_artifacts WHERE attempt_id=? ORDER BY created_at_utc, artifact_id",
            (att.attempt_id,),
        ).fetchall()
        items = [{**dict(r), "is_replay": bool(r["is_replay"])} for r in rows]
        return Response.json({"generations": items})


# ---------------------------------------------------------------- 凍結（P1: AUTHORING -> FROZEN、P2: REVISING -> PREDICTING）

@router.post("/attempts/{attempt_id}/freeze")
def freeze_p1(req: Request) -> Response:
    """仕様・コード・テストを固定する。Attempt の状態で P1 と P2 を振り分ける（記録済みの要求 ID の再送は、
    記録した操作の種別で振り分ける）。

    - AUTHORING: P1 として固定し、snapshot と形式ゲートの記録・P1 の契約実行を経て FROZEN へ進める。
      応答の contract に run_id・status・runner・pending を返す。判断ログ（P1）は先に /decisions で確定しておく。
    - REVISING: P2 として固定し、契約実行（p2_contract・f2p・p2p）と出題の準備を経て PREDICTING へ進める。
      応答の contracts と quiz（problems は学生向けで鍵を含まない）を返す。準備できなければ 202 で、
      state は REVISING、quiz.pending が True。同じ本文の再送で準備をやり直す。
    契約実行は Config.runner_mode（podman・fake）で動かす。重複 ID（F13 blocking）は凍結しない。
    本文の source（任意。n1.specgate.intake の Submission の source）は、凍結版の commit に
    submission_source.json として残す。ここで受け取る source は自己申告なので verified: false を付ける
    （サーバーが取り込んだものは画面（L6）が intake を呼び、verified: true で残る）。
    """
    with open_db(req) as conn:
        user, att = _load_attempt_for_owner(req, conn)
        request_id, revision = mutation_headers(req)
        body = _body_object(req)
        # 再送は記録した操作の種別で振り分ける（P2 の凍結のあとは PREDICTING なので、状態では決められない）。
        phase = service.freeze_phase_for(conn, att, request_id)
        freeze = service.freeze_p2 if phase == "P2" else service.freeze_p1
        final, replayed = freeze(
            conn, att.attempt_id, actor_id=user.user_id, request_id=request_id, expected_revision=revision,
            spec_json=body.get("spec"), code_files=body.get("code_files"), test_files=body.get("test_files"),
            store=req.ctx.evidence, runner=_runner_mode(req), source=body.get("source"),
            source_verified=False,  # HTTP の本文の source は自己申告（interfaces §9.14）
        )
        pending = bool(final.get("quiz", {}).get("pending"))
        return _json_response(final, replayed=replayed, status=202 if pending else 200)


def _runner_mode(req: Request) -> str | None:
    """契約実行の方式（Config.runner_mode）。設定がなければ None（L2 の configure の既定に従う）。"""
    return getattr(getattr(req.ctx, "config", None), "runner_mode", None)


# ---------------------------------------------------------------- 発表用スライドの PDF（interfaces §9.9）

@router.post("/attempts/{attempt_id}/slides")
def upload_slides(req: Request) -> Response:
    """PDF（multipart の欄 slides）を証拠の Git に置く。本人だけ。P1 の凍結のあとから P2 の凍結の前まで。"""
    with open_db(req) as conn:
        user, att = _load_attempt_for_owner(req, conn)
        request_id, revision = mutation_headers(req)
        files = [p for p in req.multipart() if p.name == "slides" and p.filename is not None]
        if len(files) != 1:
            raise InvalidRequest("multipart の欄 slides にファイルを1つ付ける")
        result, replayed = slides.upload_slides(
            conn, att.attempt_id, files[0].data, actor_id=user.user_id, request_id=request_id,
            expected_revision=revision, store=req.ctx.evidence,
        )
        return _json_response(result, replayed=replayed, status=200)


@router.get("/attempts/{attempt_id}/slides")
def get_slides(req: Request) -> Response:
    """提出済みの PDF を返す（本人と教授）。中身は変換せず、attachment で返す。"""
    with open_db(req) as conn:
        _, att = _load_attempt_for_read(req, conn)
        _, data = slides.read_slides(conn, att.attempt_id, store=req.ctx.evidence)
    return Response(200, data, "application/pdf", [
        ("Content-Disposition", 'attachment; filename="slides.pdf"'),
        ("X-Content-Type-Options", "nosniff"),
    ])


# ---------------------------------------------------------------- 作業中の仕様の一時保存

@router.post("/attempts/{attempt_id}/spec")
def save_spec(req: Request) -> Response:
    """作業中の仕様を一時保存する（状態は変えない）。本人・AUTHORING／REVISING だけ。"""
    with open_db(req) as conn:
        user, att = _load_attempt_for_owner(req, conn)
        request_id, revision = mutation_headers(req)
        body = _body_object(req)
        result = service.save_spec(conn, att.attempt_id, body.get("spec"), actor_id=user.user_id,
                                   request_id=request_id, expected_revision=revision)
        replayed = result.pop("replayed")
        return _json_response(result, replayed=replayed, status=200 if replayed else 201)


@router.get("/attempts/{attempt_id}/spec")
def get_spec(req: Request) -> Response:
    """一時保存した最新の仕様（読める人だけ）。"""
    with open_db(req) as conn:
        _, att = _load_attempt_for_read(req, conn)
        spec = service.latest_spec(conn, att.attempt_id)
        return Response.json({"attempt_id": att.attempt_id, "spec": spec,
                              "spec_sha": canonical.sha256(spec) if spec is not None else None})


# ---------------------------------------------------------------- M3 行列と traceability.md（凍結した版から）

def _ledger(req: Request) -> dict | None:
    return getattr(req.ctx, "ledger", None)


@router.get("/attempts/{attempt_id}/matrix")
def get_matrix(req: Request) -> Response:
    """凍結した版（?phase=P1|P2、省くと最新）の M3 行列。読める人だけ。学生コードは AST で読むだけ。

    根拠（evidence）の file は同じ commit の中のパスで、/matrix/source で同じ版の本文を開ける。
    """
    with open_db(req) as conn:
        _, att = _load_attempt_for_read(req, conn)
        snap, m = m3.snapshot_matrix(conn, req.ctx.evidence, att.attempt_id, phase=req.query_one("phase"),
                                     ledger=_ledger(req))
        return Response.json({"attempt_id": att.attempt_id, "snapshot": snap.to_dict(), **m.to_dict()})


@router.get("/attempts/{attempt_id}/matrix/source")
def get_matrix_source(req: Request) -> Response:
    """根拠の表示用：同じ凍結版の spec.json・code/…・tests/… の本文。"""
    with open_db(req) as conn:
        _, att = _load_attempt_for_read(req, conn)
        path = req.query_one("path")
        snap, text = m3.snapshot_source(conn, req.ctx.evidence, att.attempt_id, path or "",
                                        phase=req.query_one("phase"))
        return Response.json({"attempt_id": att.attempt_id, "snapshot": snap.to_dict(), "path": path, "text": text})


@router.get("/attempts/{attempt_id}/traceability.md")
def get_traceability(req: Request) -> Response:
    """traceability.md を凍結した版と判断ログから再生成して返す（保存しない。同じ入力で同じバイト列）。"""
    with open_db(req) as conn:
        _, att = _load_attempt_for_read(req, conn)
        snap, text = m3.traceability(conn, req.ctx.evidence, att.attempt_id, phase=req.query_one("phase"),
                                     ledger=_ledger(req))
    return Response(200, text.encode("utf-8"), "text/markdown; charset=utf-8",
                    [("X-Snapshot-Commit", snap.git_commit)])
