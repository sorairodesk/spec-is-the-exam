"""教授の M9（精読の抜き取り）の画面。"""

from __future__ import annotations

import datetime
from typing import Any

from n1.web.render import Raw, escape as e
from n1.web.components import advance_button, hidden, hint, not_connected
from n1.web.format import JST
from n1.web.ja_en import m9_reason_text
from n1.web.strings import t

M9_CATEGORIES = {"flag": "m9_cat_flag", "sample_pool": "m9_cat_pool", "excluded": "m9_cat_excluded"}
M9_RULES = {
    "initial_sample": "m9_rule_initial",
    "later_bernoulli_initial_rate": "m9_rule_later",
    "no_draw": "m9_rule_none",
}


def _label(table: dict, key: Any) -> str:
    return t(table[key]) if key in table else str(key)


def default_cutoff_jst(now: datetime.datetime | None = None, *, batch_count: int = 0) -> str:
    """M9 バッチの締切の既定値。

    初回（バッチが 0 件）は現在の JST（ミリ秒まで、切り捨て）。L5 は締切が現在以前で、READY の時刻
    （ミリ秒）以後なら受け付けるので、直前に READY になった答えも対象に入る。2 回目以降は直前の
    00:00 JST（L5 が 2 回目以降の締切を 00:00 JST に限るため）。
    """
    now = (now or datetime.datetime.now(datetime.timezone.utc)).astimezone(JST)
    if batch_count:
        cutoff = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return cutoff.strftime("%Y-%m-%dT%H:%M:%S+09:00")
    return now.isoformat(timespec="milliseconds")


def m9_batch_form(exam_version_id: str, request_id: str, batch_count: int, default_cutoff: str, *, connected: bool,
                  back: str = "") -> Raw:
    """M9 バッチを走らせるフォーム。revision はバッチの数（L5 の If-Match と同じ）。back は戻り先の Attempt。"""
    if not connected:
        return not_connected(t("m9_what"))
    later = hint(t("m9_later_hint")) if batch_count else ""
    return Raw(
        f'<form method="post" action="/ui/exam_versions/{e(exam_version_id)}/m9/batches">'
        f'{hidden("request_id", request_id)}{hidden("revision", batch_count)}'
        + (hidden("back", back) if back else "")
        + hint(t("m9_intro"))
        + later
        + f'<label>{e(t("m9_cutoff"))}<input class="input" type="text" name="cutoff_jst" value="{e(default_cutoff)}" size="28"></label> '
        f'{advance_button(t("m9_run"))}</form>'
    )


def m9_classification(cls: Any) -> Raw:
    if not isinstance(cls, dict):
        return Raw(hint(t("m9_not_in_batch")))
    selected = t("m9_selected") if cls.get("selected") else t("m9_not_selected")
    if cls.get("category") == "flag":
        selected = t("m9_read_all")
    elif cls.get("category") == "excluded":
        selected = "—"
    return Raw(
        '<table>'
        f'<tr><th>{e(t("m9_col_category"))}</th><td>{e(_label(M9_CATEGORIES, cls.get("category")))}</td></tr>'
        f'<tr><th>{e(t("m9_col_reason"))}</th><td>{e(m9_reason_text(cls.get("reason")) or "—")}</td></tr>'
        f'<tr><th>{e(t("m9_col_draw"))}</th><td>{e(selected)}</td></tr>'
        f'<tr><th>{e(t("m9_col_cutoff"))}</th><td class="mono">{e(cls.get("cutoff_jst"))}</td></tr>'
        f'<tr><th>{e(t("m9_col_batch"))}</th><td class="mono">{e(cls.get("batch_id"))}</td></tr>'
        '</table>'
    )


def m9_batches(batches: list[Any]) -> Raw:
    if not batches:
        return Raw(hint(t("m9_no_batches")))
    rows = []
    for b in batches:
        pop = b.get("population") or {}
        selected = b.get("selected") or []
        rows.append(
            f'<tr><td class="mono">{e(b.get("cutoff_jst"))}</td>'
            f'<td>{e(_label(M9_RULES, pop.get("rule")))}</td>'
            f'<td>{len(pop.get("flag") or [])}</td><td>{len(pop.get("pool") or [])}</td>'
            f'<td>{len(pop.get("excluded") or [])}</td><td>{e(pop.get("k"))}</td>'
            f'<td class="mono">{e(", ".join(str(s) for s in selected) or "—")}</td></tr>'
        )
    return Raw(
        f'<table><tr><th>{e(t("m9_th_cutoff"))}</th><th>{e(t("m9_th_draw"))}</th><th>{e(t("m9_cat_flag"))}</th>'
        f'<th>{e(t("m9_cat_pool"))}</th><th>{e(t("m9_cat_excluded"))}</th>'
        f'<th>{e(t("m9_th_k"))}</th><th>{e(t("m9_th_selected"))}</th></tr>' + "".join(rows) + "</table>"
    )
