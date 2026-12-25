"""学生の6画面目「Quick check」：自分のコードを1行変えたら何が出力されるか。1画面に1問ずつ出す。

問題と正誤は L4 の変異クイズそのまま（変えたコードを実際に動かした結果で機械的に決まる）。ここは表示だけで、判定しない。
"""

from __future__ import annotations

import json
import re
from typing import Any

from n1.api.render import Raw, escape as e
from n1.web.components import advance_button, card, chip, choice, hidden, textarea, text_input
from n1.web.pages import common_stages
from n1.web.ja_en import quiz_text as en
from n1.web.pages.student_change import MAX_REASON_CHARS
from n1.web.services import get
from n1.web.strings import t

QUICK_STAGE = 6
CARRY = re.compile(r"^p\d+_q[1-4](_\d+)?$")  # 前の問題の答えを次の画面へ持ち回る欄の名前


def _json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def quick_diff(mutation: Any) -> str:
    """変えた1行。元の行（-）と変えた行（+）を並べる。"""
    return (
        '<div class="quick-diff mono">'
        f'<div class="diff-meta">{e(get(mutation, "file"))}:{e(get(mutation, "line"))}</div>'
        f'<div class="diff-del"><span aria-hidden="true">- </span>{e(get(mutation, "before"))}</div>'
        f'<div class="diff-add"><span aria-hidden="true">+ </span>{e(get(mutation, "after"))}</div>'
        '</div>'
    )


def quick_steps(steps: Any) -> str:
    if not isinstance(steps, (list, tuple)) or not steps:
        return ""
    rows = "".join(
        f'<tr><td>{i}</td><td class="mono">{e(get(s, "call"))}</td><td class="mono">{e(_json_text(get(s, "args")))}</td>'
        f'<td class="mono">{e(get(s, "bind") or "")}</td></tr>'
        for i, s in enumerate(steps)
    )
    return (f'<h3>{e(t("student_quick_steps"))}</h3><table><tr><th>#</th><th>{e(t("student_quick_call"))}</th>'
            f'<th>{e(t("student_quick_args"))}</th><th>{e(t("student_quick_name"))}</th></tr>{rows}</table>')


def quick_inputs(problem: Any) -> str:
    slot = get(problem, "slot")
    prefix = f"p{slot}"
    q1, q2, q3, q4 = (get(problem, k) or {} for k in ("q1", "q2", "q3", "q4"))
    pts = get(problem, "points") or {}

    def legend(q: Any, key: str) -> str:
        n = get(pts, key)
        suffix = f' <span class="quick-points">({e(t("student_quick_points", n=n))})</span>' if n is not None else ""
        return f"<legend>{e(en(get(q, 'prompt')))}{suffix}</legend>"

    parts = [f'<fieldset class="quick-q">{legend(q1, "q1")}']
    parts += [choice(str(en(c)), name=f"{prefix}_q1", value=str(c)) for c in get(q1, "choices") or []]
    parts.append("</fieldset>")
    items = get(get(q2, "format") or {}, "items") or []
    parts.append(f'<fieldset class="quick-q">{legend(q2, "q2")}')
    for i, item in enumerate(items):
        parts.append(f'<label class="field">{e(en(item))} {text_input(f"{prefix}_q2_{i}")}</label>')
    parts.append("</fieldset>")
    parts.append(f'<fieldset class="quick-q">{legend(q3, "q3")}')
    for o in get(q3, "options") or []:
        op = get(o, "op")
        label = f'{get(o, "id")}  {op + "  " if op else ""}{en(get(o, "text")) or ""}'
        parts.append(choice(label, name=f"{prefix}_q3", value=str(get(o, "id"))))
    parts.append("</fieldset>")
    parts.append(f'<fieldset class="quick-q">{legend(q4, "q4")}'
                 f'{textarea(f"{prefix}_q4", rows=4, maxlength=MAX_REASON_CHARS, aria_label=en(get(q4, "prompt")) or "")}</fieldset>')
    return "".join(parts)


def carried_fields(form: dict[str, list[str]], *, skip_slot: int | None = None) -> str:
    """前の問題の答えを隠し欄で次の画面へ持ち回る（最後の問題で、まとめて L4 に出す）。"""
    out = []
    for name, values in form.items():
        if CARRY.match(name) and not (skip_slot is not None and name.startswith(f"p{skip_slot}_")):
            out.append(hidden(name, values[0] if values else ""))
    return "".join(out)


def quick_step(att: Any, problems: list[Any], index: int, request_id: str, *, carried: str = "") -> Raw:
    """index 番目（0 始まり）の問題。最後の問題だけ送信、それ以外は次へ。進むボタンはこの1つだけ。"""
    problem = problems[index]
    total = len(problems)
    last = index + 1 == total
    counter = t("student_quick_counter", n=index + 1, total=total)
    form = (
        f'<form method="post" action="/ui/attempts/{e(att.attempt_id)}/quick">'
        f'{hidden("request_id", request_id)}{hidden("revision", att.revision)}{hidden("step", index + 1)}'
        f'{carried}'
        f'<p class="quick-counter">{e(counter)}</p>'
        f'{quick_diff(get(problem, "mutation") or {})}{quick_steps(get(problem, "input"))}{quick_inputs(problem)}'
        f'<p>{advance_button(t("student_quick_submit") if last else t("student_quick_next"))}</p></form>'
    )
    return Raw(common_stages.lead(t("student_quick_lead")) + card(form))


def quick_not_ready() -> Raw:
    return Raw(common_stages.lead(t("student_quick_lead_wait")) + card(f'<p class="not-ready">{e(t("student_quick_not_ready"))}</p>'))


def quick_done(attempt_id: str = "", state: str = "") -> Raw:
    button = common_stages.next_button(attempt_id, state, QUICK_STAGE) if attempt_id else ""
    strip = common_stages.done_strip(chip("ok", t("student_quick_chip_done")), button)
    lead_key = "student_quick_lead_next" if state == "ORAL_PENDING" else "student_quick_lead_done"
    return Raw(common_stages.lead(t(lead_key)) + strip)
