"""教授の画面に出す M8（2つの診断の値）と、source 別の参考集計。

どちらも参考であって点にならない。学生の画面はこのモジュールを使わない。
L5 が返す値は日本語の状態名と理由を含むため、ここで英語の表示に置き換える。
値は Fraction のままの {num, den, display} で届き、display をそのまま出す。
"""

from __future__ import annotations

from typing import Any

from n1.web.render import escape as e
from n1.web.components import card, hint, panel
from n1.web.strings import t

# L5 の status（日本語の値）→ 文言の鍵。知らない値は「フラグなし」にせず、そのまま出さずに汎用の鍵で示す。
STATUS_KEYS = {"要確認": "m8_status_flag", "伸びを確認": "m8_status_growth", "該当なし": "m8_status_ok"}
METRICS = (("format_gap", "m8_format_gap"), ("delta", "m8_delta"))
SOURCES = (("student_revision", "m8_source_student_revision"), ("reference", "m8_source_reference"))
REASON_KEYS = {"p2_contract_fail": "m8_reason_p2_contract_fail", "ast_unmatched": "m8_reason_ast_unmatched",
               "witness_fail": "m8_reason_witness_fail"}
# N/A の理由（L5 の m8.metrics の文言の先頭）→ 文言の鍵
NA_PREFIXES = (
    ("P1 凍結時の形式率を観測できない", "m8_na_no_format_rate"),
    ("P2 変異の点が未判定", "m8_na_quick_pending"),
    ("Quick check の配点が 0", "m8_na_quick_zero"),
    ("部別得点が未確定", "m8_na_parts_pending"),
    ("P1 か P2 の配点が 0", "m8_na_parts_zero"),
)


def _status_text(status: Any) -> str:
    return t(STATUS_KEYS.get(status, "m8_status_ok")) if status in STATUS_KEYS else ""


def na_text(reason: Any) -> str:
    text = str(reason or "")
    for prefix, key in NA_PREFIXES:
        if text.startswith(prefix):
            return t(key)
    return t("m8_na_other")


def _value_cell(metric: Any, *, reference: bool, fallback_reason: Any = None) -> str:
    """値（または N/A）の欄。参照ペアのときは [reference] を付け、理由の英語の説明と内部の値を続ける。"""
    metric = metric if isinstance(metric, dict) else {}
    tag = f' <span class="m8-tag">{e(t("m8_reference_tag"))}</span>' if reference else ""
    lines = reason_lines(fallback_reason) if reference else []
    reason = f'<div class="m8-reason hint">{"<br>".join(lines)}</div>' if lines else ""
    if "value" not in metric:
        return (f'<strong>{e(t("m8_na"))}</strong>{tag} <span class="hint">{e(na_text(metric.get("na")))}</span>'
                + reason)
    value = metric["value"]
    shown = f'<strong>{e(value.get("display"))}</strong> {e(t("m8_unit"))}'
    status = _status_text(metric.get("status"))
    flag = metric.get("status") == "要確認"
    badge = f' <span class="{"check-mark" if flag else "hint"}">{e(status)}</span>' if status else ""
    return shown + tag + badge + reason


def reason_lines(fallback_reason: Any) -> list[str]:
    """fallback_reason（複数なら「、」でつながる）を、英語の説明と内部の値を並べた行にする。"""
    lines = []
    for raw in str(fallback_reason or "").split("、"):
        if not raw:
            continue
        key = REASON_KEYS.get(raw, "m8_reason_other")
        lines.append(f'{e(t(key))} <span class="mono">{e(raw)}</span>')
    return lines


def _sha(value: Any) -> str:
    return f'<span class="mono">{e(value)}</span>' if value else e(t("m8_sha_none"))


def _evidence_rows(evidence: dict | None) -> list[tuple[str, str]]:
    evidence = evidence or {}
    p2 = evidence.get("p2") or {}
    rows = [(t("m8_sha_p2_spec"), _sha(p2.get("spec_sha"))), (t("m8_sha_p2_code"), _sha(p2.get("code_sha"))),
            (t("m8_sha_p2_tests"), _sha(p2.get("student_test_sha")))]
    original = evidence.get("original")
    if original:
        shown = "<br>".join(f'{e(name)} <span class="mono">{e(sha)}</span>' for name, sha in original)
    else:
        shown = e(t("m8_sha_none"))
    rows.append((t("m8_sha_original"), shown))
    return rows


def m8_section(m8: dict | None, evidence: dict | None) -> str:
    """1人分の画面の診断の枠。m8 が None（READY 前）なら、まだないと分かる短い表示だけを出す。"""
    if not isinstance(m8, dict):
        body = "".join(f"<tr><th>{e(t(key))}</th><td>{e(t('m8_na'))}</td></tr>" for _, key in METRICS)
        return panel(t("m8_head"), hint(t("m8_not_yet")) + f"<table>{body}</table>")
    reference = m8.get("source") == "reference"
    reason = m8.get("fallback_reason")
    rows = [(t(label), _value_cell(m8.get(metric), reference=reference, fallback_reason=reason))
            for metric, label in METRICS]
    source_key = dict(SOURCES).get(m8.get("source"))
    source = e(t(source_key)) if source_key else e(t("m8_na"))
    rows.append((t("m8_source_label"), source))
    rows += _evidence_rows(evidence)
    table = "".join(f"<tr><th>{e(k)}</th><td>{v}</td></tr>" for k, v in rows)
    return panel(t("m8_head"), f'<table class="m8-table">{table}</table>')


def fold(heading: str, exam_label: str | None, body: str, cls: str) -> str:
    """一覧の下に畳んでおく補助の集計。見出しは閉じていても見え、試験は題名と版の番号で示す。"""
    label = f' <span class="hint">{e(exam_label)}</span>' if exam_label else ""
    return f'<details class="card fold {e(cls)}"><summary><span class="fold-title">{e(heading)}</span>{label}</summary>{body}</details>'


def summary_section(summary: dict | None, exam_label: str | None = None) -> str:
    """一覧の参考集計。source を混ぜた値と順位は出さない。n が 0 の中央値は「—」。

    exam_version_id があれば、どの試験版の集計かを見出しに添える（版をまたいで混ぜない）。
    """
    if not isinstance(summary, dict):
        return ""
    sources = summary.get("sources") or {}
    rows = []
    for source, source_key in SOURCES:
        entry = sources.get(source) or {}
        for metric, metric_key in METRICS:
            stat = entry.get(metric) or {}
            n = int(stat.get("n") or 0)
            median = stat.get("median")
            number = str(median.get("display")) if n and isinstance(median, dict) else t("m8_summary_none")
            shown = f"{number} {t('m8_unit')}" if number != t("m8_summary_none") else number
            rows.append(
                f'<tr class="m8-row" data-source="{e(source)}" data-metric="{e(metric)}" data-n="{n}"'
                f' data-median="{e(number)}"><td>{e(t(source_key))}</td><td>{e(t(metric_key))}</td>'
                f'<td class="num">{n}</td><td class="num">{e(shown)}</td></tr>')
    heads = "".join(f"<th>{e(t(k))}</th>" for k in
                    ("m8_summary_source", "m8_summary_metric", "m8_summary_n", "m8_summary_median"))
    return fold(t("m8_summary_head"), exam_label, f'<table class="m8-summary"><tr>{heads}</tr>{"".join(rows)}</table>',
                "m8-card")
