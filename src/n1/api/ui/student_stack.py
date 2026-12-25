"""学生の 3 画面目「Why <stack>?」：技術の選定理由（stack_rationale）を書く。保存は L5 の submit_answer に任せる。"""

from __future__ import annotations

from urllib.parse import quote

from n1.api.deps import open_db, require_user
from n1.api.render import Raw
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.contracts import AttemptState, InvalidRequest
from n1.web import services as svc
from n1.web.components import card, chip
from n1.web.pages import common_stages
from n1.web.pages.student_stack import (
    ANSWER_MAX_CHARS, STACK_STAGE, clean_stack_name, stack_form, stack_title,
)
from n1.web.strings import t

router = Router()

EDITABLE_STATES = (AttemptState.DRAFT, AttemptState.AUTHORING)  # L5 の _ANSWER_STATES と同じ


def _stack_url(attempt_id: str, stack: str, *, saved: bool = False) -> str:
    query = []
    if stack:
        query.append(f"stack={quote(stack)}")
    if saved:
        query.append("saved=1")
    return f"/ui/attempts/{attempt_id}/stack" + ("?" + "&".join(query) if query else "")


@router.get("/ui/attempts/{attempt_id}/stack")
@common.page
def stack_view(req: Request) -> Response:
    stack = clean_stack_name(req.query_one("stack"))
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = common.load_attempt(conn, req, user)
        written = svc.for_ctx(req.ctx).written
        latest = svc.require(written.latest_answer, t("nc_written"))
        answer = latest(conn, att.attempt_id, written.stack_rationale)
        editable = is_owner and att.state in EDITABLE_STATES
        form = stack_form(att.attempt_id, stack=stack, body=(answer or {}).get("body", ""),
                          request_id=common.new_request_id(), revision=att.revision, editable=editable)
        title = stack_title(stack)
        notice = t("student_stack_saved") if req.query_one("saved") == "1" else None
        if editable:
            body = common_stages.lead(t("student_stack_lead")) + card(str(form))
        else:
            button = common_stages.next_button(att.attempt_id, att.state.value, STACK_STAGE)
            strip = common_stages.done_strip(chip("ok", t("student_stack_chip_locked")), button,
                                             t("student_stack_waiting"))
            body = common_stages.lead(t("student_stack_lead_locked")) + strip + card(str(form))
        return common.html_response(title, Raw(body), user=user, notice=notice, stage=STACK_STAGE)


@router.post("/ui/attempts/{attempt_id}/stack")
@common.page
def stack_save(req: Request) -> Response:
    form = common.read_form(req)
    request_id, revision = common.mutation(form)
    stack = clean_stack_name(common.one(form, "stack"))
    text = common.one(form, "body")
    if not text.strip():
        raise InvalidRequest(t("student_stack_required"))
    if len(text.strip()) > ANSWER_MAX_CHARS:
        raise InvalidRequest(t("student_stack_too_long", limit=ANSWER_MAX_CHARS))
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = common.load_attempt(conn, req, user)
        common.require_owner(is_owner)
        written = svc.for_ctx(req.ctx).written
        submit = svc.require(written.submit_answer, t("nc_written"))
        submit(
            conn, att.attempt_id, written.stack_rationale, {"body": text}, actor_id=user.user_id,
            request_id=request_id, expected_revision=revision, resolver=common.resolver(req),
        )
    return Response.redirect(_stack_url(att.attempt_id, stack, saved=True))
