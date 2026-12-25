"""学生の6画面目「Quick check」：自分のコードを1行変えたら何が出力されるか。1画面に1問ずつ出す。

問題と正誤は L4 の変異クイズそのまま（変えたコードを実際に動かした結果で機械的に決まる）。ここは表示だけで、判定しない。
"""

from __future__ import annotations

import json
import re
from typing import Any

from n1.web.render import Raw, escape as e
from n1.web.components import advance_button, card, chip, choice, hidden, textarea, text_input
from n1.web.pages import common_stages
from n1.web.ja_en import quiz_text as en
from n1.web.format import jst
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


def _loads(text: Any) -> Any:
    try:
        return json.loads(text) if text is not None else None
    except (TypeError, ValueError):
        return text


def _answer_texts(answer: Any) -> list[str]:
    """提出済みの答え 1 件を、問 1〜4 の表示文字列にする。答えがなければ空の文字列。"""
    if answer is None:
        return ["", "", "", ""]
    q2 = _loads(answer["q2_json"])
    q2_text = ", ".join(str(x) for x in q2 if str(x).strip()) if isinstance(q2, list) else str(q2 or "")
    q3 = _loads(answer["q3_json"])
    q3_text = ", ".join(str(x) for x in q3) if isinstance(q3, list) else str(q3 or "")
    return [str(answer["q1"] or ""), q2_text, q3_text, str(answer["q4_text"] or "")]


def answered_count(problems: list[Any], answers: dict[int, Any]) -> tuple[int, int]:
    """答えのある問の数と、全部の問の数（1 問題あたり 4 問）。"""
    done = sum(1 for p in problems for text in _answer_texts(answers.get(get(p, "slot"))) if text.strip())
    return done, 4 * len(problems)


def quick_review(problems: list[Any], answers: dict[int, Any]) -> str:
    """出した答えを読むだけの形で並べる。正誤は出さない（採点は別の画面）。"""
    cards = []
    for i, problem in enumerate(problems, 1):
        texts = _answer_texts(answers.get(get(problem, "slot")))
        rows = []
        for key, text in zip(("q1", "q2", "q3", "q4"), texts):
            prompt = en(get(get(problem, key) or {}, "prompt")) or ""
            rows.append(f'<dt>{e(prompt)}</dt><dd>{e(text) if text.strip() else chip("na", t("student_quick_blank"))}</dd>')
        cards.append(card(f'<p class="card-title">{e(t("student_quick_counter", n=i, total=len(problems)))}</p>'
                          f'{quick_diff(get(problem, "mutation") or {})}<dl class="quick-review">{"".join(rows)}</dl>'))
    return f'<div class="quick-review-grid">{"".join(cards)}</div>'


def quick_done(attempt_id: str = "", state: str = "", problems: list[Any] | None = None,
               answers: dict[int, Any] | None = None, submitted_at: str = "") -> Raw:
    button = common_stages.next_button(attempt_id, state, QUICK_STAGE) if attempt_id else ""
    chips = chip("ok", t("student_quick_chip_done"))
    review = ""
    if problems and answers:
        done, total = answered_count(problems, answers)
        chips += chip("ok" if done == total else "warn", t("student_quick_answered", n=done, total=total))
        if submitted_at:
            chips += f'<span class="quick-submitted">{e(t("student_quick_submitted_at", at=jst(submitted_at)))}</span>'
        review = quick_review(problems, answers)
    strip = common_stages.done_strip(chips, button)
    lead_key = "student_quick_lead_next" if state == "ORAL_PENDING" else "student_quick_lead_done"
    return Raw(common_stages.lead(t(lead_key)) + strip + review)
