"""教授だけに見せる閲覧・読了の記録、D2（経過）、D3（維持）の部品。学生の画面には使わない。

どれも点・M8・M9 の分類に使わない参考の値。値がなければ N/A と書く（0 で埋めない）。
"""

from __future__ import annotations

from typing import Any

from n1.api.render import escape as e
from n1.web.components import advance_button, card, hidden, hint, kv_table, panel, status_badge, text_input
from n1.web.pages.prof_m8 import SOURCES
from n1.web.strings import t


def duration_text(seconds: Any) -> str:
    """秒数を「1 d 2 h」「3 h 05 min」「12 min」のように短く書く。欠けていれば N/A。"""
    if not isinstance(seconds, int) or isinstance(seconds, bool) or seconds < 0:
        return t("readings_none")
    minutes = seconds // 60
    days, rest = divmod(minutes, 1440)
    hours, mins = divmod(rest, 60)
    if days:
        return f"{days} d {hours} h"
    if hours:
        return f"{hours} h {mins:02d} min"
    return f"{mins} min"


def d3_text(d3: Any) -> str:
    if not isinstance(d3, dict) or not d3.get("denominator"):
        return t("readings_none")
    return f'{d3["numerator"]}/{d3["denominator"]}'


COMPARE_NAMES = {
    "achieved": "readings_cmp_achieved", "already_satisfied": "readings_cmp_already_satisfied",
    "not_achieved": "readings_cmp_not_achieved", "kept": "readings_cmp_kept",
    "new_regression": "readings_cmp_new_regression", "fixed_existing": "readings_cmp_fixed_existing",
    "inherited_defect": "readings_cmp_inherited_defect", "undetermined": "readings_cmp_undetermined",
}
COMPARE_SUITES = {"f2p": "readings_cmp_f2p", "p2p": "readings_cmp_p2p"}


def compare_rows(maintenance: Any) -> list[tuple[str, str]]:
    """F2P・P2P の結果名ごとの件数（0 件の結果名は省く）。

    片方だけ比較できないときは、その区分を N/A と書く。両方できなければ N/A の1行。"""
    if not isinstance(maintenance, dict) or not any(isinstance(maintenance.get(k), dict) for k in ("f2p", "p2p")):
        return [(t("readings_cmp_label"), e(t("readings_none")))]
    rows = []
    for key, suite_key in COMPARE_SUITES.items():
        counts = maintenance.get(key)
        if not isinstance(counts, dict):
            rows.append((t(suite_key), e(t("readings_none"))))
            continue
        for name, name_key in COMPARE_NAMES.items():
            n = counts.get(name)
            if isinstance(n, int) and not isinstance(n, bool) and n > 0:
                rows.append((f"{t(suite_key)}: {t(name_key)}", e(str(n))))
    return rows or [(t("readings_cmp_label"), e(t("readings_none")))]


def _minutes_form(att: Any, kind: str, label: str, request_id: str, current: Any) -> str:
    shown = "" if current is None else str(current)
    mine = hint(t("readings_mine", n=current)) if current is not None else ""
    return (f'<form method="post" action="/ui/roster/{e(att.attempt_id)}/reading">'
            f'{hidden("request_id", request_id + "-" + kind)}{hidden("kind", kind)}'
            f'<label>{e(label)} '
            f'{text_input("minutes", value=shown, size=5, kind="number", aria_label=t("readings_minutes"))}'
            f'</label> {advance_button(t("readings_save"))}{mine}</form>')


def reading_section(att: Any, state: dict | None, timing: dict | None, d3: Any, request_id: str, *,
                    professor_id: str, readable: bool, maintenance: Any = None) -> str:
    """1 人分の画面の記録欄。state が None なら閲覧・読了の欄だけ出さず、D2・D3 は出す。

    maintenance は P1・P2 の比較の結果名ごとの件数（grade の machine.maintenance）。"""
    timing = timing or {}
    d2_rows = [
        (t("readings_d2_release"), e(duration_text(timing.get("release_to_first_view_seconds")))),
        (t("readings_d2_revision"), e(duration_text(timing.get("first_view_to_revision_seconds")))),
    ]
    marks = " ".join(str(status_badge("warn", t(key)))
                     for flag, key in (("extended", "readings_d2_extended"), ("disrupted", "readings_d2_disrupted"))
                     if timing.get(flag))
    body = [hint(t("readings_not_graded")),
            f'<h3>{e(t("readings_d2_head"))} {marks}</h3>', hint(t("readings_d2_note")), str(kv_table(d2_rows)),
            f'<h3>{e(t("readings_d3_head"))}</h3>',
            str(kv_table([(t("readings_d3_label"), e(d3_text(d3)))] + compare_rows(maintenance)))]
    if state is not None:
        views = state["views"]
        viewed = t("readings_viewed_n", n=len(views)) if views else t("readings_viewed_none")
        reads = len(state["read_by"])
        read_text = t("readings_read_yes", n=reads) if reads else t("readings_read_no")
        body.append(str(kv_table([(t("readings_viewed"), e(viewed)), (t("readings_read"), e(read_text))])))
        if professor_id in state["read_by"]:
            body.append(hint(t("readings_mark_done")))
        elif readable:
            body.append(f'<form method="post" action="/ui/roster/{e(att.attempt_id)}/reading">'
                        f'{hidden("request_id", request_id + "-read")}{hidden("kind", "read")}'
                        f'{advance_button(t("readings_mark"))}</form>')
        else:
            body.append(advance_button(t("readings_mark"), disabled=True) + hint(t("readings_mark_wait")))
        body.append(_minutes_form(att, "prep", t("readings_prep"), request_id,
                                  state["prep_minutes"].get(professor_id)))
        body.append(_minutes_form(att, "oral", t("readings_oral"), request_id,
                                  state["oral_minutes"].get(professor_id)))
    return panel(t("readings_head"), "".join(body))


def _valid_text(m8_summary: Any) -> str:
    """有効母数：M8 の集計の part-change delta の n を source ごとに並べる。"""
    if not isinstance(m8_summary, dict):
        return t("readings_none")
    sources = m8_summary.get("sources") or {}
    parts = []
    for source, key in SOURCES:
        n = int(((sources.get(source) or {}).get("delta") or {}).get("n") or 0)
        parts.append(f"{t(key)} {n}")
    return ", ".join(parts)


def summary_section(summary: dict | None, exam_version_id: str, m8_summary: Any = None) -> str:
    if not isinstance(summary, dict):
        return ""
    pool = f'{summary["sample_pool"]} ({t("readings_sum_selected")}: {summary["sample_selected"]})'

    def minutes(total: int, n: int) -> str:
        return t("readings_sum_over", minutes=total, n=n)

    rows = [
        (t("readings_sum_attempts"), e(summary["attempts"])),
        (t("readings_sum_flag"), e(summary["flag"])),
        (t("readings_sum_pool"), e(pool)),
        (t("readings_sum_excluded"), e(summary["excluded"])),
        (t("readings_sum_unclassified"), e(summary["unclassified"])),
        (t("readings_sum_valid"), e(_valid_text(m8_summary))),
        (t("readings_sum_viewed"), e(summary["unique_viewed"])),
        (t("readings_sum_read"), e(summary["read"])),
        (t("readings_sum_prep"), e(minutes(summary["prep_minutes_total"], summary["prep_attempts"]))),
        (t("readings_sum_oral"), e(minutes(summary["oral_minutes_total"], summary["oral_attempts"]))),
    ]
    exam = f'<p class="hint">{e(t("m8_summary_exam", exam=exam_version_id))}</p>'
    return card(f'<h2>{e(t("readings_summary_head"))}</h2>{exam}{kv_table(rows)}', cls="readings-card")
