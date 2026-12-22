"""教授の画面：変更カードの公開（L4）。クラス一律。"""

from __future__ import annotations

from n1.api.deps import open_db, require_user
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.contracts import Forbidden
from n1.core import attempts, canonical
from n1.web import services as svc
from n1.web.strings import t

router = Router()

RELEASE_OPERATION = "change.release"  # L4 の RELEASE_ACTION と同じ（冪等の記録の operation）


@router.post("/ui/exam_versions/{exam_version_id}/release")
@common.page
def release(req: Request) -> Response:
    """公開は HTTP の POST /exam_versions/{id}/change_release と同じ手順で L4 の release を呼ぶ。

    隠し欄の request_id が冪等の鍵、revision が If-Match（公開済みの件数 0/1）に当たる。
    同じフォームの再送は、件数を問わず元の公開を返す（再配布しない）。
    """
    with open_db(req) as conn:
        user = require_user(req, conn)
        ev_id = req.path_params["exam_version_id"]
        ev = conn.execute("SELECT course_id FROM exam_versions WHERE exam_version_id=?", (ev_id,)).fetchone()
        if ev is None or not attempts.is_course_professor(conn, ev["course_id"], user.user_id):
            raise Forbidden(t("msg_release_professor_only"))
        request_id, revision = common.mutation(common.read_form(req))
        do_release = svc.require(svc.for_ctx(req.ctx).change.release, t("nc_release"))
        body_sha = canonical.sha256({"exam_version_id": ev_id})
        scope = f"change_release:{ev_id}"
        replay = attempts.find_replay(conn, scope, request_id, body_sha, actor_id=user.user_id,
                                      operation=RELEASE_OPERATION)
        do_release(
            conn, ev_id, user.user_id,
            resolver=common.resolver(req),
            expected_release_count=None if replay is not None else revision,
            idempotency=None if replay is not None else (scope, request_id, body_sha),
        )
    return Response.redirect("/ui/")
