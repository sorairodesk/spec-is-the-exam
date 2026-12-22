"""教授のホーム：ExamVersion の一覧と、変更カードの公開ボタン。"""

from __future__ import annotations

from typing import Iterable

from n1.api.render import Raw, escape as e
from n1.web.components import advance_button, hidden, hint, not_connected
from n1.web.format import jst
from n1.web.strings import t


def exam_version_rows(rows: Iterable[dict], *, release_connected: bool, request_id: str) -> Raw:
    """教授だけに出す。選定カードと公開の状態、公開ボタン（L4）。

    公開のフォームは HTTP の公開と同じく、要求 ID（X-Request-Id）と公開の件数（If-Match。0 か 1）を持つ。
    """
    body = []
    for r in rows:
        if r["release"] is not None:
            status = e(t("ev_released", card=r["release"]["card"], time=jst(r["release"]["released_at_utc"])))
            action = ""
        elif not release_connected:
            status = e(t("ev_unreleased"))
            action = str(not_connected(t("ev_release_what")))
        else:
            status = e(t("ev_unreleased"))
            note = hint(t("ev_no_frozen")) if r["frozen_count"] == 0 else ""
            action = (
                f'<form method="post" action="/ui/exam_versions/{e(r["exam_version_id"])}/release">'
                f'{hidden("request_id", request_id)}{hidden("revision", 0)}'
                f'{note}{advance_button(t("ev_release_button", card=r["selected_card"]))}</form>'
            )
        action += (f' <a class="btn" href="/ui/roster?exam={e(r["exam_version_id"])}">{e(t("prof_nav_roster"))}</a>'
                   f' <a class="btn" href="/ui/points/{e(r["exam_version_id"])}">{e(t("prof_nav_points"))}</a>')
        body.append(
            f'<tr><td class="mono">{e(r["exam_version_id"])}</td><td>{e(r["selected_card"])}</td>'
            f'<td>{status}</td><td>{e(r["frozen_count"])} / {e(r["total"])}</td><td>{action}</td></tr>'
        )
    return Raw(
        f'<table><tr><th>ExamVersion</th><th>{e(t("ev_col_card"))}</th><th>{e(t("ev_col_release"))}</th>'
        f'<th>{e(t("ev_col_frozen"))}</th><th>{e(t("ev_col_action"))}</th></tr>'
        + "".join(body) + "</table>"
    )
