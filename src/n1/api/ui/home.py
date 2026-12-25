"""一覧（/ui/）。学生は自分の Attempt、教授は担当コースの Attempt・変更カードの公開・M9。"""

from __future__ import annotations

from n1.api.deps import current_user, open_db
from n1.api.render import Raw
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.api.ui import _detail as detail_tools
from n1.api.ui import prof_data
from n1.web import services as svc
from n1.web import views
from n1.web.pages import prof_home
from n1.web.strings import t
from n1.web.views import e

router = Router()


def professor_exam_versions(conn, user_id: str) -> list[dict]:
    out = []
    labels = prof_data.exam_labels(conn, prof_data.exam_versions_of(conn, user_id))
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
            "title": labels.get(ev["exam_version_id"], {}).get("title", ""),
            "number": labels.get(ev["exam_version_id"], {}).get("number", 1),
            "selected_card": ev["selected_card"],
            "release": dict(release) if release else None,
            "total": counts["total"] or 0,
            "frozen_count": counts["frozen"] or 0,
        })
    return out


def home_m9(conn, services: svc.Services, exam_versions: list[dict]) -> Raw:
    """教授の一覧：ExamVersion ごとの M9 バッチと、バッチを走らせるフォーム。"""
    if services.grading.list_batches is None:
        return views.not_connected(t("nc_m9"))
    parts = []
    for ev in exam_versions:
        ev_id = ev["exam_version_id"]
        parts.append(f'<h3>{e(t("prof_exam_label_version", title=ev["title"], number=ev["number"]))}</h3>')
        parts.append(str(views.m9_batches(services.grading.list_batches(conn, ev_id))))
        parts.append(str(detail_tools.m9_form(conn, services, ev_id, common.new_request_id())))
    return Raw("".join(parts) or f'<p class="hint">{e(t("home_no_exam_versions"))}</p>')


@router.get("/ui/")
@common.page
def home(req: Request) -> Response:
    with open_db(req) as conn:
        user = current_user(req, conn)
        if user is None:
            return common.html_response(t("home_login_title"), common.login_view(req))
        if user.role == "student":
            rows = conn.execute(
                "SELECT attempt_id, state, revision, deadline_utc FROM attempts WHERE student_id=? ORDER BY attempt_id",
                (user.user_id,),
            ).fetchall()
            main = str(views.student_attempts(rows))
            return common.html_response(t("home_title_student"), main, user=user)

        rows = conn.execute(
            "SELECT a.attempt_id, a.state, a.revision, a.deadline_utc, u.display_name AS student_name"
            " FROM attempts a JOIN enrollments e ON e.course_id=a.course_id AND e.user_id=? AND e.role='professor'"
            " JOIN users u ON u.user_id=a.student_id ORDER BY a.attempt_id",
            (user.user_id,),
        ).fetchall()
        exam_versions = professor_exam_versions(conn, user.user_id)
        change = svc.for_ctx(req.ctx).change
        main = prof_home.intro() + str(prof_home.exam_cards(
            exam_versions, release_connected=change.release is not None, request_id=common.new_request_id()))
        main += views.card(f'<h2>{e(t("prof_home_students_head"))}</h2>{prof_home.student_rows(rows)}')
        main += (f'<details class="card fold"><summary><span class="fold-title">{e(t("panel_m9"))}</span></summary>'
                 f'{home_m9(conn, svc.for_ctx(req.ctx), exam_versions)}</details>')
        return common.html_response(t("home_title_professor"), main, user=user)
