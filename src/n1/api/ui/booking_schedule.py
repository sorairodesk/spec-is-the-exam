"""教授の画面：Schedule（予約の一覧）と、枠の作成・Zoom リンクの更新・枠の削除。"""

from __future__ import annotations

from n1.api.deps import open_db, require_user
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.api.ui.booking_common import translated
from n1.booking import service as booking
from n1.contracts import Forbidden, InvalidRequest
from n1.web.pages import booking_schedule as pages
from n1.web.strings import t

router = Router()


def _professor(req: Request, conn):
    user = require_user(req, conn)
    if user.role != "professor":
        raise Forbidden("professor only")
    return user


def _int(form: dict[str, list[str]], name: str) -> int:
    try:
        return int(common.one(form, name).strip())
    except ValueError as exc:
        raise InvalidRequest("slot length") from exc


@router.get("/ui/schedule")
@common.page
@translated
def schedule(req: Request) -> Response:
    with open_db(req) as conn:
        user = _professor(req, conn)
        main = pages.schedule_page(booking.schedule_for_professor(conn, user.user_id),
                                   booking.professor_courses(conn, user.user_id))
    return common.html_response(t("booking_schedule_title"), main, user=user)


@router.post("/ui/schedule/slots")
@common.page
@translated
def create(req: Request) -> Response:
    form = common.read_form(req)
    course_id = common.one(form, "course_id").strip()
    with open_db(req) as conn:
        user = _professor(req, conn)
        if not course_id:
            raise InvalidRequest("course")
        booking.create_slots(
            conn, course_id, user.user_id,
            format=common.one(form, "format").strip(),
            range_start=booking.parse_jst_local(common.one(form, "range_start")),
            range_end=booking.parse_jst_local(common.one(form, "range_end")),
            slot_minutes=_int(form, "slot_minutes"), break_minutes=_int(form, "break_minutes"),
            zoom_url=common.one(form, "zoom_url"),
        )
    return Response.redirect("/ui/schedule")


@router.post("/ui/schedule/slots/{slot_id}/zoom")
@common.page
@translated
def set_zoom(req: Request) -> Response:
    form = common.read_form(req)
    with open_db(req) as conn:
        user = _professor(req, conn)
        booking.set_zoom_url(conn, req.path_params["slot_id"], user.user_id, common.one(form, "zoom_url"))
    return Response.redirect("/ui/schedule")


@router.post("/ui/schedule/slots/{slot_id}/delete")
@common.page
@translated
def delete(req: Request) -> Response:
    with open_db(req) as conn:
        user = _professor(req, conn)
        booking.delete_slot(conn, req.path_params["slot_id"], user.user_id)
    return Response.redirect("/ui/schedule")
