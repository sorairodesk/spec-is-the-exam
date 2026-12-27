"""L5 の HTTP：口頭・Q4・教授の枠・成績・READY・FINAL。

| メソッド・パス | 誰が | 内容 |
|---|---|---|
| GET  /attempts/{attempt_id}/orals | 教授 | 口頭カード（対象 SHA・条項・質問版・今の記録と照合の結果） |
| POST /attempts/{attempt_id}/orals | 教授 | 口頭1問の記録（三点照合） |
| GET  /attempts/{attempt_id}/quiz_scores | 教授 | Quiz 2問の採点の状態 |
| POST /quizzes/{quiz_id}/q4 | 教授 | Q4 の人手点（q4_a・q4_b ∈ 0, 1/2, 1） |
| POST /attempts/{attempt_id}/grade/professor_inputs | 教授 | 教授の枠（P1 判断・仕様の改訂・転換判断） |
| GET  /attempts/{attempt_id}/grade | 教授・本人 | 教授は今の成績の全体、本人は FINAL の後の確定点だけ |
| GET・PUT /exam-versions/{id}/points（`/exam_versions/` も同じ） | 教授 | v2 の配点。PUT は {points:{項目:点}}、合計 100・公開前だけ。If-Match は保存の数 |
| POST /attempts/{attempt_id}/written/{item_id} | 学生 | 記述（stack_rationale）の答え {body}。凍結前だけ |
| POST /attempts/{attempt_id}/written/{item_id}/decision | 教授 | {choice: right・partly・wrong, claim_check_sha256（任意）}。点になるのはこの判定だけ（提案は参考） |
| POST /attempts/{attempt_id}/presentation | 教授 | スライドの {craft, delivery} |
| POST /attempts/{attempt_id}/written/{item_id}/claim-check | 教授 | 本文 {}。保存済みの AI の判定を再生する（点にならない）。失敗は outcome=unavailable で 201 |
| GET  /attempts/{attempt_id}/review | 教授 | 記述ごとの答え・提案・判定・点、足りないもの、Finalize を押せるか |
| GET  /exam-versions/{id}/m8-summary（`/exam_versions/` も同じ） | 教授 | M8 の source 別の参考集計（n と中央値。点・順位には使わない） |
| POST /attempts/{attempt_id}/ready | 教授 | ORAL_PENDING → READY |
| POST /attempts/{attempt_id}/finalize | 教授 | READY → FINAL |
| POST /attempts/{attempt_id}/grade/refresh_ready | 教授 | READY のまま成績と M8 を取り直す（revision は進まない） |
| GET  /attempts/{attempt_id}/m9 | 教授 | M9 の区分（①flag・②sample_pool・③excluded） |
| POST /exam_versions/{exam_version_id}/m9/batches | 教授 | 本文 {cutoff_jst}。分類と抽選を固定。If-Match はバッチの数 |
| GET  /exam_versions/{exam_version_id}/m9/batches | 教授 | バッチの一覧（締切順）。ETag はバッチの数 |
| GET  /m9/batches/{batch_id} | 教授 | バッチの内容と、抽選を再生して保存結果と一致するか（reproduced） |
| POST /exam_versions/{exam_version_id}/amendments/plan | 教授 | 本文 {item_id, new_acceptance, reason}。影響対象と M5 の新旧、plan_sha（書かない）。ETag は追記の数 |
| POST /exam_versions/{exam_version_id}/amendments | 教授 | 本文に plan_sha を足して承認。RubricAmendment を追記。If-Match は追記の数 |
| GET  /exam_versions/{exam_version_id}/amendments | 教授 | 追記の一覧（承認順）。ETag は追記の数 |
| GET  /amendments/{amendment_id} | 教授 | 追記の内容・sha256 の照合・再計算の進み具合。本文の recalc_requests と ETag が再計算の要求の数（recalc の If-Match に使う） |
| POST /amendments/{amendment_id}/recalc | 教授 | 影響対象の再計算（承認時に固定した対象。答案ごとに冪等、失敗は未完に残して再試行）。先の改訂の再計算が終わるまで 409。If-Match は再計算の要求の数 |
| GET  /attempts/{attempt_id}/amendments | 教授・本人 | 改訂の通知。本人は FINAL の前は理由と異議の窓口だけ |

状態を変える要求は X-Request-Id と If-Match（Attempt の revision。M9 のバッチはバッチの数、鍵の追記は追記の数、配点は保存の数、再計算は再計算の要求の数）が必須。学生への応答に鍵・YES/NO・口頭バンク・
他人の成績を入れない。テストでは Config に `materials_resolver`・`grading_machine_inputs`・`quiz_machine_scorer`
を属性として足して差し替える。
"""

from __future__ import annotations

from n1.api.deps import mutation_headers, open_db, require_user
from n1.api.router import Request, Response, Router
from n1.contracts import AttemptState, Forbidden, InvalidRequest
from n1.core import attempts
from n1.core.manifest import get_exam_version
from n1.grading import amend as amend_mod
from n1.grading import claims as claims_mod
from n1.grading import grade as grade_mod
from n1.grading import m8 as m8_mod
from n1.grading import m9 as m9_mod
from n1.grading import oral as oral_mod
from n1.grading import points as points_mod
from n1.grading import quiz as quiz_mod
from n1.grading import review as review_mod
from n1.grading import written as written_mod

router = Router()


def _resolver(req: Request):
    return getattr(req.ctx.config, "materials_resolver", None)


def _machine_inputs(req: Request):
    return getattr(req.ctx.config, "grading_machine_inputs", None)


def _machine_scorer(req: Request):
    scorer = getattr(req.ctx.config, "quiz_machine_scorer", None)
    return scorer if scorer is not None else quiz_mod.default_machine_scorer()


def _headers(replayed: bool, etag: int | None = None) -> list[tuple[str, str]]:
    headers = []
    if etag is not None:
        headers.append(("ETag", f'"{etag}"'))
    if replayed:
        headers.append(("Idempotent-Replay", "true"))
    return headers


def _professor_attempt(conn, req: Request, user_id: str):
    att = attempts.get_attempt(conn, req.path_params["attempt_id"])
    if not attempts.is_course_professor(conn, att.course_id, user_id):
        raise Forbidden("このコースの教授だけが操作できる")
    return att


# ---------------------------------------------------------------- 口頭

@router.get("/attempts/{attempt_id}/orals")
def get_orals(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = _professor_attempt(conn, req, user.user_id)
        return Response.json(oral_mod.oral_card_view(conn, att.attempt_id, _resolver(req)), headers=_headers(False, att.revision))


@router.post("/attempts/{attempt_id}/orals")
def post_oral(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = _professor_attempt(conn, req, user.user_id)
        request_id, revision = mutation_headers(req)
        result, replayed = oral_mod.record_oral(
            conn, att.attempt_id, req.json(), examiner_id=user.user_id, request_id=request_id,
            expected_revision=revision, resolver=_resolver(req),
        )
        return Response.json(result, status=200 if replayed else 201, headers=_headers(replayed, revision))


# ---------------------------------------------------------------- Quiz

@router.get("/attempts/{attempt_id}/quiz_scores")
def get_quiz_scores(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = _professor_attempt(conn, req, user.user_id)
        status = quiz_mod.quiz_status(conn, att.attempt_id)
        return Response.json({"attempt_id": att.attempt_id, "quizzes": quiz_mod.quiz_status_json(status)},
                             headers=_headers(False, att.revision))


@router.post("/quizzes/{quiz_id}/q4")
def post_q4(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        request_id, revision = mutation_headers(req)
        result, replayed = quiz_mod.record_q4(
            conn, req.path_params["quiz_id"], req.json(), scored_by=user.user_id, request_id=request_id,
            expected_revision=revision, machine_scorer=_machine_scorer(req),
        )
        return Response.json(result, status=200 if replayed else 201, headers=_headers(replayed, revision))


# ---------------------------------------------------------------- 成績

@router.post("/attempts/{attempt_id}/grade/professor_inputs")
def post_professor_inputs(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = _professor_attempt(conn, req, user.user_id)
        request_id, revision = mutation_headers(req)
        result, replayed = grade_mod.record_professor_inputs(
            conn, att.attempt_id, req.json(), actor_id=user.user_id, request_id=request_id, expected_revision=revision,
            resolver=_resolver(req),
        )
        return Response.json(result, status=200 if replayed else 201, headers=_headers(replayed, revision))


@router.get("/attempts/{attempt_id}/grade")
def get_grade(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = attempts.get_attempt(conn, req.path_params["attempt_id"])
        if att.student_id == user.user_id:
            # 本人：確定後の点だけ。内訳の鍵・Quiz の YES/NO・口頭の記録は返さない。
            final = grade_mod.final_grade(conn, att.attempt_id) if att.state == AttemptState.FINAL else None
            body = {"attempt_id": att.attempt_id, "state": att.state.value, "final": None}
            if final is not None:
                comp = final["components"]
                body["final"] = {
                    "slots": [{k: s[k] for k in ("slot_id", "part", "points", "value")} for s in comp["slots"]],
                    "p1": comp["p1"], "p2": comp["p2"], "total": comp["total"],
                    "finalized_at_utc": final["finalized_at_utc"],
                }
            return Response.json(body, headers=_headers(False, att.revision))
        if not attempts.is_course_professor(conn, att.course_id, user.user_id):
            raise Forbidden("この Attempt を読む権限がない")
        state = grade_mod.current_grade(conn, att.attempt_id, resolver=_resolver(req), machine_inputs=_machine_inputs(req))
        body = {
            "attempt_id": att.attempt_id,
            "state": att.state.value,
            "revision": att.revision,
            "current": grade_mod.grade_view(state),
            "final": grade_mod.final_grade(conn, att.attempt_id),
        }
        return Response.json(body, headers=_headers(False, att.revision))


@router.post("/attempts/{attempt_id}/ready")
def post_ready(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        request_id, revision = mutation_headers(req)
        result, replayed = grade_mod.mark_ready(
            conn, req.path_params["attempt_id"], actor_id=user.user_id, request_id=request_id,
            expected_revision=revision, resolver=_resolver(req), machine_inputs=_machine_inputs(req),
        )
        return Response.json(result, headers=_headers(replayed, result["attempt"]["revision"]))


@router.post("/attempts/{attempt_id}/finalize")
def post_finalize(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        request_id, revision = mutation_headers(req)
        result, replayed = grade_mod.finalize(
            conn, req.path_params["attempt_id"], actor_id=user.user_id, request_id=request_id,
            expected_revision=revision, resolver=_resolver(req), machine_inputs=_machine_inputs(req),
        )
        return Response.json(result, headers=_headers(replayed, result["attempt"]["revision"]))


@router.post("/attempts/{attempt_id}/grade/refresh_ready")
def post_refresh_ready(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = _professor_attempt(conn, req, user.user_id)
        request_id, revision = mutation_headers(req)
        result, replayed = grade_mod.refresh_ready_request(
            conn, att.attempt_id, actor_id=user.user_id, request_id=request_id, expected_revision=revision,
            resolver=_resolver(req), machine_inputs=_machine_inputs(req),
        )
        # 取り直しは Attempt の revision を進めない
        return Response.json(result, headers=_headers(replayed, revision))


# ---------------------------------------------------------------- M9

def _professor_exam_version(conn, req: Request, user_id: str):
    ev = get_exam_version(conn, req.path_params["exam_version_id"])
    if not attempts.is_course_professor(conn, ev.course_id, user_id):
        raise Forbidden("このコースの教授だけが操作できる")
    return ev


@router.post("/exam_versions/{exam_version_id}/m9/batches")
def post_m9_batch(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        ev = _professor_exam_version(conn, req, user.user_id)
        request_id, count = mutation_headers(req)
        body = req.json()
        if not isinstance(body, dict) or set(body) != {"cutoff_jst"}:
            raise InvalidRequest("本文は {cutoff_jst}（+09:00 の時刻）")
        view, existed = m9_mod.run_batch(
            conn, ev.exam_version_id, body["cutoff_jst"], actor_id=user.user_id,
            request_id=request_id, expected_count=count,
        )
        return Response.json(view, status=200 if existed else 201,
                             headers=_headers(existed, m9_mod.batch_count(conn, ev.exam_version_id)))


@router.get("/exam_versions/{exam_version_id}/m9/batches")
def get_m9_batches(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        ev = _professor_exam_version(conn, req, user.user_id)
        batches = m9_mod.list_batches(conn, ev.exam_version_id)
        return Response.json({"exam_version_id": ev.exam_version_id, "batches": batches},
                             headers=_headers(False, len(batches)))


@router.get("/m9/batches/{batch_id}")
def get_m9_batch(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        view = m9_mod.batch_view(conn, req.path_params["batch_id"])
        ev = get_exam_version(conn, view["exam_version_id"])
        if not attempts.is_course_professor(conn, ev.course_id, user.user_id):
            raise Forbidden("このコースの教授だけが読める")
        # 保存した母集団・seed から抽選を再生し、保存結果と一致するか（P3-7）。一致しなければ 409
        view["reproduced"] = m9_mod.m9_draw(conn, view["batch_id"])["reproduced"]
        return Response.json(view)


@router.get("/attempts/{attempt_id}/m9")
def get_m9_classification(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = _professor_attempt(conn, req, user.user_id)
        return Response.json({"attempt_id": att.attempt_id, "classification": m9_mod.classification(conn, att.attempt_id)},
                             headers=_headers(False, att.revision))


# ---------------------------------------------------------------- 配点（v2）・記述・スライド

def _points_get(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        ev = _professor_exam_version(conn, req, user.user_id)
        view = points_mod.points_view(conn, ev.exam_version_id, _resolver(req))
        return Response.json(view, headers=_headers(False, view["versions"]))


def _points_put(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        ev = _professor_exam_version(conn, req, user.user_id)
        request_id, count = mutation_headers(req)
        view, replayed = points_mod.save_points_replayed(
            conn, ev.exam_version_id, req.json(), actor_id=user.user_id,
            expected_count=count, resolver=_resolver(req), request_id=request_id)
        return Response.json(view, headers=_headers(replayed, view["versions"]))


# 仕様書は /exam-versions/、既存の M9・amendments は /exam_versions/。両方で受ける
for _prefix in ("/exam-versions", "/exam_versions"):
    router.get(_prefix + "/{exam_version_id}/points")(_points_get)
    router.put(_prefix + "/{exam_version_id}/points")(_points_put)


def _m8_summary_get(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        ev = _professor_exam_version(conn, req, user.user_id)
        return Response.json(m8_mod.cohort_summary(conn, ev.exam_version_id))


for _prefix in ("/exam-versions", "/exam_versions"):
    router.get(_prefix + "/{exam_version_id}/m8-summary")(_m8_summary_get)


@router.post("/attempts/{attempt_id}/written/{item_id}")
def post_written_answer(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        request_id, revision = mutation_headers(req)
        result, replayed = written_mod.submit_answer(
            conn, req.path_params["attempt_id"], req.path_params["item_id"], req.json(), actor_id=user.user_id,
            request_id=request_id, expected_revision=revision, resolver=_resolver(req),
        )
        return Response.json(result, status=200 if replayed else 201, headers=_headers(replayed, revision))


@router.post("/attempts/{attempt_id}/written/{item_id}/decision")
def post_written_decision(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        request_id, revision = mutation_headers(req)
        result, replayed = written_mod.record_decision(
            conn, req.path_params["attempt_id"], req.path_params["item_id"], req.json(), actor_id=user.user_id,
            request_id=request_id, expected_revision=revision, resolver=_resolver(req),
        )
        return Response.json(result, status=200 if replayed else 201, headers=_headers(replayed, revision))


@router.post("/attempts/{attempt_id}/written/{item_id}/claim-check")
def post_claim_check(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        request_id, revision = mutation_headers(req)
        config = req.ctx.config
        result, replayed = claims_mod.run_check(
            conn, req.path_params["attempt_id"], req.path_params["item_id"], req.json(), actor_id=user.user_id,
            request_id=request_id, expected_revision=revision, store=req.ctx.evidence,
            checker=config.claim_checker, mode=config.claim_checks, resolver=_resolver(req),
        )
        return Response.json(result, status=200 if replayed else 201, headers=_headers(replayed, revision))


@router.post("/attempts/{attempt_id}/presentation")
def post_presentation(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = _professor_attempt(conn, req, user.user_id)
        request_id, revision = mutation_headers(req)
        result, replayed = review_mod.record_presentation(
            conn, att.attempt_id, req.json(), actor_id=user.user_id, request_id=request_id,
            expected_revision=revision, resolver=_resolver(req),
        )
        return Response.json(result, status=200 if replayed else 201, headers=_headers(replayed, revision))


@router.get("/attempts/{attempt_id}/review")
def get_review(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = _professor_attempt(conn, req, user.user_id)
        view = review_mod.review_view(
            conn, att.attempt_id, resolver=_resolver(req), machine_inputs=_machine_inputs(req),
            claim_check_mode=req.ctx.config.claim_checks,
        )
        return Response.json(view, headers=_headers(False, att.revision))


# ---------------------------------------------------------------- RubricAmendment

def _professor_amendment(conn, req: Request, user_id: str) -> dict:
    view = amend_mod.get_amendment(conn, req.path_params["amendment_id"])
    ev = get_exam_version(conn, view["exam_version_id"])
    if not attempts.is_course_professor(conn, ev.course_id, user_id):
        raise Forbidden("このコースの教授だけが操作できる")
    return view


@router.post("/exam_versions/{exam_version_id}/amendments/plan")
def post_amendment_plan(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        ev = _professor_exam_version(conn, req, user.user_id)
        plan = amend_mod.plan(conn, ev.exam_version_id, req.json(), actor_id=user.user_id, resolver=_resolver(req))
        return Response.json(plan, headers=_headers(False, amend_mod.amendment_count(conn, ev.exam_version_id)))


@router.post("/exam_versions/{exam_version_id}/amendments")
def post_amendment(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        ev = _professor_exam_version(conn, req, user.user_id)
        request_id, count = mutation_headers(req)
        result, replayed = amend_mod.amend(
            conn, ev.exam_version_id, req.json(), actor_id=user.user_id, request_id=request_id,
            expected_count=count, resolver=_resolver(req),
        )
        return Response.json(result, status=200 if replayed else 201,
                             headers=_headers(replayed, amend_mod.amendment_count(conn, ev.exam_version_id)))


@router.get("/exam_versions/{exam_version_id}/amendments")
def get_amendments(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        ev = _professor_exam_version(conn, req, user.user_id)
        items = amend_mod.list_amendments(conn, ev.exam_version_id)
        return Response.json({"exam_version_id": ev.exam_version_id, "amendments": items},
                             headers=_headers(False, len(items)))


@router.get("/amendments/{amendment_id}")
def get_amendment(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        view = _professor_amendment(conn, req, user.user_id)
        return Response.json(view, headers=_headers(False, view["recalc_requests"]))


@router.post("/amendments/{amendment_id}/recalc")
def post_amendment_recalc(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        view = _professor_amendment(conn, req, user.user_id)
        request_id, count = mutation_headers(req)
        body = req.json() if req.body else None
        result, replayed = amend_mod.recalc_request(
            conn, view["amendment_id"], body, actor_id=user.user_id, request_id=request_id, expected_count=count,
            resolver=_resolver(req), machine_inputs=_machine_inputs(req),
        )
        return Response.json(result, headers=_headers(replayed, amend_mod.recalc_request_count(conn, view["amendment_id"])))


@router.get("/attempts/{attempt_id}/amendments")
def get_attempt_amendments(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = attempts.get_attempt(conn, req.path_params["attempt_id"])
        is_student = att.student_id == user.user_id
        if not is_student and not attempts.is_course_professor(conn, att.course_id, user.user_id):
            raise Forbidden("この Attempt を読む権限がない")
        items = amend_mod.notices(conn, att.attempt_id, for_student=is_student)
        return Response.json({"attempt_id": att.attempt_id, "notices": items})
