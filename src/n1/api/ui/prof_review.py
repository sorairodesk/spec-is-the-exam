"""教授の 1 人分の画面（/ui/roster/{id}）と、その中の操作。状態の判定と点の計算は L5 に任せる。"""

from __future__ import annotations

from n1.api.deps import open_db, require_user
from n1.web.render import escape
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.api.ui import prof_data
from n1.api.ui._detail import stored_rule_texts
from n1.api.ui import prof_readings as readings
from n1.contracts import AttemptState, InvalidRequest, N1Error, NotFound
from n1.core.manifest import get_exam_version
from n1.web import services as svc
from n1.web.pages import prof_m8 as m8_page
from n1.web.pages import prof_m9 as m9_page
from n1.web.pages import prof_review as page
from n1.web.ja_en import error_text
from n1.web.strings import t

router = Router()


def _back(att) -> Response:
    return Response.redirect(f"/ui/roster/{att.attempt_id}")


M9_STATES = (AttemptState.READY, AttemptState.FINAL)
M9_FINALIZABLE = ("flag", "sample_pool")


def _m9_section(conn, services, att, request_id: str) -> tuple[str, bool | None]:
    """この答案の M9 の区分とバッチ。旧画面（/ui/attempts/{id}）に行かなくても、ここでバッチを走らせられる。

    2 つ目の値は、この答案が M9 に分類済みか。読めなかったときは None（Finalize の判定をサーバーに任せる）。
    """
    grading = services.grading
    connected = grading.run_batch is not None and grading.batch_count is not None
    back = f"/ui/roster/{att.attempt_id}"
    count = grading.batch_count(conn, att.exam_version_id) if connected else 0
    form = m9_page.m9_batch_form(att.exam_version_id, request_id, count, m9_page.default_cutoff_jst(batch_count=count),
                                 connected=connected, back=back)
    if grading.classification is None or grading.list_batches is None:
        return page.m9_section(att, None, [], request_id, connected=False, batch_form=str(form)), None
    try:
        classification = grading.classification(conn, att.attempt_id)
    except N1Error as exc:
        return f'<p class="not-connected">{escape(error_text(exc.message))}</p>', None
    try:
        batches = grading.list_batches(conn, att.exam_version_id)
    except Exception:  # バッチ一覧が読めなくても、1 人分の画面全体は出す（M9 の区分とバッチを走らせる口は残す）
        batches = []
    html = page.m9_section(att, classification, batches, request_id, connected=True, batch_form=str(form))
    # 確定できるのは区分①②（flag・sample_pool）だけ。③（excluded）は分類済みと数えない（設計 §6.2）。
    return html, isinstance(classification, dict) and classification.get("category") in M9_FINALIZABLE


def _checked_code(req: Request, conn, att, review: dict) -> dict[str, dict[str, str]]:
    """確かめの結果が出ている項目の、根拠になったコード全体（読むだけ）。読めない項目は入れず、画面は引用だけを出す。"""
    read = svc.for_ctx(req.ctx).claims.read_code
    if read is None:
        return {}
    out = {}
    for item in review["items"]:
        check = item.get("claim_check")
        if isinstance(check, dict) and check.get("outcome") == "ok":
            try:
                files = read(conn, att.attempt_id, item["item_id"], req.ctx.evidence)
            except Exception:  # noqa: BLE001 - コードが読めなくても画面は出す
                files = None
            if isinstance(files, dict) and files:
                out[item["item_id"]] = files
    return out


def _v1_m8(req: Request, conn, att) -> dict | None:
    """v1 の試験にも M8 の欄を出す。L5 の review_view の m8 だけを使い、読めなければ None（まだない扱い）。"""
    review_view = svc.for_ctx(req.ctx).review.review_view
    if review_view is None:
        return None
    try:
        return review_view(conn, att.attempt_id, resolver=common.resolver(req),
                           machine_inputs=common.machine_inputs(req)).get("m8")
    except N1Error:
        return None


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
        head = page.top_row(att)
        if att.state not in common.GRADING_STATES:
            return common.html_response(title, head, user=user)
        readings.try_record_view(req, conn, att, user)
        grade = prof_data.student_grade(req, conn, att.attempt_id)
        rubric = grade["rubric"]
        if not rubric.has_items:
            m8 = m8_page.m8_section(_v1_m8(req, conn, att), prof_data.m8_evidence(conn, att.attempt_id))
            return common.html_response(title, head + page.v1_body(grade, att) + m8, user=user)
        request_id = common.new_request_id()
        services = svc.for_ctx(req.ctx)
        review_view = svc.require(services.review.review_view, t("nc_review"))
        review = review_view(conn, att.attempt_id, resolver=common.resolver(req),
                             machine_inputs=common.machine_inputs(req),
                             claim_check_mode=getattr(req.ctx.config, "claim_checks", "off"))
        slide_levels = {}
        for field in prof_data.PRESENTATION:
            if rubric.sub(prof_data.PRESENTATION[field]) is not None:
                slide_levels[field] = {"current": prof_data.slide_current(
                    rubric, grade["state"]["professor_inputs"], field)}
        grading = services.grading
        get_ticket = services.change.get_ticket
        ticket = get_ticket(conn, att.attempt_id) if get_ticket is not None else None
        m9_classified = None
        m9_html = ""
        if att.state in M9_STATES:
            m9_html, m9_classified = _m9_section(conn, services, att, request_id)
        oral_html = None
        oral_shown = False
        if att.state in common.ORAL_STATES and grading.oral_card_view is not None:
            try:
                card_data = grading.oral_card_view(conn, att.attempt_id, common.resolver(req))
                oral_html = page.oral_section(att, card_data, dict(rubric.oral_parts), request_id)
                oral_shown = True
            except N1Error as exc:
                oral_html = f'<p class="not-connected">{escape(error_text(exc.message))}</p>'
        main = [head, page.summary_card(att, grade, review, request_id, m9_classified, oral_shown=oral_shown),
                page.written_section(att, review, request_id, _checked_code(req, conn, att, review)),
                page.slides_section(att, review, request_id, slide_levels),
                page.inputs_section(att, prof_data.input_fields(rubric, grade["state"]["professor_inputs"]), request_id,
                                    ticket, stored_rule_texts(req, conn, att.attempt_id)),
                page.quick_check_section(att, prof_data.quick_check_rows(conn, att.attempt_id, grade["state"]["quiz"]),
                                         prof_data.Q4_OPTIONS, request_id)]
        if oral_html is not None:
            main.append(oral_html)
        # 補助の記録は、判定のじゃまにならないよう下に畳む
        more = [page.items_table_section(grade), m8_page.m8_section(review.get("m8"), prof_data.m8_evidence(conn, att.attempt_id)),
                m9_html, readings.section_for(req, conn, att, user, grade["state"], request_id)]
        main.append(page.more_details("".join(str(x) for x in more)))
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
        body = {"choice": choice}
        if common.one(form, "claim_check_sha256"):  # 教授が見ていた AI の確かめ。値があるときだけ渡す
            body["claim_check_sha256"] = common.one(form, "claim_check_sha256")
        record(conn, att.attempt_id, req.path_params["item_id"], body,
               actor_id=user.user_id, request_id=request_id, expected_revision=revision,
               resolver=common.resolver(req))
    return _back(att)


@router.post("/ui/roster/{attempt_id}/claim-check/{item_id}")
@common.page
def claim_check(req: Request) -> Response:
    """保存済みの結果を引く（replay）。AI は呼ばない。点・判定には影響しない。"""
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = common.professor_attempt(req, conn, user)
        form = common.read_form(req)
        request_id, revision = common.mutation(form)
        run = svc.require(svc.for_ctx(req.ctx).claims.run_check, t("nc_claims"))
        config = req.ctx.config
        run(conn, att.attempt_id, req.path_params["item_id"], {}, actor_id=user.user_id, request_id=request_id,
            expected_revision=revision, store=req.ctx.evidence, checker=getattr(config, "claim_checker", None),
            mode=getattr(config, "claim_checks", "off"), resolver=common.resolver(req))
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


@router.post("/ui/roster/{attempt_id}/inputs")
@common.page
def inputs(req: Request) -> Response:
    """Spec revision・Turn decision などの教授の枠。選べる枠は rubric が決め、段階の確かめは L5 に任せる。"""
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = common.professor_attempt(req, conn, user)
        form = common.read_form(req)
        request_id, revision = common.mutation(form)
        fields = {f["key"] for f in prof_data.input_fields(_rubric(req, conn, att), {})}
        body = {key: common.one(form, key) for key in fields if common.one(form, key)}
        if not body:
            raise InvalidRequest(t("prof_input_none_chosen"))
        record = svc.require(svc.for_ctx(req.ctx).grading.record_professor_inputs, t("nc_prof_inputs"))
        record(conn, att.attempt_id, body, actor_id=user.user_id, request_id=request_id, expected_revision=revision)
    return _back(att)


@router.post("/ui/roster/{attempt_id}/quizzes/{quiz_id}/q4")
@common.page
def quick_check_q4(req: Request) -> Response:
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
        record = svc.require(services.grading.record_q4, t("nc_record_q4"))
        body = {"q4_a": common.one(form, "q4_a"), "q4_b": common.one(form, "q4_b")}
        if common.one(form, "answer_id"):
            body["answer_id"] = common.one(form, "answer_id")
        record(conn, quiz_id, body, scored_by=user.user_id, request_id=request_id, expected_revision=revision,
               machine_scorer=common.machine_scorer(req, services))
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
