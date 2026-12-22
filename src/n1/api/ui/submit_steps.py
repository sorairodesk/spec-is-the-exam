"""学生の画面 1・2・5 段階目：Submit your repo、It runs、Submit again（L6 提出）。

コードの凍結は submit_freeze の /freeze・/freeze_p2 に送る（隠し欄 next で戻り先の段階を指す）。
スライドの PDF は L3 の slides.upload_slides に渡す（本人・状態・形の検査は L3）。PDF の中身は読まない。
"""

from __future__ import annotations

import importlib
import json
from typing import Any

from n1.api.deps import open_db, require_user
from n1.api.render import Raw
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.contracts import AttemptState, InvalidRequest
from n1.core.evidence import EvidenceError
from n1.web import services as svc
from n1.web.pages import submit_steps as pages
from n1.web.strings import t

router = Router()

STAGE_REPO, STAGE_RUNS, STAGE_AGAIN = 1, 2, 5
SUBMITTED_STATES = tuple(AttemptState(s) for s in ("FROZEN", "CHANGE_OPEN", "REVISING", "PREDICTING", "ORAL_PENDING",
                                                   "READY", "FINAL"))
SLIDES_STATES = (AttemptState.FROZEN, AttemptState.CHANGE_OPEN, AttemptState.REVISING)


def slides_api() -> Any | None:
    """L3 の n1.specgate.slides。なければ None（画面は「Not connected」と出す）。"""
    try:
        return importlib.import_module("n1.specgate.slides")
    except ModuleNotFoundError:
        return None


def p1_source(req: Request, conn, attempt_id: str) -> dict | None:
    """P1 の凍結版に置いた submission_source.json（提出の出どころ）。なければ None。"""
    row = conn.execute("SELECT git_ref FROM snapshots WHERE attempt_id=? AND phase='P1' ORDER BY created_at_utc DESC LIMIT 1",
                       (attempt_id,)).fetchone()
    if row is None:
        return None
    try:
        data = json.loads(req.ctx.evidence.read(row["git_ref"], "submission_source.json").decode("utf-8"))
    except (EvidenceError, ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def p1_contract_run(conn, attempt_id: str):
    return conn.execute(
        "SELECT status, result_json FROM runs WHERE attempt_id=? AND purpose='p1_contract'"
        " ORDER BY created_at_utc DESC, rowid DESC LIMIT 1", (attempt_id,)).fetchone()


@router.get("/ui/attempts/{attempt_id}/submit")
@common.page
def repo_step(req: Request) -> Response:
    services = svc.for_ctx(req.ctx)
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = common.load_attempt(conn, req, user)
        common.require_owner(is_owner)
        body = pages.repo_page(
            att, common.new_request_id(), can_submit=att.state == AttemptState.AUTHORING,
            connected=services.spec.freeze is not None, upload_connected=services.intake.upload_connected,
            github_connected=services.intake.github_connected, submitted=att.state in SUBMITTED_STATES)
        return common.html_response(t("submit_repo_title"), Raw(body), user=user, stage=STAGE_REPO)


@router.get("/ui/attempts/{attempt_id}/runs")
@common.page
def runs_step(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, _, _ = common.load_attempt(conn, req, user)
        facts = None
        if att.state in SUBMITTED_STATES:
            facts = pages.runs_facts(p1_source(req, conn, att.attempt_id), p1_contract_run(conn, att.attempt_id))
        return common.html_response(t("submit_runs_title"), Raw(pages.runs_page(att, facts)), user=user,
                                    stage=STAGE_RUNS)


@router.get("/ui/attempts/{attempt_id}/again")
@common.page
def again_step(req: Request) -> Response:
    services = svc.for_ctx(req.ctx)
    slides = slides_api()
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = common.load_attempt(conn, req, user)
        common.require_owner(is_owner)
        info = slides.slides_info(conn, att.attempt_id, store=req.ctx.evidence) if slides is not None else None
        p2_frozen = conn.execute("SELECT 1 FROM snapshots WHERE attempt_id=? AND phase='P2'",
                                 (att.attempt_id,)).fetchone() is not None
        body = pages.again_page(
            att, common.new_request_id(), code_open=att.state == AttemptState.REVISING and not p2_frozen,
            code_connected=services.spec.freeze_p2 is not None,
            slides_open=att.state in SLIDES_STATES and not p2_frozen, slides_connected=slides is not None,
            slides=info, upload_connected=services.intake.upload_connected,
            github_connected=services.intake.github_connected)
        return common.html_response(t("submit_again_title"), Raw(body), user=user, stage=STAGE_AGAIN)


@router.post("/ui/attempts/{attempt_id}/slides")
@common.page
def upload_slides(req: Request) -> Response:
    """発表用スライドの PDF（multipart の欄 slides）を L3 に渡す。成功したら 5 段階目へ戻す。"""
    slides = svc.require(slides_api(), t("submit_again_slides_what"))
    form: dict[str, list[str]] = {}
    files = []
    for part in req.multipart():
        if part.filename is not None:
            if part.name == "slides" and part.filename:
                files.append(part)
            continue
        form.setdefault(part.name, []).append(bytes(part.data).decode("utf-8", errors="replace"))
    request_id, revision = common.mutation(form)
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = common.load_attempt(conn, req, user)
        common.require_owner(is_owner)
        if len(files) != 1:
            raise InvalidRequest(t("submit_again_slides_missing"))
        slides.upload_slides(conn, att.attempt_id, files[0].data, actor_id=user.user_id, request_id=request_id,
                             expected_revision=revision, store=req.ctx.evidence)
    return Response.redirect(f"/ui/attempts/{att.attempt_id}/again")
