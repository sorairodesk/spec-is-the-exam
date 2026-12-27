"""教授の画面：M9（精読の抜き取り）のバッチ実行（L5、教授だけ）。"""

from __future__ import annotations

from n1.api.deps import open_db, require_user
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.contracts import Forbidden, InvalidRequest
from n1.core import attempts
from n1.web import services as svc
from n1.web.strings import t

router = Router()


@router.post("/ui/exam_versions/{exam_version_id}/m9/batches")
@common.page
def run_m9_batch(req: Request) -> Response:
    """HTTP の POST /exam_versions/{id}/m9/batches と同じく L5 の run_batch を呼ぶ。

    隠し欄の request_id が冪等の鍵、revision がバッチの数（If-Match）に当たる。締切の検めは L5 に任せる。
    """
    with open_db(req) as conn:
        user = require_user(req, conn)
        ev_id = req.path_params["exam_version_id"]
        ev = conn.execute("SELECT course_id FROM exam_versions WHERE exam_version_id=?", (ev_id,)).fetchone()
        if ev is None or not attempts.is_course_professor(conn, ev["course_id"], user.user_id):
            raise Forbidden(t("msg_m9_professor_only"))
        form = common.read_form(req)
        request_id, revision = common.mutation(form)
        do_batch = svc.require(svc.for_ctx(req.ctx).grading.run_batch, t("nc_m9_batch"))
        cutoff = common.one(form, "cutoff_jst").strip()
        if not cutoff:
            raise InvalidRequest(t("msg_cutoff_required"))
        do_batch(conn, ev_id, cutoff, actor_id=user.user_id, request_id=request_id, expected_count=revision)
    back = common.one(form, "back")
    return Response.redirect(back if back.startswith(("/ui/attempts/", "/ui/roster/")) else "/ui/")
