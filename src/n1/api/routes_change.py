"""L4 の HTTP（interfaces §8）：変更カードの公開・閲覧と影響予測。

| メソッド・パス | 誰が | 内容 |
|---|---|---|
| POST /exam_versions/{exam_version_id}/change_release | 教授 | 公開と束縛（FROZEN → CHANGE_OPEN）。If-Match は公開の件数（0 か 1） |
| GET  /exam_versions/{exam_version_id}/change_release | 教授 | 公開記録と束縛した Attempt |
| GET  /attempts/{attempt_id}/change | 本人・教授 | カード。本人の初回閲覧を記録する |
| POST /attempts/{attempt_id}/prediction | 本人 | 影響予測の固定（CHANGE_OPEN → REVISING）。If-Match は Attempt の revision |
| GET  /attempts/{attempt_id}/prediction | 本人・教授 | 固定した予測（点は教授にだけ返す） |
| POST /attempts/{attempt_id}/change-ticket | 本人 | 変更票の確定（REVISING のあいだ、P2 の凍結の前。P2 の判断ログも同じ取引で書く） |
| GET  /attempts/{attempt_id}/change-ticket | 本人・教授 | 確定した変更票 |
| GET  /attempts/{attempt_id}/quizzes | 本人・教授 | 変異 Quiz 2 問。本人には問題だけ、教授には出題の記録と鍵も |
| POST /attempts/{attempt_id}/quiz_answers | 本人 | 2 問の回答（PREDICTING → ORAL_PENDING）。If-Match は Attempt の revision |

学生への応答に、未公開カード・鍵（影響する AC・維持する AC、Quiz の正解と YES/NO）・点を入れない。
"""

from __future__ import annotations

from n1.api.deps import mutation_headers, open_db, require_user
from n1.api.router import Request, Response, Router
from n1.change import prediction as prediction_mod
from n1.change import publication as release_mod
from n1.change import ticket as ticket_mod
from n1.change.materials import ExamMaterials
from n1.contracts import AttemptState, Forbidden, NotFound, StateConflict
from n1.core import attempts, canonical
from n1.core.manifest import get_exam_version
from n1.grading import keys as keys_mod
from n1.mutation import answers as answers_mod

router = Router()


def _resolver(req: Request):
    """資産の resolver。Config に materials_resolver があればそれを使う（テスト用）。"""
    return getattr(req.ctx.config, "materials_resolver", None)


def _replay_headers(replayed: bool, etag: int | None = None) -> list[tuple[str, str]]:
    headers = []
    if etag is not None:
        headers.append(("ETag", f'"{etag}"'))
    if replayed:
        headers.append(("Idempotent-Replay", "true"))
    return headers


# ---------------------------------------------------------------- 公開（教授）

def _require_professor(conn, course_id: str, user_id: str) -> None:
    if not attempts.is_course_professor(conn, course_id, user_id):
        raise Forbidden("このコースの教授だけが操作できる")


@router.post("/exam_versions/{exam_version_id}/change_release")
def post_release(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        ev = get_exam_version(conn, req.path_params["exam_version_id"])
        _require_professor(conn, ev.course_id, user.user_id)
        request_id, revision = mutation_headers(req)
        body_sha = canonical.sha256({"exam_version_id": ev.exam_version_id})
        scope = f"change_release:{ev.exam_version_id}"
        replay = attempts.find_replay(
            conn, scope, request_id, body_sha, actor_id=user.user_id, operation=release_mod.RELEASE_ACTION
        )
        # 再送でも公開の行は作り直さない（再配布しない）。束縛が途中で止まっていれば残りを束縛する。
        rel = release_mod.release(
            conn,
            ev.exam_version_id,
            user.user_id,
            resolver=_resolver(req),
            expected_release_count=None if replay is not None else revision,
            idempotency=None if replay is not None else (scope, request_id, body_sha),
        )
        status = 201 if rel.created else 200
        return Response.json(rel.to_dict(), status=status, headers=_replay_headers(replay is not None, 1))


@router.get("/exam_versions/{exam_version_id}/change_release")
def get_release(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        ev = get_exam_version(conn, req.path_params["exam_version_id"])
        _require_professor(conn, ev.course_id, user.user_id)
        rel = release_mod.get_release(conn, ev.exam_version_id)
        if rel is None:
            raise NotFound("変更カードはまだ公開されていない")
        rel["bound_attempt_ids"] = release_mod.bound_attempts(conn, rel["change_release_id"])
        return Response.json(rel, headers=_replay_headers(False, 1))


# ---------------------------------------------------------------- カードの閲覧

def _readable_attempt(conn, req: Request, user_id: str):
    att = attempts.get_attempt(conn, req.path_params["attempt_id"])
    if not attempts.can_read(conn, att, user_id):
        raise Forbidden("この Attempt を読む権限がない")
    return att


@router.get("/attempts/{attempt_id}/change")
def get_change(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = _readable_attempt(conn, req, user.user_id)
        rel = release_mod.get_release(conn, att.exam_version_id)
        ev = get_exam_version(conn, att.exam_version_id)
        if att.student_id == user.user_id:
            first = release_mod.record_view(conn, att.attempt_id)  # 未公開なら 409
            card = prediction_mod.card_for_attempt(conn, att.attempt_id, _resolver(req))
            choice_ids = card.pop("choice_ids")
            fixed = card.pop("prediction_fixed")
            body = {
                "attempt_id": att.attempt_id,
                "state": att.state.value,
                "revision": att.revision,
                "change_release_id": rel["change_release_id"],
                "released_at_utc": rel["released_at_utc"],
                "first_viewed_at_utc": first,
                "card": card,
                "options_presented": choice_ids,
                "prediction_fixed": fixed,
            }
            return Response.json(body, headers=_replay_headers(False, att.revision))
        # 教授：カード全体と束縛・閲覧の記録
        if rel is None:
            raise StateConflict("変更カードはまだ公開されていない")
        body = {
            "attempt_id": att.attempt_id,
            "state": att.state.value,
            "revision": att.revision,
            "release": rel,
            "binding": release_mod.binding(conn, att.attempt_id),
            "first_viewed_at_utc": release_mod.first_view(conn, att.attempt_id),
            "card": ExamMaterials(ev.manifest, _resolver(req)).card(rel["card"]),
        }
        return Response.json(body, headers=_replay_headers(False, att.revision))


# ---------------------------------------------------------------- 影響予測

@router.post("/attempts/{attempt_id}/prediction")
def post_prediction(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = attempts.get_attempt(conn, req.path_params["attempt_id"])
        if att.student_id != user.user_id:
            raise Forbidden("影響予測を出せるのは本人だけ")
        request_id, revision = mutation_headers(req)
        body = req.json()
        result, replayed = prediction_mod.submit_prediction_body(
            conn,
            att.attempt_id,
            body,
            actor_id=user.user_id,
            request_id=request_id,
            expected_revision=revision,
            resolver=_resolver(req),
        )
        return Response.json(result, headers=_replay_headers(replayed, result["revision"]))


@router.get("/attempts/{attempt_id}/prediction")
def get_prediction(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = _readable_attempt(conn, req, user.user_id)
        pred = prediction_mod.get_prediction(conn, att.attempt_id)
        if pred is None:
            raise NotFound("影響予測はまだない")
        if att.student_id == user.user_id:
            pred.pop("answer_key_version", None)
            return Response.json(pred)
        # 成績と同じ、承認済みの RubricAmendment を重ねた鍵で採点する（interfaces §9.14）
        pred["m5"] = keys_mod.score_m5_json(conn, att.attempt_id, _resolver(req))
        return Response.json(pred)


# ---------------------------------------------------------------- 変更票（interfaces §9.10）

@router.post("/attempts/{attempt_id}/change-ticket")
def post_change_ticket(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = attempts.get_attempt(conn, req.path_params["attempt_id"])
        if att.student_id != user.user_id:
            raise Forbidden("変更票を出せるのは本人だけ")
        request_id, revision = mutation_headers(req)
        result, replayed = ticket_mod.submit_ticket(
            conn, att.attempt_id, user.user_id, req.json(),
            request_id=request_id, expected_revision=revision, resolver=_resolver(req),
        )
        return Response.json(result, status=200 if replayed else 201, headers=_replay_headers(replayed, result["revision"]))


@router.get("/attempts/{attempt_id}/change-ticket")
def get_change_ticket(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = _readable_attempt(conn, req, user.user_id)
        found = ticket_mod.get_ticket(conn, att.attempt_id)
        if found is None:
            raise NotFound("変更票はまだない")
        return Response.json(found)


# ---------------------------------------------------------------- 変異 Quiz

@router.get("/attempts/{attempt_id}/quizzes")
def get_quizzes(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = _readable_attempt(conn, req, user.user_id)
        staff = att.student_id != user.user_id
        if not staff and att.state not in (AttemptState.PREDICTING, AttemptState.ORAL_PENDING,
                                           AttemptState.READY, AttemptState.FINAL):
            raise StateConflict("Quiz はまだ開いていない")
        body = {
            "attempt_id": att.attempt_id,
            "state": att.state.value,
            "revision": att.revision,
            "quizzes": answers_mod.quiz_views(conn, att.attempt_id, staff=staff),
        }
        return Response.json(body, headers=_replay_headers(False, att.revision))


@router.post("/attempts/{attempt_id}/quiz_answers")
def post_quiz_answers(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = attempts.get_attempt(conn, req.path_params["attempt_id"])
        if att.student_id != user.user_id:
            raise Forbidden("Quiz に答えられるのは本人だけ")
        request_id, revision = mutation_headers(req)
        result, replayed = answers_mod.submit_answers(
            conn, att.attempt_id, req.json(),
            actor_id=user.user_id, request_id=request_id, expected_revision=revision,
        )
        return Response.json(result, headers=_replay_headers(replayed, result["revision"]))
