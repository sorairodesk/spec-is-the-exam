"""一覧（/ui/）。学生は自分の Attempt、教授は担当コースの Attempt・変更カードの公開・M9。"""

from __future__ import annotations

from n1.api.deps import current_user, open_db
from n1.api.render import Raw
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.api.ui import _detail as detail_tools
from n1.web import services as svc
from n1.web import views
from n1.web.strings import t
from n1.web.views import e

router = Router()


def professor_exam_versions(conn, user_id: str) -> list[dict]:
    out = []
    for ev in conn.execute(
        "SELECT v.exam_version_id, v.selected_card FROM exam_versions v"
        " JOIN enrollments e ON e.course_id=v.course_id AND e.user_id=? AND e.role='professor'"
        " ORDER BY v.exam_version_id",
        (user_id,),
    ):
        release = conn.execute(
            "SELECT card, released_at_utc FROM change_releases WHERE exam_version_id=? ORDER BY released_at_utc LIMIT 1",
            (ev["exam_version_id"],),
        ).fetchone()
        counts = conn.execute(
            "SELECT COUNT(*) AS total, SUM(CASE WHEN state='FROZEN' THEN 1 ELSE 0 END) AS frozen"
            " FROM attempts WHERE exam_version_id=?",
            (ev["exam_version_id"],),
        ).fetchone()
        out.append({
            "exam_version_id": ev["exam_version_id"],
            "selected_card": ev["selected_card"],
            "release": dict(release) if release else None,
            "total": counts["total"] or 0,
            "frozen_count": counts["frozen"] or 0,
        })
    return out


def prof_entries() -> str:
    """教授の入口：学生の一覧（/ui/roster）と口頭試問の予約（/ui/schedule）。"""
    return (f'<p class="home-links">{views.link_button(t("home_roster"), "/ui/roster")} '
            f'{views.link_button(t("home_schedule"), "/ui/schedule")}</p>')


def home_m9(conn, services: svc.Services, exam_versions: list[dict]) -> Raw:
    """教授の一覧：ExamVersion ごとの M9 バッチと、バッチを走らせるフォーム。"""
    if services.grading.list_batches is None:
        return views.not_connected(t("nc_m9"))
    parts = []
    for ev in exam_versions:
        ev_id = ev["exam_version_id"]
        parts.append(f'<h3 class="mono">{e(ev_id)}</h3>')
        parts.append(str(views.m9_batches(services.grading.list_batches(conn, ev_id))))
        parts.append(str(detail_tools.m9_form(conn, services, ev_id, common.new_request_id())))
    return Raw("".join(parts) or f'<p class="hint">{e(t("home_no_exam_versions"))}</p>')


@router.get("/ui/")
@common.page
def home(req: Request) -> Response:
    with open_db(req) as conn:
        user = current_user(req, conn)
        if user is None:
            return common.html_response(t("home_login_title"), views.login_page(req.ctx.google is not None))
        if user.role == "student":
            rows = conn.execute(
                "SELECT attempt_id, state, revision, deadline_utc FROM attempts WHERE student_id=? ORDER BY attempt_id",
                (user.user_id,),
            ).fetchall()
            main = views.panel(t("panel_my_attempts"), views.attempt_rows(rows, show_student=False))
            main += "".join(str(views.stage_entry(r["attempt_id"], r["state"])) for r in rows)
            return common.html_response(t("home_title_student"), main, user=user)

        rows = conn.execute(
            "SELECT a.attempt_id, a.state, a.revision, a.deadline_utc, u.display_name AS student_name"
            " FROM attempts a JOIN enrollments e ON e.course_id=a.course_id AND e.user_id=? AND e.role='professor'"
            " JOIN users u ON u.user_id=a.student_id ORDER BY a.attempt_id",
            (user.user_id,),
        ).fetchall()
        exam_versions = professor_exam_versions(conn, user.user_id)
        change = svc.for_ctx(req.ctx).change
        main = prof_entries()
        main += views.panel(t("panel_course_attempts"), views.attempt_rows(rows, show_student=True))
        main += views.panel(t("panel_release"), views.exam_version_rows(
            exam_versions, release_connected=change.release is not None, request_id=common.new_request_id()))
        main += views.panel(t("panel_m9"), home_m9(conn, svc.for_ctx(req.ctx), exam_versions))
        return common.html_response(t("home_title_professor"), main, user=user)
