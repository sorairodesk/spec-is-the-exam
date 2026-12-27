"""Attempt の詳細（/ui/attempts/{id}）。部品の並べ方は _detail.py。"""

from __future__ import annotations

from n1.api.deps import open_db, require_user
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.api.ui import _detail as detail_tools

router = Router()


@router.get("/ui/attempts/{attempt_id}")
@common.page
def attempt_detail(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, is_prof = common.load_attempt(conn, req, user)
        return detail_tools.detail(req, conn, user, att, is_owner=is_owner, is_prof=is_prof)
