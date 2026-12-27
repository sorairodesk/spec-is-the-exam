"""配点の画面：7 項目の点を変える。保存できるのは公開前で、合計が 100 のときだけ（判定は L5）。"""

from __future__ import annotations

from typing import Any, Mapping

from n1.web.render import Raw, escape as e
from n1.web.components import advance_button, card, chip, hidden, hint
from n1.web.format import jst
from n1.web.pages.prof_review import ITEM_LABELS
from n1.web.strings import t


def _as_int(value: Any) -> int | None:
    """合計の表示用。整数に読めない入力（"--1" など）は数えない。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def points_form(view: dict, exam_version_id: str, *, values: Mapping[str, Any] | None = None,
                exam_label: str | None = None) -> Raw:
    if not view.get("items") or view.get("points") is None:
        return Raw(card(hint(t("prof_points_v1"))))
    editable = bool(view["editable"])
    shown = values if values is not None else view["points"]
    rows = []
    for item in view["items"]:
        label = t(ITEM_LABELS[item])
        value = (f'<input class="input" type="number" min="0" step="1" name="{e(item)}" value="{e(shown.get(item, ""))}"'
                 f' aria-label="{e(label)}">') if editable else f'<span class="points-value">{e(shown.get(item, ""))}</span>'
        rows.append(
            f'<tr><th>{e(label)}</th><td class="{"" if editable else "num "}points-cell">{value}</td>'
            f'<td class="hint">{e(t("prof_points_default"))} {e(view["default"][item])}</td></tr>')
    total = sum(n for n in (_as_int(v) for v in shown.values()) if n is not None)
    rows.append(f'<tr><th>{e(t("prof_points_total"))}</th><td class="num">{e(total)} / 100</td><td></td></tr>')
    notes = hint(t("prof_points_sum_note")) if editable else ""
    saved = ""
    if view.get("saved"):
        saved = hint(t("prof_points_saved", by=view.get("updated_by"), time=jst(view.get("updated_at"))))
    grid = f'<table class="prof-points-grid">{"".join(rows)}</table>'
    if not editable:
        # 公開したあとは変えられない：数字だけを見せ、押せない保存ボタンは出さない
        tags = f'<div class="page-tags">{chip("info", t("prof_points_published"))}{chip("na", t("prof_points_lockedtag"))}</div>'
        intro = f'<p class="page-intro">{e(t("prof_points_view_intro", label=exam_label))}</p>' if exam_label else ""
        return Raw(tags + intro + card(grid + saved, cls="points-card is-locked"))
    button = advance_button(t("prof_points_save"))
    intro = f'<p class="page-intro">{e(t("prof_points_intro", label=exam_label))}</p>' if exam_label else ""
    return Raw(intro + card(
        f'<form method="post" action="/ui/points/{e(exam_version_id)}">{hidden("versions", view["versions"])}'
        f'{grid}{notes}{saved}{button}</form>', cls="points-card"))
