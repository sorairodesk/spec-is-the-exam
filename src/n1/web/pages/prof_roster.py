"""教授の一覧：学生 1 人を 1 行にした表。見出しで並べ替え、行を押すと 1 人分へ進む。"""

from __future__ import annotations

from typing import Any

from n1.api.render import Raw, escape as e
from n1.web.components import link_button, link_table, hint
from n1.web.pages.prof_reasons import score_label as score_text
from n1.web.strings import t

HEADERS = (("no", "prof_col_no"), ("name", "prof_col_name"), ("id", "prof_col_id"),
           ("before", "prof_col_before"), ("after", "prof_col_after"), ("total", "prof_col_total"))


def nav(*, exam_version_id: str | None = None) -> str:
    points = (link_button(t("prof_nav_points"), f"/ui/points/{exam_version_id}") if exam_version_id else "")
    return '<div class="prof-nav">' + link_button(t("prof_nav_schedule"), "/ui/schedule") + points + "</div>"


def _score(value: Any) -> str:
    return e(score_text(value)) if isinstance(value, dict) else e(t("prof_none"))


def roster_table(rows: list[dict], *, sort: str, descending: bool, exam: str | None) -> Raw:
    if not rows:
        return Raw(hint(t("prof_roster_empty")))
    hrefs = []
    for key, _ in HEADERS:
        direction = "desc" if key == sort and not descending else "asc"
        extra = f"&exam={e(exam)}" if exam else ""
        hrefs.append(f"/ui/roster?sort={key}&dir={direction}{extra}")
    body = []
    for i, r in enumerate(rows, 1):
        cells = [e(r.get("no", i)),e(r["name"]), f'<span class="mono">{e(r["student_id"])}</span>',
                 _score(r["before"]), _score(r["after"]), _score(r["total"])]
        body.append((f"/ui/roster/{r['attempt_id']}", cells, bool(r["flagged"])))
    return link_table([t(k) for _, k in HEADERS], body, sort_hrefs=hrefs)
