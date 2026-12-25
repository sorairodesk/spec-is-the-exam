"""学生の変更票（M1 の転換判断）の画面。変更カードの対応案は出さない。学生が自分で 3 案を書く。"""

from __future__ import annotations

from typing import Any

from n1.api.render import Raw, escape as e, join_raw
from n1.web.components import advance_button, card, choice, chip, hidden, not_connected, text_input, textarea
from n1.web.pages import common_stages
from n1.web.strings import t

MAX_CHARS = 4000  # L4 の上限と同じ
OPTION_COUNT = 3
TICKET_STAGE = 5


def _field(label: str, control: str) -> str:
    return f'<p><label class="field">{e(label)}<br>{control}</label></p>'


def ticket_form(att: Any, request_id: str, *, connected: bool) -> Raw:
    if not connected:
        return not_connected(t("student_ticket_not_connected"))
    options = []
    for n in range(1, OPTION_COUNT + 1):
        options.append(
            f'<div class="ticket-option"><h3>{e(t("student_ticket_option", n=n))}</h3>'
            + _field(t("student_ticket_option_title"), text_input(f"option_title_{n}", maxlength=MAX_CHARS))
            + _field(t("student_ticket_option_cost"), text_input(f"option_cost_{n}", maxlength=MAX_CHARS))
            + "</div>")
    picks = "".join(choice(t("student_ticket_option", n=n), name="recommendation", value=str(n))
                    for n in range(1, OPTION_COUNT + 1))
    return Raw(
        f'<form method="post" action="/ui/attempts/{e(att.attempt_id)}/ticket">'
        f'{hidden("request_id", request_id)}{hidden("revision", att.revision)}'
        + _field(t("student_ticket_variant"), textarea("variant", rows=2, maxlength=MAX_CHARS))
        + _field(t("student_ticket_invariant"), textarea("invariant", rows=2, maxlength=MAX_CHARS))
        + _field(t("student_ticket_affected"), text_input("affected", maxlength=MAX_CHARS))
        + "".join(options)
        + f'<div class="ticket-choice"><h3>{e(t("student_ticket_recommendation"))}</h3>{picks}</div>'
        + _field(t("student_ticket_reason"), textarea("reason", rows=3, maxlength=MAX_CHARS))
        + _field(t("student_ticket_cost"), text_input("cost", maxlength=MAX_CHARS))
        + f'<p>{advance_button(t("student_ticket_submit"))}</p></form>'
    )


def ticket_summary(ticket: dict) -> Raw:
    """出した変更票の読み取り用の表示。"""
    rows = [(t("student_ticket_variant"), ticket["variant"]), (t("student_ticket_invariant"), ticket["invariant"]),
            (t("student_ticket_affected"), " ".join(ticket["affected"]))]
    for n, option in enumerate(ticket["options"], 1):
        mark = " ✓" if n == ticket["recommendation"] else ""
        rows.append((t("student_ticket_option", n=n) + mark, f'{option["title"]} / {option["cost"]}'))
    rows += [(t("student_ticket_reason"), ticket["reason"]), (t("student_ticket_cost"), ticket["cost"])]
    body = "".join(f"<tr><th>{e(k)}</th><td>{e(v)}</td></tr>" for k, v in rows)
    return Raw(card(f"<table>{body}</table>"))


def ticket_page(att: Any, request_id: str, *, connected: bool, ticket: dict | None) -> Raw:
    if ticket is not None:
        button = common_stages.next_button(att.attempt_id, att.state.value, TICKET_STAGE - 1, to_stage=5)
        strip = common_stages.done_strip(chip("ok", t("student_ticket_chip_done")), button)
        waiting = att.state.value in ("CHANGE_OPEN", "REVISING")  # 修正を出したあとは「次に修正を出す」と書かない
        lead_key = "student_ticket_lead_next" if waiting else "student_ticket_lead_done"
        return join_raw([Raw(common_stages.lead(t(lead_key))), Raw(strip), ticket_summary(ticket)])
    return join_raw([Raw(common_stages.lead(t("student_ticket_lead"))),
                     Raw(card(str(ticket_form(att, request_id, connected=connected))))])
