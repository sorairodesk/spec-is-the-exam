"""教授のホーム：試験ごとのカード（題名・版の番号・公開の状態・公開ボタン）と、担当の学生の一覧。"""

from __future__ import annotations

from typing import Iterable

from n1.web.render import Raw, escape as e
from n1.web.components import advance_button, card, chip, hidden, hint, link_table, not_connected
from n1.web.format import jst
from n1.web.pages.prof_roster import status_chip
from n1.web.strings import t


def _release(r: dict, *, release_connected: bool, request_id: str) -> tuple[str, str]:
    """(公開の状態の札, 公開のフォームなど)。

    公開のフォームは HTTP の公開と同じく、要求 ID（X-Request-Id）と公開の件数（If-Match。0 か 1）を持つ。
    """
    if r["release"] is not None:
        when = jst(r["release"]["released_at_utc"])
        return chip("ok", t("prof_ev_released"), title=t("ev_released", card=r["release"]["card"], time=when)), \
            f'<span class="hint">{e(t("prof_ev_released_at", time=when))}</span>'
    status = chip("warn", t("ev_unreleased"))
    if not release_connected:
        return status, str(not_connected(t("ev_release_what")))
    note = hint(t("ev_no_frozen")) if r["frozen_count"] == 0 else ""
    return status, (
        f'<form method="post" action="/ui/exam_versions/{e(r["exam_version_id"])}/release">'
        f'{hidden("request_id", request_id)}{hidden("revision", 0)}'
        f'{advance_button(t("ev_release_button", card=r["selected_card"]))}{note}</form>'
    )


def intro(*, released: bool = True) -> str:
    """公開したあとは学生を選ぶ案内、公開の前は先に公開するよう促す。"""
    return f'<p class="page-intro">{e(t("prof_home_intro" if released else "prof_home_intro_unreleased"))}</p>'


def exam_cards(rows: Iterable[dict], *, release_connected: bool, request_id: str) -> Raw:
    """教授だけに出す。1 つの試験版を 1 枚のカードにする。内部の ID は出さない。"""
    out = []
    for r in rows:
        status, action = _release(r, release_connected=release_connected, request_id=request_id)
        links = (f'<a class="btn btn-advance" href="/ui/roster?exam={e(r["exam_version_id"])}">{e(t("prof_review_students"))}</a>'
                 f'<a class="btn" href="/ui/points/{e(r["exam_version_id"])}">{e(t("prof_nav_points"))}</a>')
        # 凍結中の人数は公開の前だけ意味がある。公開すると次の状態へ進み、0 に戻って見えるため出さない。
        progress = hint(t("prof_ev_progress", frozen=r["frozen_count"], total=r["total"])) if r["release"] is None else ""
        out.append(card(
            f'<div class="exam-head"><h2>{e(r["title"])}</h2><span class="exam-version" title="{e(r["selected_card"])}">{e(t("prof_ev_version", number=r["number"]))}</span>{status}</div>'
            f'{progress}'
            f'<div class="exam-actions">{action}<span class="exam-links">{links}</span></div>',
            cls="exam-card"))
    return Raw("".join(out))


def student_rows(rows: Iterable) -> Raw:
    """担当コースの学生。行を押すと、その学生の画面へ進む。"""
    body = []
    for r in rows:
        cells = [f'<strong>{e(r["student_name"])}</strong>', status_chip(r["state"]), e(jst(r["deadline_utc"]))]
        body.append((f'/ui/roster/{r["attempt_id"]}', cells, False))
    if not body:
        return Raw(f"<p>{e(t('attempts_none'))}</p>")
    return link_table([t("attempts_col_student"), t("attempts_col_state"), t("attempts_col_deadline")], body)
