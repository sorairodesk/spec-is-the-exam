"""学生の変更カードと影響予測（M5）の画面。"""

from __future__ import annotations

import json
import re
from typing import Any

from n1.api.render import Raw, escape as e, join_raw
from n1.web.components import advance_button, hidden, hint, not_connected
from n1.web.display_en import student_text as en
from n1.web.format import jst
from n1.web.services import get
from n1.web.strings import t

# 学生に見せてよいカードの項目。L4 の card_for_attempt（STUDENT_CARD_FIELDS）と同じ。
# 影響集合 affected_acs・keep_acs、適格性の内訳、公開範囲は出さない。
CARD_PUBLIC_KEYS = ("card_id", "title", "variant", "invariant")
EXAMPLE_PUBLIC_KEYS = ("input", "before", "after")
# 変更票の案は予測の確定後だけ見せる（L4 の AFTER_PREDICTION_FIELDS）。推奨の印と代償もこのときだけ。
OPTION_PUBLIC_KEYS = ("id", "title", "recommended", "cost")
MAX_REASON_CHARS = 4000  # L4 の上限と同じ


RULE_STAGE = 4
_N = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"  # 桁区切りの数（1,000）を 1 つの数として取る
_UNIT = r"[^\d\s、。,.;]{0,3}"  # 日・円・個などの単位
# 前→後を文が明示しているときだけ数字の対にする（「14日から21日に」「14→21」「from 14 to 21」）
EXPLICIT_CHANGE = re.compile(
    rf"{_N}\s*{_UNIT}\s*(?:から|→|->|=>)\s*{_N}|\bfrom\s+{_N}\s*{_UNIT}\s+to\s+{_N}", re.IGNORECASE)


def change_numbers(variant: Any) -> tuple[str, str] | None:
    """変更カードの variant から「前→後」の数字を取る。前後を明示した文があるときだけで、
    数字が並んでいるだけの文（「1日につき100円」「0日は拒否、1日は可」）は対にしない。"""
    if not isinstance(variant, str):
        return None
    pairs = {tuple(g for g in m.groups() if g is not None) for m in EXPLICIT_CHANGE.finditer(variant)}
    return next(iter(pairs)) if len(pairs) == 1 else None


def rule_headline(card: Any) -> Raw:
    """3→4 画面目の主役。数字の変化を 72px で出し、その下に変更の文を置く。数字が取れなければ文だけ。"""
    variant = get(card, "variant")
    numbers = change_numbers(variant)
    big = ""
    if numbers:
        before, after = numbers
        big = (f'<p class="rule-numbers" aria-label="{e(t("student_rule_before"))} {e(before)}, '
               f'{e(t("student_rule_after"))} {e(after)}">'
               f'<span class="rule-before">{e(before)}</span><span class="rule-arrow" aria-hidden="true">→</span>'
               f'<span class="rule-after">{e(after)}</span></p>')
    return Raw(f'<div class="rule-headline">{big}<p class="rule-variant">{e(en(variant))}</p></div>')


def change_card(card: Any) -> Raw:
    parts = [str(rule_headline(card)),
             f'<h3><span class="mono">{e(get(card, "card_id") or "")}</span> {e(en(get(card, "title")))}</h3>', "<table>"]
    for key, label_key in (("variant", "change_variant"), ("invariant", "change_invariant")):
        parts.append(f'<tr><th>{e(t(label_key))}</th><td>{e(en(get(card, key)))}</td></tr>')
    parts.append("</table>")
    examples = get(card, "examples") or []
    if isinstance(examples, (list, tuple)) and examples:
        rows = "".join(
            "<tr>" + "".join(f"<td>{e(en(get(ex, k)))}</td>" for k in EXAMPLE_PUBLIC_KEYS) + "</tr>" for ex in examples
        )
        parts.append(f'<h3>{e(t("change_examples"))}</h3><table><tr><th>{e(t("change_col_input"))}</th>'
                     f'<th>{e(t("change_col_before"))}</th><th>{e(t("change_col_after"))}</th></tr>' + rows + "</table>")
    options = get(card, "options")
    if isinstance(options, (list, tuple)) and options:  # L4 は変更票の確定後だけ options を入れる
        recommended = e(t("change_recommended"))
        rows = "".join(
            f'<tr><td class="mono">{e(get(o, "id"))}</td><td>{e(en(get(o, "title")))}</td>'
            f'<td>{recommended if get(o, "recommended") is True else "—"}</td><td>{e(en(get(o, "cost")))}</td></tr>'
            for o in options
        )
        parts.append(f'<h3>{e(t("change_options_head"))}</h3>'
                     f'<table><tr><th>{e(t("change_col_option"))}</th><th>{e(t("change_col_content"))}</th>'
                     f'<th>{e(t("change_col_recommended"))}</th><th>{e(t("change_col_cost"))}</th></tr>' + rows + "</table>")
    return join_raw(parts)


def prediction_form(att: Any, choice_ids: list[str], request_id: str, *, connected: bool) -> Raw:
    """影響予測（M5）。ID ごとに change・keep・none の 1 つを選ぶので、両集合への重複は作れない。"""
    if not connected:
        return not_connected(t("pred_what"))
    if not choice_ids:
        return Raw(hint(t("pred_no_choices")))
    rows = []
    for cid in choice_ids:
        name = f"choice_{cid}"
        rows.append(
            f'<tr><td class="mono">{e(cid)}</td>'
            + "".join(
                f'<td><label><input type="radio" name="{e(name)}" value="{v}"{" checked" if v == "none" else ""}> {e(t(label_key))}</label></td>'
                for v, label_key in (("change", "pred_change"), ("keep", "pred_keep"), ("none", "pred_none"))
            )
            + f'<td><input type="text" name="reason_{e(cid)}" maxlength="{MAX_REASON_CHARS}" aria-label="{e(t("pred_reason_aria", cid=cid))}"></td></tr>'
        )
    return Raw(
        f'<form method="post" action="/ui/attempts/{e(att.attempt_id)}/prediction">'
        f'{hidden("request_id", request_id)}{hidden("revision", att.revision)}'
        f'{hint(t("pred_intro"))}'
        f'<p class="hint"><strong>{e(t("pred_reason_head"))}</strong>{e(t("pred_reason_body", max=MAX_REASON_CHARS))}</p>'
        f'<table><tr><th>ID</th><th colspan="3">{e(t("pred_col_choice"))}</th><th>{e(t("pred_col_reason"))}</th></tr>'
        + "".join(rows) + "</table>"
        f'<p><label><input type="checkbox" name="none_change" value="1"> {e(t("pred_none_change"))}</label> '
        f'<label><input type="checkbox" name="none_keep" value="1"> {e(t("pred_none_keep"))}</label></p>'
        f'<p><label>{e(t("pred_reason_change"))}<br><textarea class="input" name="reason_change" rows="2" maxlength="{MAX_REASON_CHARS}"></textarea></label></p>'
        f'<p><label>{e(t("pred_reason_keep"))}<br><textarea class="input" name="reason_keep" rows="2" maxlength="{MAX_REASON_CHARS}"></textarea></label></p>'
        f'<p>{advance_button(t("pred_submit"))}</p></form>'
    )


def prediction_summary(row: Any) -> Raw:
    change = json.loads(row["change_set_json"])
    keep = json.loads(row["keep_set_json"])
    none = t("pred_empty")
    return Raw(
        '<table>'
        f'<tr><th>{e(t("pred_sum_change"))}</th><td class="mono">{e(", ".join(change) or none)}</td></tr>'
        f'<tr><th>{e(t("pred_sum_keep"))}</th><td class="mono">{e(", ".join(keep) or none)}</td></tr>'
        f'<tr><th>{e(t("pred_sum_submitted"))}</th><td>{e(jst(row["submitted_at_utc"]))}</td></tr>'
        '</table>'
    )
