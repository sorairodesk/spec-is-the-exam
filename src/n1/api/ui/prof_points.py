"""GET/POST /ui/points/{exam_version_id}：7 項目の配点（L5 の points_view・save_points を呼ぶ）。"""

from __future__ import annotations

from n1.api.deps import open_db, require_user
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.api.ui import prof_data
from n1.contracts import Forbidden, InvalidRequest, N1Error
from n1.core import attempts
from n1.core.manifest import get_exam_version
from n1.web import services as svc
from n1.web.ja_en import error_text
from n1.web.pages.prof_points import points_form
from n1.web.pages.prof_roster import nav
from n1.web.strings import t

router = Router()


def _points(req):
    """L5 の points を差し込み口から引く（未接続なら 503）。"""
    slot = svc.for_ctx(req.ctx).points
    svc.require(slot.points_view, t("nc_points"))
    svc.require(slot.save_points, t("nc_points"))
    return slot


def _professor(conn, user, exam_version_id: str) -> None:
    ev = get_exam_version(conn, exam_version_id)
    if user.role == "student" or not attempts.is_course_professor(conn, ev.course_id, user.user_id):
        raise Forbidden(t("msg_professor_only"))


def _render(req, conn, user, exam_version_id: str, *, values=None, notice=None, status=200) -> Response:
    view = _points(req).points_view(conn, exam_version_id, common.resolver(req))
    label = prof_data.exam_labels(conn, [exam_version_id]).get(exam_version_id, {}).get("label")
    main = nav(back=True) + str(points_form(view, exam_version_id, values=values, exam_label=label))
    return common.html_response(t("prof_points_title"), main, user=user, notice=notice, status=status)


@router.get("/ui/points/{exam_version_id}")
@common.page
def show(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        exam_version_id = req.path_params["exam_version_id"]
        _professor(conn, user, exam_version_id)
        return _render(req, conn, user, exam_version_id)


@router.post("/ui/points/{exam_version_id}")
@common.page
def save(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        exam_version_id = req.path_params["exam_version_id"]
        _professor(conn, user, exam_version_id)
        form = common.read_form(req)
        view = _points(req).points_view(conn, exam_version_id, common.resolver(req))
        values = {item: common.one(form, item).strip() for item in view["items"]}
        try:
            try:
                body = {"points": {item: int(v) for item, v in values.items()}}
            except ValueError as exc:
                raise InvalidRequest(t("prof_points_sum_note")) from exc
            try:
                expected = int(common.one(form, "versions"))
            except ValueError as exc:
                raise InvalidRequest("versions") from exc
            _points(req).save_points(conn, exam_version_id, body, actor_id=user.user_id, expected_count=expected,
                                   resolver=common.resolver(req))
        except N1Error as exc:
            return _render(req, conn, user, exam_version_id, values=values,
                           notice=t("prof_points_error", message=error_text(exc.message)), status=exc.status)
    return Response.redirect(f"/ui/points/{exam_version_id}")
