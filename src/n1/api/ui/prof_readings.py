"""教授の閲覧・読了・準備と口頭の時間の記録（POST /ui/roster/{id}/reading）と、1 人分の画面・一覧に出す欄の組み立て。

点・M8・M9 の分類には何も渡さない。学生の画面と API には出さない。
"""

from __future__ import annotations

from n1.api.deps import open_db, require_user
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.api.ui import prof_data
from n1.contracts import InvalidRequest, N1Error
from n1.web import services as svc
from n1.web.pages import prof_readings as page
from n1.web.strings import t

router = Router()


def _back(att) -> Response:
    return Response.redirect(f"/ui/roster/{att.attempt_id}")


def try_record_view(req: Request, conn, att, user) -> None:
    """教授が採点の状態の答案を開いたとき、初回だけ記録する。失敗しても画面は出す。"""
    record = svc.for_ctx(req.ctx).grading.record_view
    if record is None:
        return
    try:
        record(conn, att.attempt_id, professor_id=user.user_id)
    except Exception:
        return


def section_for(req: Request, conn, att, user, grade_state: dict | None, request_id: str) -> str:
    """1 人分の画面の記録欄。読み出しに失敗した部分は N/A か、欄ごと省く。"""
    grading = svc.for_ctx(req.ctx).grading
    state = timing = d3 = None
    maintenance = None
    readable = False
    try:
        if grading.reading_state is not None:
            state = grading.reading_state(conn, att.attempt_id)
    except Exception:
        state = None
    try:
        if grading.timing_view is not None:
            timing = grading.timing_view(conn, att.attempt_id)
    except Exception:
        timing = None
    try:
        maintenance = ((grade_state or {}).get("machine") or {}).get("maintenance")
        if grading.d3_value is not None and isinstance(maintenance, dict):
            d3 = grading.d3_value(maintenance)
    except Exception:
        d3 = None
        maintenance = None
    try:
        if grading.classification is not None:
            cls = grading.classification(conn, att.attempt_id)
            readable = isinstance(cls, dict) and cls.get("category") in ("flag", "sample_pool")
    except Exception:
        readable = False
    return page.reading_section(att, state, timing, d3, request_id, professor_id=user.user_id, readable=readable,
                               maintenance=maintenance)


def summary_for(req: Request, conn, exam_versions: list[str]) -> str:
    """一覧の下の、試験版ごとの閲覧・読了の集計。有効母数は M8 の集計の値を使う。"""
    grading = svc.for_ctx(req.ctx).grading
    if grading.reading_summary is None:
        return ""
    parts = []
    labels = prof_data.exam_labels(conn, exam_versions)
    for exam_version_id in exam_versions:
        try:
            m8 = grading.cohort_summary(conn, exam_version_id) if grading.cohort_summary is not None else None
        except N1Error:
            m8 = None
        try:
            parts.append(page.summary_section(grading.reading_summary(conn, exam_version_id),
                                            labels.get(exam_version_id, {}).get("label"), m8))
        except N1Error:
            continue
    return "".join(parts)


@router.post("/ui/roster/{attempt_id}/reading")
@common.page
def record(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = common.professor_attempt(req, conn, user)
        form = common.read_form(req)
        if any(len(form.get(name, [])) > 1 for name in ("kind", "minutes", "request_id")):
            raise InvalidRequest(t("readings_dup_field"))
        request_id, _ = common.mutation({**form, "revision": ["0"]})
        kind = common.one(form, "kind")
        text = common.one(form, "minutes").strip()
        minutes = None
        if kind == "read":
            if text:
                raise InvalidRequest(t("readings_read_has_minutes"))
        else:
            # int() は長すぎる数字列で ValueError になるので、先頭の 0 を含めた桁数を先に確かめる
            if len(text) > 3 or not text.isascii() or not text.isdigit() or int(text) > 600:
                raise InvalidRequest(t("readings_bad_minutes"))
            minutes = int(text)
        write = svc.require(svc.for_ctx(req.ctx).grading.record_reading, t("readings_nc"))
        write(conn, att.attempt_id, kind=kind, minutes=minutes, actor_id=user.user_id, request_id=request_id)
    return _back(att)
