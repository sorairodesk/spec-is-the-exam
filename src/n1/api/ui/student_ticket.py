"""学生の画面：変更票（M1 の転換判断）を書く（L4 の submit_ticket）。"""

from __future__ import annotations

from n1.api.deps import open_db, require_user
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.contracts import AttemptState, InvalidRequest, StateConflict
from n1.web import services as svc
from n1.web.pages import student_ticket as pages
from n1.web.strings import t

router = Router()

OPTION_COUNT = pages.OPTION_COUNT


def ticket_body(form: dict[str, list[str]]) -> dict:
    """画面の入力を L4 の本文にする。検証は L4（422）に任せる。ここでは形だけ作る。"""
    one = common.one
    rec = one(form, "recommendation").strip()
    if not rec:
        raise InvalidRequest(t("student_ticket_bad_choice"))
    try:
        recommendation = int(rec)
    except ValueError as exc:
        raise InvalidRequest(t("student_ticket_bad_choice")) from exc
    return {
        "variant": one(form, "variant").strip(),
        "invariant": one(form, "invariant").strip(),
        "affected": one(form, "affected").replace(",", " ").split(),
        "options": [{"title": one(form, f"option_title_{n}").strip(), "cost": one(form, f"option_cost_{n}").strip()}
                    for n in range(1, OPTION_COUNT + 1)],
        "recommendation": recommendation,
        "reason": one(form, "reason").strip(),
        "cost": one(form, "cost").strip(),
    }


@router.get("/ui/attempts/{attempt_id}/ticket")
@common.page
def ticket_view(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = common.load_attempt(conn, req, user)
        change = svc.for_ctx(req.ctx).change
        ticket = change.get_ticket(conn, att.attempt_id) if change.get_ticket is not None else None
        if ticket is None and att.state != AttemptState.REVISING:
            raise StateConflict(t("student_ticket_wrong_state"))
        body = pages.ticket_page(att, common.new_request_id(),
                                 connected=change.submit_ticket is not None and is_owner, ticket=ticket)
        return common.html_response(t("student_ticket_title"), body, user=user, stage=pages.TICKET_STAGE)


@router.post("/ui/attempts/{attempt_id}/ticket")
@common.page
def submit_ticket(req: Request) -> Response:
    form = common.read_form(req)
    request_id, revision = common.mutation(form)
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = common.load_attempt(conn, req, user)
        common.require_owner(is_owner)
        change = svc.for_ctx(req.ctx).change
        submit = svc.require(change.submit_ticket, t("student_ticket_not_connected"))
        submit(conn, att.attempt_id, user.user_id, ticket_body(form), request_id=request_id,
               expected_revision=revision)
    return Response.redirect(f"/ui/attempts/{att.attempt_id}/again")
