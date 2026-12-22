"""教授の画面：口頭・Q4・教授の枠・READY・FINAL（L5）。値の判定は L5 に任せる。"""

from __future__ import annotations

from n1.api.deps import open_db, require_user
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.contracts import NotFound
from n1.web import services as svc
from n1.web import views
from n1.web.strings import t

router = Router()


@router.post("/ui/attempts/{attempt_id}/oral")
@common.page
def record_oral(req: Request) -> Response:
    one = common.one
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = common.professor_attempt(req, conn, user)
        form = common.read_form(req)
        request_id, revision = common.mutation(form)
        do_record = svc.require(svc.for_ctx(req.ctx).grading.record_oral, t("nc_record_oral"))
        question = one(form, "question_id")
        body = {
            "question_id": question,
            "clause_id": one(form, "clause_id"),
            "question_variant_id": one(form, "question_variant_id"),
            "target_spec_sha": one(form, "target_spec_sha"),
            "target_code_sha": one(form, "target_code_sha"),
            "target_student_test_sha": one(form, "target_student_test_sha"),
            "parts": {name: one(form, "part_" + name) for name, _ in views.ORAL_PARTS.get(question, ())},
            "memo": one(form, "memo"),
            "mode": one(form, "mode"),
        }
        do_record(conn, att.attempt_id, body, examiner_id=user.user_id, request_id=request_id,
                  expected_revision=revision, resolver=common.resolver(req))
    return Response.redirect(f"/ui/attempts/{att.attempt_id}")


@router.post("/ui/attempts/{attempt_id}/quizzes/{quiz_id}/q4")
@common.page
def record_q4(req: Request) -> Response:
    one = common.one
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = common.professor_attempt(req, conn, user)
        quiz_id = req.path_params["quiz_id"]
        owner = conn.execute("SELECT attempt_id FROM quizzes WHERE quiz_id=?", (quiz_id,)).fetchone()
        if owner is None or owner["attempt_id"] != att.attempt_id:
            raise NotFound(t("msg_quiz_not_of_attempt"))
        form = common.read_form(req)
        request_id, revision = common.mutation(form)
        services = svc.for_ctx(req.ctx)
        do_record = svc.require(services.grading.record_q4, t("nc_record_q4"))
        body = {"q4_a": one(form, "q4_a"), "q4_b": one(form, "q4_b")}
        if one(form, "answer_id"):
            body["answer_id"] = one(form, "answer_id")
        do_record(conn, quiz_id, body, scored_by=user.user_id, request_id=request_id,
                  expected_revision=revision, machine_scorer=common.machine_scorer(req, services))
    return Response.redirect(f"/ui/attempts/{att.attempt_id}")


@router.post("/ui/attempts/{attempt_id}/professor_inputs")
@common.page
def record_professor_inputs(req: Request) -> Response:
    one = common.one
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = common.professor_attempt(req, conn, user)
        form = common.read_form(req)
        request_id, revision = common.mutation(form)
        do_record = svc.require(svc.for_ctx(req.ctx).grading.record_professor_inputs, t("nc_prof_inputs"))
        body = {name: one(form, name) for name, _, _, _ in views.PROFESSOR_FIELDS if one(form, name)}
        do_record(conn, att.attempt_id, body, actor_id=user.user_id, request_id=request_id, expected_revision=revision)
    return Response.redirect(f"/ui/attempts/{att.attempt_id}")


def grading_transition(req: Request, name: str, what: str) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = common.professor_attempt(req, conn, user)
        request_id, revision = common.mutation(common.read_form(req))
        func = svc.require(getattr(svc.for_ctx(req.ctx).grading, name), what)
        func(conn, att.attempt_id, actor_id=user.user_id, request_id=request_id, expected_revision=revision,
             resolver=common.resolver(req), machine_inputs=common.machine_inputs(req))
    return Response.redirect(f"/ui/attempts/{att.attempt_id}")


@router.post("/ui/attempts/{attempt_id}/ready")
@common.page
def mark_ready(req: Request) -> Response:
    return grading_transition(req, "mark_ready", t("nc_ready"))


@router.post("/ui/attempts/{attempt_id}/finalize")
@common.page
def finalize(req: Request) -> Response:
    return grading_transition(req, "finalize", t("nc_finalize"))


@router.post("/ui/attempts/{attempt_id}/refresh_ready")
@common.page
def refresh_ready(req: Request) -> Response:
    """READY のまま成績を取り直す。READY でなければ L5 が 409 にする（revision は進まない）。"""
    return grading_transition(req, "refresh_ready_request", t("nc_refresh"))
