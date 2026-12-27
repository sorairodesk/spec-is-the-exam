"""学生の画面：初稿（L1）、仕様の保存・形式ゲート・コード生成（L3）。"""

from __future__ import annotations

import dataclasses
import json
from typing import Any

from n1.api import app as core_app
from n1.api.deps import open_db, require_user
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.api.ui import _detail as detail_tools
from n1.contracts import SPEC_SCHEMA, Attempt, AttemptState, InvalidRequest, StateConflict
from n1.web import services as svc
from n1.web import views
from n1.web.format import state_label
from n1.web.strings import t

router = Router()


@router.post("/ui/attempts/{attempt_id}/draft")
@common.page
def save_draft(req: Request) -> Response:
    form = common.read_form(req)
    request_id, revision = common.mutation(form)
    doc = {"schema": SPEC_SCHEMA, "fields": {key: common.one(form, key) for key, _, _ in views.SPEC_FIELDS}}
    core_req = dataclasses.replace(
        req,
        body=json.dumps(doc, ensure_ascii=False).encode("utf-8"),
        headers={**req.headers, "content-type": "application/json", "x-request-id": request_id, "if-match": str(revision)},
    )
    core_app.save_draft(core_req)
    return Response.redirect(f"/ui/attempts/{req.path_params['attempt_id']}")


def _reject_float(text: str):
    raise InvalidRequest(t("msg_json_no_float"))


def p1_spec_sha(conn, attempt_id: str) -> str | None:
    """凍結した P1 の spec_sha（P2 の仕様の親。学生の入力ではなくサーバーが決める。interfaces §9.14）。"""
    row = conn.execute("SELECT spec_sha FROM snapshots WHERE attempt_id=? AND phase='P1'", (attempt_id,)).fetchone()
    return row["spec_sha"] if row is not None else None


def spec_from_form(form: dict[str, list[str]], conn=None, att: Attempt | None = None) -> dict:
    spec: dict[str, Any] = {"schema": SPEC_SCHEMA, "fields": {key: common.one(form, key) for key, _, _ in views.SPEC_FIELDS}}
    for table in views.SPEC_TABLES:
        text = common.one(form, table).strip()
        if not text:
            spec[table] = []
            continue
        try:
            value = json.loads(text, parse_float=_reject_float, parse_constant=_reject_float)
        except ValueError as exc:
            raise InvalidRequest(t("msg_json_unreadable", table=table)) from exc
        if not isinstance(value, list):
            raise InvalidRequest(t("msg_json_not_array", table=table))
        spec[table] = value
    parent = p1_spec_sha(conn, att.attempt_id) if conn is not None and att is not None and att.state == AttemptState.REVISING else None
    spec["revision"] = {"parent_spec_sha": parent, "note": common.one(form, "revision_note")}
    return spec


def owner_in_spec_state(req: Request, conn, user) -> tuple[Attempt, bool, bool]:
    att, is_owner, is_prof = common.load_attempt(conn, req, user)
    common.require_owner(is_owner)
    if att.state not in common.GENERATION_STATES:
        raise StateConflict(t("msg_spec_state", state=state_label(att.state.value)))
    return att, is_owner, is_prof


@router.post("/ui/attempts/{attempt_id}/gate")
@common.page
def run_gate(req: Request) -> Response:
    """形式ゲートの照会。状態・得点を変えない（設計 §3.2「照会だけでは状態・得点を変えない」）。"""
    form = common.read_form(req)
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, is_prof = owner_in_spec_state(req, conn, user)
        spec_json = spec_from_form(form, conn, att)
        gate = svc.for_ctx(req.ctx).spec
        parse = svc.require(gate.parse, t("nc_parse"))
        run = svc.require(gate.run_gate, t("nc_run_gate"))
        ruleset, dictionary = common.rules_versions(conn, att.exam_version_id)
        result = run(parse(spec_json), phase=common.GATE_PHASE[att.state], ruleset_version=ruleset,
                     dictionary_version=dictionary)
        return detail_tools.detail(req, conn, user, att, is_owner=is_owner, is_prof=is_prof,
                                   gate_live=result, spec_override=spec_json)


@router.post("/ui/attempts/{attempt_id}/spec")
@common.page
def save_spec(req: Request) -> Response:
    form = common.read_form(req)
    request_id, revision = common.mutation(form)
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, _, _ = owner_in_spec_state(req, conn, user)
        spec_json = spec_from_form(form, conn, att)
        save = svc.require(svc.for_ctx(req.ctx).spec.save_spec, t("nc_save_spec"))
        save(conn, att.attempt_id, spec_json, actor_id=user.user_id, request_id=request_id, expected_revision=revision)
    if common.one(form, "next") == "again":  # 5 段階目の画面から送ったとき
        return Response.redirect(f"/ui/attempts/{att.attempt_id}/again")
    return Response.redirect(f"/ui/attempts/{att.attempt_id}")


@router.post("/ui/attempts/{attempt_id}/generate")
@common.page
def generate(req: Request) -> Response:
    """生成は L3 の generate に任せる（M2 のガード、予測の確定、revision、冪等、generation_artifacts への記録）。

    UI 側の本人・状態の確かめは、フォームを読む前に早く断るためだけに残す（正本は L3 の確かめ）。
    結果は保存済み生成物の再生であることを表示する。
    """
    form = common.read_form(req)
    request_id, revision = common.mutation(form)
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, is_prof = owner_in_spec_state(req, conn, user)
        services = svc.for_ctx(req.ctx)
        do_generate = svc.require(services.spec.generate, t("nc_generate"))
        spec_json = spec_from_form(form, conn, att)
        artifact = do_generate(conn, att.attempt_id, actor_id=user.user_id, request_id=request_id,
                               spec_json=spec_json, expected_revision=revision,
                               provider=services.generation.provider)
        return detail_tools.detail(req, conn, user, att, is_owner=is_owner, is_prof=is_prof,
                                   spec_override=spec_json, generated=artifact)
