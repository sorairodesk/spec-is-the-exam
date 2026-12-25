"""教授の一覧：学生 1 人を 1 行にした表。見出しで並べ替え、行を押すと 1 人分へ進む。"""

from __future__ import annotations

from typing import Any

from n1.web.render import Raw, escape as e
from n1.web.components import card, chip, hint, stats
from n1.web.format import state_label
from n1.web.pages.prof_reasons import score_chip
from n1.web.strings import t

HEADERS = (("no", "prof_col_no"), ("name", "prof_col_name"), ("before", "prof_col_before"),
           ("after", "prof_col_after"), ("total", "prof_col_total"), (None, "prof_col_status"), (None, "prof_col_next"))
WORKING_STATES = ("DRAFT", "AUTHORING", "FROZEN", "CHANGE_OPEN", "REVISING", "PREDICTING")
STATE_KINDS = {"ORAL_PENDING": "warn", "READY": "info", "FINAL": "ok"}


def nav(*, exam_version_id: str | None = None, back: bool = False) -> str:
    """一覧の上の小さな道具。左の欄と重なる Schedule は出さない。"""
    links = []
    if back:
        links.append(f'<a class="btn btn-small" href="/ui/roster">{e(t("prof_back"))}</a>')
    elif exam_version_id:
        href = f'/ui/points/{e(exam_version_id)}'
        links.append(f'<a class="btn btn-small" href="{href}">{e(t("prof_tools_points"))}</a>')
        # 狭い幅では、見出しの横のボタンをやめて「More」のメニューにしまう
        menu = (f'<details class="list-tools tools-menu"><summary aria-label="{e(t("prof_more"))}">{e(t("prof_more"))}</summary>'
                f'<div class="tools-body"><a class="btn btn-small" href="{href}">{e(t("prof_tools_points"))}</a></div></details>')
        return f'<div class="list-tools tools-wide">{"".join(links)}</div>{menu}'
    return '<div class="list-tools">' + "".join(links) + "</div>" if links else ""


def next_step(row: dict) -> str:
    """その学生について、教授が次にすること。"""
    state = row["state"]
    if state == "FINAL":
        return t("prof_next_done")
    if row.get("pending_count"):
        n = row["pending_count"]
        return t("prof_review_pending_one") if n == 1 else t("prof_review_pending", n=n)
    if state == "READY":
        return t("prof_next_finalize")
    if state == "ORAL_PENDING":
        return t("prof_next_ready")
    return t("prof_next_student")


def _next_cell(row: dict) -> str:
    """次の操作。確認する件が残っていれば、押せる主ボタンの見た目にする（行全体のリンクと同じ行き先）。"""
    text = e(next_step(row))
    if row["state"] != "FINAL" and row.get("pending_count"):
        return f'<span class="btn btn-advance btn-small next-action">{text}</span>'
    return text


def needs_check(row: dict) -> bool:
    """教授の確認がまだ要る行か。確定した行は、印が付いた記録だけを灰色で残し、確認待ちには数えない。"""
    return bool(row["flagged"]) and row["state"] != "FINAL"


def summary_stats(rows: list[dict]) -> str:
    """今の一覧のデータから数えられる要約だけ。"""
    flagged = sum(1 for r in rows if needs_check(r))
    waiting = sum(1 for r in rows if r["state"] in ("ORAL_PENDING", "READY"))
    return stats([
        (t("prof_stat_students"), e(len(rows))),
        (t("prof_stat_check"), f'<span class="{"stat-alert" if flagged else "stat-calm"}">{flagged}</span>'),
        (t("prof_stat_waiting"), e(waiting)),
        (t("prof_stat_final"), e(sum(1 for r in rows if r["state"] == "FINAL"))),
    ])


def _status(row: dict) -> str:
    state = row["state"]
    return status_chip(state)


def status_chip(state: str) -> str:
    """状態の札（先頭を大文字にする）。Exams の表と同じ見た目にそろえる。"""
    label = state_label(state)
    return chip(STATE_KINDS.get(state, "na"), label[:1].upper() + label[1:])


def intro(exam_labels: list[str] | None = None) -> str:
    """見出しの下。どの試験の一覧かを先に書き、次に使い方を書く。"""
    which = f'<p class="page-exam">{e(" / ".join(exam_labels))}</p>' if exam_labels else ""
    return which + f'<p class="page-intro">{e(t("prof_roster_intro"))}</p>'


def check_mark() -> str:
    return f'<span class="check-mark" title="{e(t("prof_check_why"))}">{e(t("prof_check_mark"))}</span>'


def row_mark(row: dict) -> str:
    """名前の横の印。確定前は赤い「Check needed」、確定後は灰色の「Flagged」。"""
    if needs_check(row):
        return check_mark()
    if row["flagged"]:
        return f'<span class="flag-record" title="{e(t("prof_flag_record_why"))}">{e(t("prof_flag_record"))}</span>'
    return ""


def roster_table(rows: list[dict], *, sort: str, descending: bool, exam: str | None) -> Raw:
    if not rows:
        return Raw(hint(t("prof_roster_empty")))
    extra = f"&amp;exam={e(exam)}" if exam else ""
    heads = []
    for key, label in HEADERS:
        if key is None:
            heads.append(f"<th>{e(t(label))}</th>")
            continue
        direction = "desc" if key == sort and not descending else "asc"
        heads.append(f'<th><a class="sort" href="/ui/roster?sort={key}&amp;dir={direction}{extra}">{e(t(label))}</a></th>')
    body = []
    for i, r in enumerate(rows, 1):
        cells = [
            ("no", e(r.get("no", i))),
            # 行全体のリンクは、狭い幅でも隠さない名前のセルに置く（番号のセルは 800px 以下で消える）
            ("name", f'<a class="row-anchor" href="/ui/roster/{e(r["attempt_id"])}" aria-label="{e(t("prof_open_student", name=r["name"]))}"><strong>{e(r["name"])}</strong></a>'
                     + row_mark(r)),
            ("before", score_chip(r["before"])),
            ("after", score_chip(r["after"])),
            ("total", score_chip(r["total"])),
            ("status", _status(r)),
            ("next", _next_cell(r)),
        ]
        tds = "".join(f'<td class="c-{k}" data-label="{e(t(h[1]))}">{v}</td>' for (k, v), h in zip(cells, HEADERS))
        css = "row-link flagged" if needs_check(r) else "row-link"
        body.append(f'<tr class="{css}">{tds}<td class="chev"><span aria-hidden="true">&gt;</span></td></tr>')
    table = f'<table class="link-table roster-table"><tr>{"".join(heads)}<th class="chev-col"></th></tr>{"".join(body)}</table>'
    return Raw(card(table, cls="roster-card"))
