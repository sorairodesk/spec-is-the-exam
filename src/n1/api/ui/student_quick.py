"""学生の6画面目「Quick check」：変異クイズ（L4）を1画面1問で出し、最後の問題で2問まとめて L4 に渡す。

正誤・点数は UI で判定しない（変えたコードを実際に動かした結果で、L4・L5 が機械的に決める）。
"""

from __future__ import annotations

from n1.api.deps import open_db, require_user
from n1.web.render import Raw
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.api.ui._detail import quiz_answers
from n1.api.ui.student_quiz import answers_from_form
from n1.contracts import AttemptState, InvalidRequest, RevisionConflict, StateConflict
from n1.web import services as svc
from n1.web.components import not_connected
from n1.web.pages.student_quick import (
    QUICK_STAGE, carried_fields, quick_done, quick_not_ready, quick_step,
)
from n1.web.format import state_label
from n1.web.strings import t

router = Router()

_AFTER_QUIZ = (AttemptState.ORAL_PENDING,)


def _problems(conn, req: Request, attempt_id: str) -> list | None:
    """出題済みの問題（slot 順）。まだなら None（準備保留・出題前）。"""
    student_quiz = svc.require(svc.for_ctx(req.ctx).quiz.student_quiz, t("nc_quiz_show"))
    try:
        problems = list(student_quiz(conn, attempt_id) or [])
    except StateConflict:
        return None
    return problems or None


def _page(title: str, body, user, status: int = 200) -> Response:
    return common.html_response(title, Raw(str(body)), user=user, stage=QUICK_STAGE, status=status)


def _done_view(conn, req: Request, att):
    """提出済みの画面。出した答えが読めるときは、件数・提出の時刻・答えを添える。"""
    problems = _problems(conn, req, att.attempt_id) if svc.for_ctx(req.ctx).quiz.student_quiz is not None else None
    by_slot = {r["slot"]: r for r in quiz_answers(conn, att.attempt_id).values()}
    submitted = max((r["submitted_at_utc"] for r in by_slot.values()), default="")
    return quick_done(att.attempt_id, att.state.value, problems, by_slot, submitted)


@router.get("/ui/attempts/{attempt_id}/quick")
@common.page
def quick_view(req: Request) -> Response:
    title = t("student_quick_title")
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = common.load_attempt(conn, req, user)
        common.require_owner(is_owner)
        if att.state in _AFTER_QUIZ or att.state in (AttemptState.READY, AttemptState.FINAL):
            return _page(title, _done_view(conn, req, att), user)
        if att.state != AttemptState.PREDICTING:
            return _page(title, quick_not_ready(), user)
        if svc.for_ctx(req.ctx).quiz.student_quiz is None:
            return _page(title, not_connected(t("nc_quiz_show")), user)
        problems = _problems(conn, req, att.attempt_id)
        if not problems:
            return _page(title, quick_not_ready(), user)
        return _page(title, quick_step(att, problems, 0, common.new_request_id()), user)


@router.post("/ui/attempts/{attempt_id}/quick")
@common.page
def quick_post(req: Request) -> Response:
    """step=n の問題の答えを受け取る。最後でなければ次の問題を出し（前の答えは隠し欄で持ち回る）、最後なら L4 に出す。"""
    form = common.read_form(req)
    request_id, revision = common.mutation(form)
    try:
        step = int(common.one(form, "step", "1"))
    except ValueError as exc:
        raise InvalidRequest(t("student_quick_bad_step")) from exc
    title = t("student_quick_title")
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = common.load_attempt(conn, req, user)
        common.require_owner(is_owner)
        quiz = svc.for_ctx(req.ctx).quiz
        svc.require(quiz.student_quiz, t("nc_quiz_show"))
        submit = svc.require(quiz.submit_answers, t("nc_quiz_submit"))
        problems = _problems(conn, req, att.attempt_id)
        if not problems:
            if att.state != AttemptState.PREDICTING:
                raise StateConflict(t("msg_quiz_state", state=state_label(att.state.value)))
            return _page(title, quick_not_ready(), user, status=409)
        if not 1 <= step <= len(problems):
            raise InvalidRequest(t("student_quick_bad_step"))
        if step < len(problems):
            if att.state != AttemptState.PREDICTING:
                raise StateConflict(t("msg_quiz_state", state=state_label(att.state.value)))
            if revision != att.revision:
                raise RevisionConflict(t("student_quick_stale"))
            return _page(title, quick_step(att, problems, step, request_id, carried=carried_fields(form)), user)
        # 最後の問題：状態の確認より先に L4 の再送判定（同じ request_id・本文なら保存した応答）を通す
        submit(conn, att.attempt_id, {"answers": answers_from_form(form, problems)},
               actor_id=user.user_id, request_id=request_id, expected_revision=revision)
    return Response.redirect(f"/ui/attempts/{att.attempt_id}/quick")
