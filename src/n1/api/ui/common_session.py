"""入口・ログイン・静的ファイル（L6）。初稿保存とデモのログイン・切り替えは L1 のハンドラーをそのまま呼ぶ。"""

from __future__ import annotations

import dataclasses

from n1.api import app as core_app
from n1.api import deps
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.web import views
from n1.web.strings import t

router = Router()

STATIC_FILES = {"app.css": "text/css; charset=utf-8", "tokens.css": "text/css; charset=utf-8"}


@router.get("/")
def root(req: Request) -> Response:
    return Response.redirect("/ui/")


def _static(name: str) -> Response:
    data = (views.STATIC / name).read_bytes()
    return Response(200, data, STATIC_FILES[name])


@router.get("/ui/static/app.css")
def static_css(req: Request) -> Response:
    return _static("app.css")


@router.get("/ui/static/tokens.css")
def static_tokens(req: Request) -> Response:
    return _static("tokens.css")


@router.get("/ui/login")
@common.page
def login_form(req: Request) -> Response:
    return common.html_response(t("home_login_title"), views.login_page())


@router.post("/ui/login")
@common.page
def login(req: Request) -> Response:
    role = common.one(common.read_form(req), "role")
    core = core_app.demo_login(dataclasses.replace(req, query={"role": [role]}, body=b""))
    return common.redirect_keep_cookies(core, "/ui/")


@router.post("/ui/switch")
@common.page
def switch(req: Request) -> Response:
    role = common.one(common.read_form(req), "role")
    core = core_app.demo_switch(dataclasses.replace(req, query={"role": [role]}, body=b""))
    return common.redirect_keep_cookies(core, "/ui/")


@router.post("/ui/logout")
@common.page
def logout(req: Request) -> Response:
    resp = Response.redirect("/ui/login")
    resp.headers.append(("Set-Cookie", f"{deps.COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"))
    return resp
