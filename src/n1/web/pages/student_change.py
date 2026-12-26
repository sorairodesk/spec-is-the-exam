"""学生の変更カードと影響予測（M5）の画面。"""

from __future__ import annotations

import json
import re
from typing import Any, Mapping

from n1.web.render import Raw, escape as e, join_raw
from n1.web.components import button, chip, hidden, hint, not_connected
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


UNIT_IN_TEXT = re.compile(r"\bfrom\s+[\d,.]+\s+([A-Za-z]+)\s+to\s+[\d,.]+", re.IGNORECASE)


def _unit(card: Any) -> str:
    """英語の文から単位（days など）を取る。取れなければ空。"""
    found = UNIT_IN_TEXT.search(en(get(card, "variant")) or "")
    return found.group(1) if found else ""


def rule_headline(card: Any) -> Raw:
    """4 段階目の主役。数字の変化を 72px で出し、その下に短い題か変更の文を置く。数字が取れなければ文だけ。"""
    variant = get(card, "variant")
    numbers = change_numbers(variant)
    if not numbers:
        return Raw(f'<div class="rule-headline"><p class="rule-variant">{e(en(variant))}</p></div>')
    before, after = numbers
    caption = en(get(card, "title")) or en(variant)
    u = _unit(card)
    unit = f'<small class="rule-unit">{e(u)}</small>' if u else ""
    big = (f'<p class="rule-numbers" aria-label="{e(t("student_rule_before"))} {e(before)}, '
           f'{e(t("student_rule_after"))} {e(after)}">'
           f'<span class="rule-before">{e(before)}{unit}</span><span class="rule-arrow" aria-hidden="true">→</span>'
           f'<span class="rule-after">{e(after)}{unit}</span></p>')
    # カード ID は画面に出さない。確かめ用に title 属性（ホバーのときだけ）に残す
    tip = f' title="{e(get(card, "card_id"))}"' if get(card, "card_id") else ""
    return Raw(f'<div class="rule-headline"><div{tip}>{big}</div><p class="rule-variant">{e(caption)}</p></div>')


def _sentences(text: Any) -> str:
    """文ごとの箇条書き。1 文だけなら普通の段落にする。"""
    parts = [p for p in re.split(r"(?<=[.!?])\s+", str(en(text) or "").strip()) if p]
    if len(parts) <= 1:
        return f"<p>{e(parts[0] if parts else '')}</p>"
    return "<ul>" + "".join(f"<li>{e(p)}</li>" for p in parts) + "</ul>"


def change_pair(card: Any) -> Raw:
    """何が変わり、何は変えてはいけないかを並べた 2 枚のカード。"""
    return Raw(
        '<div class="side-by-side rule-pair">'
        f'<section class="card rule-change"><h2>{e(t("change_variant"))}</h2>{_sentences(get(card, "variant"))}</section>'
        f'<section class="card rule-keep"><h2>{e(t("change_invariant"))}</h2>{_sentences(get(card, "invariant"))}</section>'
        '</div>')


def change_examples(card: Any) -> Raw:
    examples = get(card, "examples") or []
    if not (isinstance(examples, (list, tuple)) and examples):
        return Raw("")
    rows = "".join(
        f'<tr><td>{e(en(get(ex, "input")))}</td><td class="rule-before-cell">{e(en(get(ex, "before")))}</td>'
        f'<td class="rule-after-cell">{e(en(get(ex, "after")))}</td></tr>' for ex in examples)
    return Raw(f'<section class="card rule-examples"><h2>{e(t("change_examples"))}</h2><table><tr><th>{e(t("change_col_input"))}</th>'
               f'<th>{e(t("change_col_before"))}</th><th>{e(t("change_col_after"))}</th></tr>{rows}</table></section>')


def change_options(card: Any) -> Raw:
    """変更票の案の表。予測を出したあとだけ値が入り、画面の下で畳んでおく。"""
    options = get(card, "options")
    if not (isinstance(options, (list, tuple)) and options):  # L4 は変更票の確定後だけ options を入れる
        return Raw("")
    recommended = e(t("change_recommended"))
    rows = "".join(
        f'<tr><td class="mono">{e(get(o, "id"))}</td><td>{e(en(get(o, "title")))}</td>'
        f'<td>{recommended if get(o, "recommended") is True else "—"}</td><td>{e(en(get(o, "cost")))}</td></tr>'
        for o in options)
    return Raw(f'<details class="card rule-options"><summary>{e(t("student_rule_options_head"))}</summary>'
               f'<table><tr><th>{e(t("change_col_option"))}</th><th>{e(t("change_col_content"))}</th>'
               f'<th>{e(t("change_col_recommended"))}</th><th>{e(t("change_col_cost"))}</th></tr>{rows}</table></details>')


def change_card(card: Any) -> Raw:
    """変更カードの本体。数字の見出しと 2 枚のカード。次にすることのボタンと例は呼び出し側が続ける。"""
    return join_raw([rule_headline(card), change_pair(card)])


def id_with_text(cid: str, texts: Mapping[str, str] | None, *, own: bool = True, label: str | None = None) -> str:
    """決まりの番号（教員の台帳の番号。採点もこの番号）を主に出す。

    学生が自分で振った Part 1 の仕様に同じ番号の文があれば、出どころを書いて従として添える。
    番号の意味は台帳と学生の仕様で違うことがあるので、同じ意味だとは言わない。
    仕様にない番号には、仕様にないことを書く。仕様が読めなければ番号だけ。
    own は、見ているのが学生本人か（教授の画面では「学生の仕様の」と書く）。
    label は番号の意味を示す公開用の文。あれば番号のすぐ横に出す。
    """
    number = f'<span class="mono rule-ref" data-rule-ref>{e(cid)}</span>'
    if label:
        number += f' <span class="rule-public" data-rule-public>{e(label)}</span>'
    text = (texts or {}).get(cid)
    if not text:
        if not texts or cid in texts:   # 仕様が読めない、または番号はあるが文がない
            return number
        absent = t("rule_absent_own_spec" if own else "rule_absent_student_spec")
        return f'{number} <small class="rule-own"><span class="rule-own-label" data-rule-absent>{e(absent)}</span></small>'
    source = t("rule_from_own_spec" if own else "rule_from_student_spec", cid=cid)
    return (f'{number} <small class="rule-own"><span class="rule-own-label">{e(source)}</span> '
            f'<span class="rule-text" data-rule-text>{e(text)}</span></small>')


def prediction_form(att: Any, choice_ids: list[str], request_id: str, *, connected: bool,
                    texts: Mapping[str, str] | None = None,
                    labels: Mapping[str, str] | None = None) -> Raw:
    """影響予測（M5）。ID ごとに change・keep・none の 1 つを選ぶので、両集合への重複は作れない。"""
    if not connected:
        return not_connected(t("pred_what"))
    if not choice_ids:
        return Raw(hint(t("pred_no_choices")))
    rows = []
    for cid in choice_ids:
        name = f"choice_{cid}"
        rows.append(
            f'<tr><td data-choice-id="{e(cid)}">{id_with_text(cid, texts, label=(labels or {}).get(cid))}</td>'
            + "".join(
                f'<td><label><input type="radio" name="{e(name)}" value="{v}"{" checked" if v == "none" else ""}> {e(t(label_key))}</label></td>'
                for v, label_key in (("change", "pred_change"), ("keep", "pred_keep"), ("none", "pred_none"))
            )
            + f'<td><input type="text" name="reason_{e(cid)}" maxlength="{MAX_REASON_CHARS}" aria-label="{e(t("pred_reason_aria", cid=cid))}"></td></tr>'
        )
    return Raw(
        f'<form id="prediction" method="post" action="/ui/attempts/{e(att.attempt_id)}/prediction">'
        f'{hidden("request_id", request_id)}{hidden("revision", att.revision)}'
        f'{hint(t("pred_intro"))}'
        f'{hint(t("pred_numbers_note"))}'
        f'<p class="hint"><strong>{e(t("pred_reason_head"))}</strong>{e(t("pred_reason_body", max=MAX_REASON_CHARS))}</p>'
        f'<table><tr><th>ID</th><th colspan="3">{e(t("pred_col_choice"))}</th><th>{e(t("pred_col_reason"))}</th></tr>'
        + "".join(rows) + "</table>"
        f'<p><label><input type="checkbox" name="none_change" value="1"> {e(t("pred_none_change"))}</label> '
        f'<label><input type="checkbox" name="none_keep" value="1"> {e(t("pred_none_keep"))}</label></p>'
        f'<p><label>{e(t("pred_reason_change"))}<br><textarea class="input" name="reason_change" rows="2" maxlength="{MAX_REASON_CHARS}"></textarea></label></p>'
        f'<p><label>{e(t("pred_reason_keep"))}<br><textarea class="input" name="reason_keep" rows="2" maxlength="{MAX_REASON_CHARS}"></textarea></label></p>'
        f'<p>{button(t("pred_submit"))}</p></form>'
    )


def _id_list(ids: list[str], texts: Mapping[str, str] | None, own: bool = True) -> str:
    """番号の並び。番号が主で、学生の仕様に同じ番号の文があればそれを従として添える。"""
    if not ids:
        return e(t("pred_empty"))
    if not texts:
        return f'<span class="mono">{e(", ".join(ids))}</span>'
    return '<ul class="rule-id-list">' + "".join(f"<li>{id_with_text(i, texts, own=own)}</li>" for i in ids) + "</ul>"


def prediction_summary(row: Any, texts: Mapping[str, str] | None = None, *, own: bool = True) -> Raw:
    change = json.loads(row["change_set_json"])
    keep = json.loads(row["keep_set_json"])
    return Raw(
        '<table data-prediction-summary>'
        f'<tr><th>{e(t("pred_sum_change"))}</th><td data-pred-change>{_id_list(change, texts, own)}</td></tr>'
        f'<tr><th>{e(t("pred_sum_keep"))}</th><td data-pred-keep>{_id_list(keep, texts, own)}</td></tr>'
        f'<tr><th>{e(t("pred_sum_submitted"))}</th><td>{e(jst(row["submitted_at_utc"]))}</td></tr>'
        '</table>'
    )
