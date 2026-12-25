"""学生の画面：口頭試問の枠を選ぶ（7 Pick a time）と、当日の画面（8）。"""

from __future__ import annotations

from n1.api.deps import open_db, require_user
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.api.ui.booking_common import translated
from n1.booking import service as booking
from n1.contracts import InvalidRequest, StateConflict
from n1.web.pages import booking_student as pages
from n1.web.pages.common_stages import stage_open
from n1.web.format import state_label
from n1.web.strings import t

router = Router()


@router.get("/ui/attempts/{attempt_id}/booking")
@common.page
@translated
def pick(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = common.load_attempt(conn, req, user)
        common.require_owner(is_owner)
        if not stage_open(att.state.value, pages.PICK_STAGE):
            return common.html_response(t("booking_pick_title"), pages.not_yet_page(), user=user,
                                        stage=pages.PICK_STAGE)
        current = booking.current_reservation(conn, att.attempt_id)
        slots = booking.open_slots(conn, att.course_id)
        main = pages.pick_page(att.attempt_id, current, slots, finished=att.state.value == "FINAL")
    return common.html_response(t("booking_pick_title"), main, user=user, stage=pages.PICK_STAGE)


@router.post("/ui/attempts/{attempt_id}/booking")
@common.page
@translated
def reserve(req: Request) -> Response:
    form = common.read_form(req)
    slot_id = common.one(form, "slot_id").strip()
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = common.load_attempt(conn, req, user)
        common.require_owner(is_owner)
        if not stage_open(att.state.value, pages.PICK_STAGE):
            raise StateConflict(t("booking_state_conflict", state=state_label(att.state.value)))
        if not slot_id:
            raise InvalidRequest("slot")
        booking.reserve(conn, att.attempt_id, user.user_id, slot_id)
    return Response.redirect(f"/ui/attempts/{att.attempt_id}/booking")


@router.post("/ui/attempts/{attempt_id}/booking/cancel")
@common.page
@translated
def cancel(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = common.load_attempt(conn, req, user)
        common.require_owner(is_owner)
        booking.cancel(conn, att.attempt_id, user.user_id)
    return Response.redirect(f"/ui/attempts/{att.attempt_id}/booking")


@router.get("/ui/attempts/{attempt_id}/day")
@common.page
@translated
def day(req: Request) -> Response:
    """Zoom のリンクは、予約した学生本人にだけ出す（教授は Schedule で見る）。"""
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = common.load_attempt(conn, req, user)
        common.require_owner(is_owner)
        main = pages.day_page(att.attempt_id, booking.current_reservation(conn, att.attempt_id))
    return common.html_response(t("booking_day_title"), main, user=user, stage=pages.DAY_STAGE)
