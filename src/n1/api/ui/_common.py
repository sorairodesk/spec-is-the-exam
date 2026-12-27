"""画面のルーターの共通の道具（L6）。名前が _ で始まるモジュールは、ルーターとして登録しない。

各画面のファイル（api/ui/<画面>.py）は、ここから道具を取り、自分のルートを `router` に足す。
状態を変える操作は L1・L3・L4・L5 の処理を呼ぶだけにし、状態機械・冪等・版の検査・採点を UI で作り直さない。
"""

from __future__ import annotations

import json
import secrets
from contextvars import ContextVar
from functools import wraps
from typing import Any, Callable
from urllib.parse import parse_qs

from n1.api import deps
from n1.web.render import Raw
from n1.api.router import Request, Response
from n1.contracts import Attempt, AttemptState, Forbidden, InvalidRequest, N1Error, StateConflict
from n1.core import attempts
from n1.web import views
from n1.web.format import STATE_ORDER
from n1.web.ja_en import error_text
from n1.web.pages import common_stages
from n1.web.strings import t

GENERATION_STATES = (AttemptState.AUTHORING, AttemptState.REVISING)  # 設計 §3.2・M2
GATE_PHASE = {AttemptState.AUTHORING: "P1", AttemptState.REVISING: "P2"}
CHANGE_VISIBLE_STATES = tuple(AttemptState(s) for s in STATE_ORDER[STATE_ORDER.index("CHANGE_OPEN"):])
QUIZ_VISIBLE_STATES = tuple(AttemptState(s) for s in STATE_ORDER[STATE_ORDER.index("PREDICTING"):])
GRADING_STATES = tuple(AttemptState(s) for s in STATE_ORDER[STATE_ORDER.index("FROZEN"):])
ORAL_STATES = tuple(AttemptState(s) for s in STATE_ORDER[STATE_ORDER.index("ORAL_PENDING"):])
P2_INPUT_STATES = tuple(AttemptState(s) for s in STATE_ORDER[STATE_ORDER.index("REVISING"):])
MAX_FORM_FIELDS = 400


_CURRENT_REQUEST: ContextVar[Request | None] = ContextVar("n1_ui_request", default=None)


def page(handler: Callable[[Request], Response]) -> Callable[[Request], Response]:
    """N1Error を HTML のエラー画面にする（JSON の API とは別の入口）。

    処理の間だけ、いまの Request を覚える（段階の線のリンクが、URL の attempt_id を知るため）。
    """

    @wraps(handler)
    def wrapped(req: Request) -> Response:
        token = _CURRENT_REQUEST.set(req)
        try:
            return handler(req)
        except N1Error as exc:
            title = views.error_title(exc.status)
            body = views.layout(title, views.error_body(exc.status, exc.code, error_text(exc.message)))
            return Response.html(body, exc.status)
        finally:
            _CURRENT_REQUEST.reset(token)

    return wrapped


def stage_links(user: Any) -> dict[int, str] | None:
    """学生本人の画面だけ、開ける段階の {番号: URL} を返す。ほかは None（線はリンクにしない）。

    開ける段階は Attempt の状態で決まる（判定は common_stages）。短い別の接続で読むだけで、書き込まない。
    """
    req = _CURRENT_REQUEST.get()
    attempt_id = req.path_params.get("attempt_id") if req is not None else None
    if not attempt_id or user is None:
        return None
    with deps.open_db(req) as conn:
        row = conn.execute("SELECT state, student_id FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
    if row is None or row["student_id"] != user.user_id:
        return None
    return common_stages.stage_links(attempt_id, row["state"])


def login_view(req: Request) -> Raw:
    """ログイン画面。Google とデモは、それぞれ有効なときだけボタンを出す。"""
    return views.login_page(req.ctx.google is not None, req.ctx.demo is not None)


def can_switch_role(user: Any) -> bool:
    """ロール切り替えを出してよいか。デモが有効で、利用者がデモ用のアカウントのときだけ（app.py の切り替えと同じ条件）。"""
    req = _CURRENT_REQUEST.get()
    if req is None or user is None or req.ctx.demo is None:
        return False
    with deps.open_db(req) as conn:
        row = conn.execute("SELECT auth_kind FROM users WHERE user_id=?", (user.user_id,)).fetchone()
    return row is not None and row["auth_kind"] == "demo"


def html_response(title: str, main: Any, *, user: Any = None, notice: str | None = None, status: int = 200,
                  stage: int | None = None) -> Response:
    links = stage_links(user)
    req = _CURRENT_REQUEST.get()
    return Response.html(
        views.layout(title, Raw(str(main)), user=user, notice=notice, stage=stage, stage_links=links,
                     can_switch=can_switch_role(user), path=req.path if req is not None else "",
                     nav_counts=_professor_nav_counts(req, user),
                     done=_own_done_stages(req, user, links)), status)


def _own_done_stages(req: Request | None, user: Any, links: Any) -> frozenset[int] | None:
    """学生本人の Attempt の画面だけ、本当に終わった段階を返す（左の欄と上の線の完了印用）。ほかは None。"""
    attempt_id = req.path_params.get("attempt_id") if req is not None else None
    if links is None or not attempt_id or user is None:
        return None
    from n1.api.ui.student_progress import done_stages  # student_progress は _common を使う部品から import するため、ここで読む
    with deps.open_db(req) as conn:
        att = attempts.get_attempt(conn, attempt_id)
        return done_stages(req, conn, att)


def _professor_nav_counts(req: Request | None, user: Any) -> dict[str, int] | None:
    """教授の左の欄に添える件数（試験の数、担当の学生の数）。数えられなければ出さない。"""
    if req is None or user is None or getattr(user, "role", "") != "professor":
        return None
    try:
        with deps.open_db(req) as conn:
            exams = conn.execute(
                "SELECT COUNT(*) FROM exam_versions v JOIN enrollments e ON e.course_id=v.course_id"
                " AND e.user_id=? AND e.role='professor'", (user.user_id,)).fetchone()[0]
            students = conn.execute(
                "SELECT COUNT(*) FROM attempts a JOIN enrollments e ON e.course_id=a.course_id"
                " AND e.user_id=? AND e.role='professor'", (user.user_id,)).fetchone()[0]
    except Exception:  # 件数は飾り。数えられなくても画面は出す
        return None
    return {"exams": exams, "students": students}


def read_form(req: Request) -> dict[str, list[str]]:
    try:
        text = req.body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InvalidRequest(t("msg_form_not_utf8")) from exc
    try:
        return parse_qs(text, keep_blank_values=True, max_num_fields=MAX_FORM_FIELDS)
    except ValueError as exc:
        raise InvalidRequest(t("msg_form_too_many")) from exc


def one(form: dict[str, list[str]], name: str, default: str = "") -> str:
    values = form.get(name)
    if not values:
        return default
    return values[0].replace("\r\n", "\n").replace("\r", "\n")


def new_request_id() -> str:
    return "ui-" + secrets.token_hex(16)


def mutation(form: dict[str, list[str]]) -> tuple[str, int]:
    """隠し欄の request_id と revision を、L1 と同じ規則（deps.mutation_headers）で検める。"""
    probe = Request("POST", "/", {}, {"x-request-id": one(form, "request_id"), "if-match": one(form, "revision")}, {}, b"")
    return deps.mutation_headers(probe)


def redirect_keep_cookies(core_response: Response, location: str) -> Response:
    resp = Response.redirect(location)
    resp.headers.extend((k, v) for k, v in core_response.headers if k.lower() == "set-cookie")
    return resp


def load_attempt(conn, req: Request, user) -> tuple[Attempt, bool, bool]:
    att = attempts.get_attempt(conn, req.path_params["attempt_id"])
    is_owner = att.student_id == user.user_id
    is_prof = attempts.is_course_professor(conn, att.course_id, user.user_id)
    if not (is_owner or is_prof):
        raise Forbidden(t("msg_no_view_permission"))
    return att, is_owner, is_prof


def require_owner(is_owner: bool) -> None:
    if not is_owner:
        raise Forbidden(t("msg_owner_only"))


def professor_attempt(req: Request, conn, user) -> Attempt:
    att, is_owner, is_prof = load_attempt(conn, req, user)
    if not is_prof or is_owner:
        raise Forbidden(t("msg_professor_only"))
    return att


def rules_versions(conn, exam_version_id: str) -> tuple[str, str]:
    row = conn.execute("SELECT manifest_json FROM exam_versions WHERE exam_version_id=?", (exam_version_id,)).fetchone()
    rules = (json.loads(row["manifest_json"]) if row else {}).get("rules") or {}
    ruleset, dictionary = rules.get("ruleset_version"), rules.get("dictionary_version")
    if not ruleset or not dictionary:
        raise StateConflict(t("msg_no_rules_version"))
    return ruleset, dictionary


def resolver(req: Request):
    return getattr(req.ctx.config, "materials_resolver", None)


def machine_scorer(req: Request, services):
    scorer = getattr(req.ctx.config, "quiz_machine_scorer", None)
    if scorer is None and services.grading.default_machine_scorer is not None:
        scorer = services.grading.default_machine_scorer()
    return scorer


def machine_inputs(req: Request):
    return getattr(req.ctx.config, "grading_machine_inputs", None)
