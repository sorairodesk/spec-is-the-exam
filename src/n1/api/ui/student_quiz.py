"""学生の画面：変異の問題（Quiz）への解答（L4）。正誤・点数は UI で判定しない（採点は L5）。"""

from __future__ import annotations

from typing import Any

from n1.api.deps import open_db, require_user
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.contracts import AttemptState, InvalidRequest, StateConflict
from n1.web import services as svc
from n1.web import views
from n1.web.format import state_label
from n1.web.strings import t

router = Router()


def answers_from_form(form: dict[str, list[str]], problems: list[Any]) -> list[dict]:
    """欄 p{slot}_q1・p{slot}_q2_{i}・p{slot}_q3・p{slot}_q4 を [{quiz_id, q1, q2, q3, q4}, ...]（slot 順）にする。

    L4 の submit_answers の本文 {"answers": [...]} の中身。値の正規化と検査は L4・L5 に任せ、
    ここでは形だけを作る（未入力は空文字のまま渡す）。
    """
    one = common.one
    answers = []
    for problem in problems:
        slot, quiz_id = svc.get(problem, "slot"), svc.get(problem, "quiz_id")
        if not quiz_id:
            raise StateConflict(t("msg_quiz_no_id"))
        items = svc.get(svc.get(svc.get(problem, "q2") or {}, "format") or {}, "items") or []
        q4 = one(form, f"p{slot}_q4")
        if len(q4) > views.MAX_REASON_CHARS:
            raise InvalidRequest(t("msg_q4_too_long", slot=slot, limit=views.MAX_REASON_CHARS))
        answers.append({
            "quiz_id": str(quiz_id),
            "q1": one(form, f"p{slot}_q1"),
            "q2": [one(form, f"p{slot}_q2_{i}").strip() for i in range(len(items))],
            "q3": one(form, f"p{slot}_q3"),
            "q4": q4,
        })
    return answers


@router.post("/ui/attempts/{attempt_id}/quiz")
@common.page
def submit_quiz(req: Request) -> Response:
    """2 問の答えを L4 に渡す。正誤・点数は UI で判定しない（採点は L5）。"""
    form = common.read_form(req)
    request_id, revision = common.mutation(form)
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = common.load_attempt(conn, req, user)
        common.require_owner(is_owner)
        if att.state != AttemptState.PREDICTING:
            raise StateConflict(t("msg_quiz_state", state=state_label(att.state.value)))
        quiz = svc.for_ctx(req.ctx).quiz
        student_quiz = svc.require(quiz.student_quiz, t("nc_quiz_show"))
        submit = svc.require(quiz.submit_answers, t("nc_quiz_submit"))
        body = {"answers": answers_from_form(form, list(student_quiz(conn, att.attempt_id) or []))}
        # L4 は (応答, 再送か) を返す。UI は状態を読み直して表示するので、戻り値は使わない
        submit(conn, att.attempt_id, body, actor_id=user.user_id, request_id=request_id, expected_revision=revision)
    return Response.redirect(f"/ui/attempts/{att.attempt_id}")
