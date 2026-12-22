"""学生の変異の問題（P2-MUTATION）と成績（FINAL 後は合計だけ）の画面。"""

from __future__ import annotations

import json
from typing import Any

from n1.api.render import Raw, escape as e
from n1.web.components import advance_button, hidden, hint, not_connected
from n1.web.display_en import student_text as en
from n1.web.format import jst
from n1.web.pages.student_change import MAX_REASON_CHARS
from n1.web.services import get
from n1.web.strings import t


def _json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def quiz_problem(problem: Any) -> str:
    """学生向けの 1 問。L4 の student_view の項目のうち、ここに書いたものだけを出す。

    鍵・YES/NO の区別・case_id・AC・purpose は、L4 が入れていても出さない。
    """
    slot = get(problem, "slot")
    mutation = get(problem, "mutation") or {}
    steps = get(problem, "input") or []
    parts = [f'<h3>{e(t("quiz_problem", slot=slot))}</h3>']
    parts.append(
        '<table>'
        f'<tr><th>{e(t("quiz_file"))}</th><td class="mono">{e(get(mutation, "file"))}</td></tr>'
        f'<tr><th>{e(t("quiz_line"))}</th><td>{e(get(mutation, "line"))}</td></tr>'
        f'<tr><th>{e(t("quiz_before"))}</th><td><code>{e(get(mutation, "before"))}</code></td></tr>'
        f'<tr><th>{e(t("quiz_after"))}</th><td><code>{e(get(mutation, "after"))}</code></td></tr>'
        '</table>'
    )
    if isinstance(steps, (list, tuple)) and steps:
        rows = "".join(
            f'<tr><td>{i}</td><td class="mono">{e(get(s, "call"))}</td><td class="mono">{e(_json_text(get(s, "args")))}</td>'
            f'<td class="mono">{e(get(s, "bind") or "")}</td></tr>'
            for i, s in enumerate(steps)
        )
        parts.append(f'<h4>{e(t("quiz_steps_head"))}</h4><table><tr><th>#</th><th>{e(t("quiz_col_call"))}</th>'
                     f'<th>{e(t("quiz_col_args"))}</th><th>{e(t("quiz_col_name"))}</th></tr>' + rows + "</table>")
    return "".join(parts)


def _quiz_inputs(problem: Any) -> str:
    slot = get(problem, "slot")
    prefix = f"p{slot}"
    q1, q2, q3, q4 = (get(problem, k) or {} for k in ("q1", "q2", "q3", "q4"))
    choices = get(q1, "choices") or []
    parts = [f'<fieldset><legend>Q1 {e(en(get(q1, "prompt")))}</legend>']
    for c in choices:
        parts.append(f'<label><input type="radio" name="{prefix}_q1" value="{e(c)}"> {e(en(c))}</label> ')
    parts.append("</fieldset>")
    fmt = get(q2, "format") or {}
    items = get(fmt, "items") or []
    parts.append(f'<fieldset><legend>Q2 {e(en(get(q2, "prompt")))}</legend>')
    for i, item in enumerate(items):
        parts.append(f'<label>{e(en(item))} <input type="text" name="{prefix}_q2_{i}"></label><br>')
    parts.append("</fieldset>")
    parts.append(f'<fieldset><legend>Q3 {e(en(get(q3, "prompt")))}</legend>')
    for o in get(q3, "options") or []:
        op = get(o, "op")
        parts.append(
            f'<label><input type="radio" name="{prefix}_q3" value="{e(get(o, "id"))}"> '
            f'<span class="mono">{e(get(o, "id"))}</span>{" " + "<code>" + e(op) + "</code>" if op else ""} {e(en(get(o, "text")))}</label><br>'
        )
    parts.append("</fieldset>")
    parts.append(f'<fieldset><legend>Q4 {e(en(get(q4, "prompt")))}</legend>'
                 f'<textarea class="input" name="{prefix}_q4" rows="4" maxlength="{MAX_REASON_CHARS}"></textarea></fieldset>')
    return "".join(parts)


def quiz_form(att: Any, problems: list[Any], request_id: str, *, submit_connected: bool) -> Raw:
    intro = hint(t("quiz_intro"))
    body = "".join(quiz_problem(p) + _quiz_inputs(p) for p in problems)
    if not submit_connected:
        return Raw(intro + body + str(not_connected(t("quiz_what"))))
    return Raw(
        intro
        + f'<form method="post" action="/ui/attempts/{e(att.attempt_id)}/quiz">'
        f'{hidden("request_id", request_id)}{hidden("revision", att.revision)}'
        + body + f'<p>{advance_button(t("quiz_submit"))}</p></form>'
    )


def quiz_submitted(rows: list[Any]) -> Raw:
    if not rows:
        return Raw(hint(t("quiz_none")))
    items = "".join(f'<li>{e(t("quiz_submitted_row", slot=r["slot"], time=jst(r["submitted_at_utc"])))}</li>' for r in rows)
    return Raw(f'<ul>{items}</ul>{hint(t("quiz_hidden_until_final"))}')


# ---------------------------------------------------------------- 成績

def score_text(score: Any) -> str:
    """L5 の score_json（{num, den, display} か {pending, reason}）を文字にする。計算はしない。"""
    if not isinstance(score, dict):
        return "—"
    if score.get("pending"):
        return t("score_pending", reason=score.get("reason") or t("score_no_reason"))
    if score.get("display") is not None:
        return str(score["display"])
    if "num" in score and "den" in score:
        return f"{score['num']}/{score['den']}"
    return "—"


def student_grade(state: str, final: Any) -> Raw:
    """学生の成績：FINAL の前は何も出さず、FINAL の後は合計だけ。"""
    if state != "FINAL" or not isinstance(final, dict):
        return Raw(f'<p>{e(t("grade_student_hidden"))}</p>')
    total = (final.get("components") or {}).get("total")
    return Raw(
        '<table>'
        f'<tr><th>{e(t("grade_total"))}</th><td class="grade-total">{e(score_text(total))}</td></tr>'
        f'<tr><th>{e(t("grade_finalized"))}</th><td>{e(jst(final.get("finalized_at_utc")))}</td></tr>'
        '</table>'
    )
