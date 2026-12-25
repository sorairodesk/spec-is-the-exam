"""GET /ui/roster：教授の一覧（学生 1 人 1 行）。"""

from __future__ import annotations

from n1.api.deps import open_db, require_user
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.api.ui import prof_data
from n1.api.ui import prof_readings as readings
from n1.contracts import Forbidden, N1Error
from n1.web import services as svc
from n1.web.pages import prof_m8 as m8_page
from n1.web.pages import prof_roster as page
from n1.web.strings import t

router = Router()


def _m8_summary(req: Request, conn, exam_versions: list[str]) -> str:
    """一覧の下の source 別の参考集計。試験版ごとに別の枠にする（版をまたいで混ぜない）。

    渡された版は、この教授が担当するものだけ。読めなくても、一覧そのものは出す。
    """
    summary = svc.for_ctx(req.ctx).grading.cohort_summary
    if summary is None:
        return ""
    parts = []
    labels = prof_data.exam_labels(conn, exam_versions)
    for exam_version_id in exam_versions:
        try:
            parts.append(m8_page.summary_section(summary(conn, exam_version_id), labels.get(exam_version_id, {}).get("label")))
        except N1Error:
            continue
    return "".join(parts)


@router.get("/ui/roster")
@common.page
def roster(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        if user.role != "professor":
            raise Forbidden(t("msg_professor_only"))
        exam = req.query_one("exam") or None
        versions = prof_data.exam_versions_of(conn, user.user_id)
        if exam is not None and exam not in versions:  # 他コースの試験版は、一覧も集計も見せない
            raise Forbidden(t("msg_professor_only"))
        sort = req.query_one("sort") or "no"
        if sort not in prof_data.SORTS:
            sort = "no"
        descending = req.query_one("dir") == "desc"
        rows = [prof_data.summarize(req, conn, r) for r in prof_data.professor_rows(conn, user.user_id, exam)]
        for number, row in enumerate(rows, 1):  # No. は並べ替えの前に固定する
            row["no"] = number
        rows = prof_data.sort_rows(rows, sort, descending)
        if sort == "no" and not descending:  # 既定の並びでは、確認が要る学生を先頭に（同じ並びの中の順は保つ）
            rows.sort(key=lambda r: not page.needs_check(r))
        shown = [exam] if exam else versions
        main = (page.nav(exam_version_id=exam or (versions[0] if versions else None))
                + page.intro([lab["label"] for lab in prof_data.exam_labels(conn, shown).values()])
                + page.summary_stats(rows)
                + str(page.roster_table(rows, sort=sort, descending=descending, exam=exam))
                + _m8_summary(req, conn, shown)
                + readings.summary_for(req, conn, shown))
        return common.html_response(t("prof_roster_title"), main, user=user)
