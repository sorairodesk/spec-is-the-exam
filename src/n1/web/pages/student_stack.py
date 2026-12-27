"""学生の 3 画面目「Why <stack>?」：技術の選定理由を書く欄（stack_rationale、interfaces §9.9）。"""

from __future__ import annotations

from typing import Any

from n1.web.render import Raw, escape as e
from n1.web.components import advance_button, hidden, link_button, textarea, text_input
from n1.web.strings import t

STACK_STAGE = 3
STACK_NAME_MAX = 40
ANSWER_MAX_CHARS = 4000  # L5 の ANSWER_MAX_CHARS と同じ


def clean_stack_name(raw: str | None) -> str:
    """見出しに入れる技術の名前。制御文字を除き、40 文字までにする。"""
    text = "".join(ch for ch in (raw or "") if ch.isprintable()).strip()
    return text[:STACK_NAME_MAX]


def stack_title(stack: str) -> str:
    return t("student_stack_title_named", stack=stack) if stack else t("student_stack_title_plain")


def stack_form(attempt_id: str, *, stack: str, body: str, request_id: str, revision: Any, editable: bool) -> Raw:
    """編集できるときは入力欄、凍結後は読み取りだけ。"""
    if not editable:
        shown = e(body) if body else e(t("student_stack_empty"))
        return Raw(f'<div class="student-answer">{shown}</div><p class="hint">{e(t("student_stack_locked"))}</p>')
    return Raw(
        f'<form method="post" action="/ui/attempts/{e(attempt_id)}/stack">'
        f'{hidden("request_id", request_id)}{hidden("revision", revision)}'
        f'<p><span class="field">{e(t("student_stack_name_label"))}</span>'
        f'{text_input("stack", value=stack, maxlength=STACK_NAME_MAX, placeholder=t("student_stack_name_placeholder"), aria_label=t("student_stack_name_label"))}</p>'
        f'<p><label class="field" for="stack-body">{e(t("student_stack_answer_label"))}</label>'
        f'{textarea("body", value=body, rows=8, field_id="stack-body", maxlength=ANSWER_MAX_CHARS)}</p>'
        f'<p>{advance_button(t("student_stack_save"))}</p></form>'
        f'<p>{link_button(t("student_stack_back"), f"/ui/attempts/{attempt_id}/submit")}</p>'
    )
