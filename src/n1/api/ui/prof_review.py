"""教授の 1 人分の画面（/ui/roster/{id}）と、その中の操作。状態の判定と点の計算は L5 に任せる。"""

from __future__ import annotations

from n1.api.deps import open_db, require_user
from n1.api.render import escape
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.api.ui import prof_data
from n1.contracts import InvalidRequest, N1Error
from n1.core.manifest import get_exam_version
from n1.web import services as svc
from n1.web.pages import prof_review as page
from n1.web.strings import t

router = Router()


def _back(att) -> Response:
    return Response.redirect(f"/ui/roster/{att.attempt_id}")


def _rubric(req: Request, conn, att):
    load = svc.require(svc.for_ctx(req.ctx).review.load_rubric, t("nc_review"))
    return load(get_exam_version(conn, att.exam_version_id).manifest, common.resolver(req))


@router.get("/ui/roster/{attempt_id}")
@common.page
def student(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = common.professor_attempt(req, conn, user)
        name = conn.execute("SELECT display_name FROM users WHERE user_id=?", (att.student_id,)).fetchone()
        title = (name["display_name"] if name else None) or att.student_id
        back = f'<p><a class="btn" href="/ui/roster">{t("prof_back")}</a></p>'
        head = f'<p class="hint">{t("prof_state")}: {att.state.value}</p>'
        if att.state not in common.GRADING_STATES:
            return common.html_response(title, back + head, user=user)
        grade = prof_data.student_grade(req, conn, att.attempt_id)
        rubric = grade["rubric"]
        if not rubric.has_items:
            return common.html_response(title, back + head + page.v1_body(grade, att), user=user)
        request_id = common.new_request_id()
        services = svc.for_ctx(req.ctx)
        review_view = svc.require(services.review.review_view, t("nc_review"))
        review = review_view(conn, att.attempt_id, resolver=common.resolver(req),
                             machine_inputs=common.machine_inputs(req))
        slide_levels = {}
        for field in prof_data.PRESENTATION:
            if rubric.sub(prof_data.PRESENTATION[field]) is not None:
                slide_levels[field] = {"current": prof_data.slide_current(
                    rubric, grade["factors"], field, review["presentation"].get(field))}
        main = [back, head, page.scores_block(grade), str(page.items_table(grade)),
                page.written_section(att, review, request_id),
                page.slides_section(att, review, request_id, slide_levels)]
        grading = services.grading
        if att.state in common.ORAL_STATES and grading.oral_card_view is not None:
            try:
                card_data = grading.oral_card_view(conn, att.attempt_id, common.resolver(req))
                main.append(page.oral_section(att, card_data, dict(rubric.oral_parts), request_id))
            except N1Error as exc:
                main.append(f'<p class="not-connected">{escape(exc.message)}</p>')
        main.append(page.action_section(att, review, request_id))
        main.append(f'<p><a class="btn" href="/ui/attempts/{att.attempt_id}">{t("prof_open_record")}</a></p>')
        return common.html_response(title, "".join(main), user=user)


@router.post("/ui/roster/{attempt_id}/decision/{item_id}")
@common.page
def decide(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = common.professor_attempt(req, conn, user)
        form = common.read_form(req)
        request_id, revision = common.mutation(form)
        choice = common.one(form, "choice")
        if choice not in prof_data.CHOICES:
            raise InvalidRequest(t("prof_bad_choice"))
        record = svc.require(svc.for_ctx(req.ctx).written.record_decision, t("nc_written"))
        record(conn, att.attempt_id, req.path_params["item_id"], {"choice": choice},
               actor_id=user.user_id, request_id=request_id, expected_revision=revision,
               resolver=common.resolver(req))
    return _back(att)


@router.post("/ui/roster/{attempt_id}/presentation")
@common.page
def presentation(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = common.professor_attempt(req, conn, user)
        form = common.read_form(req)
        request_id, revision = common.mutation(form)
        field = common.one(form, "field")
        if field not in prof_data.PRESENTATION:
            raise InvalidRequest(t("prof_bad_field"))
        level = prof_data.slide_level(_rubric(req, conn, att), field, common.one(form, "choice"))
        record = svc.require(svc.for_ctx(req.ctx).review.record_presentation, t("nc_review"))
        record(conn, att.attempt_id, {field: level}, actor_id=user.user_id,
               request_id=request_id, expected_revision=revision, resolver=common.resolver(req))
    return _back(att)


@router.post("/ui/roster/{attempt_id}/oral")
@common.page
def oral(req: Request) -> Response:
    one = common.one
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = common.professor_attempt(req, conn, user)
        form = common.read_form(req)
        request_id, revision = common.mutation(form)
        question = one(form, "question_id")
        names = _rubric(req, conn, att).oral_parts.get(question)
        if not names:
            raise InvalidRequest(t("prof_bad_field"))
        body = {
            "question_id": question,
            "clause_id": one(form, "clause_id"),
            "question_variant_id": one(form, "question_variant_id"),
            "target_spec_sha": one(form, "target_spec_sha"),
            "target_code_sha": one(form, "target_code_sha"),
            "target_student_test_sha": one(form, "target_student_test_sha"),
            "parts": {name: one(form, "part_" + name) for name in names},
            "memo": one(form, "memo"),
            "mode": one(form, "mode"),
        }
        do_record = svc.require(svc.for_ctx(req.ctx).grading.record_oral, t("nc_record_oral"))
        do_record(conn, att.attempt_id, body, examiner_id=user.user_id, request_id=request_id,
                  expected_revision=revision, resolver=common.resolver(req))
    return _back(att)


def _transition(req: Request, name: str, what: str) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = common.professor_attempt(req, conn, user)
        request_id, revision = common.mutation(common.read_form(req))
        func = svc.require(getattr(svc.for_ctx(req.ctx).grading, name), what)
        func(conn, att.attempt_id, actor_id=user.user_id, request_id=request_id, expected_revision=revision,
             resolver=common.resolver(req), machine_inputs=common.machine_inputs(req))
    return _back(att)


@router.post("/ui/roster/{attempt_id}/ready")
@common.page
def ready(req: Request) -> Response:
    return _transition(req, "mark_ready", t("nc_ready"))


@router.post("/ui/roster/{attempt_id}/finalize")
@common.page
def finalize(req: Request) -> Response:
    return _transition(req, "finalize", t("nc_finalize"))
