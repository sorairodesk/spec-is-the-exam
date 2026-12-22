"""学生の仕様の画面：初稿、5 欄の編集、形式ゲート、コード生成の結果。"""

from __future__ import annotations

import json
from typing import Any

from n1.api.render import Raw, escape as e, join_raw
from n1.web.components import (
    advance_button, button, field_label, hidden, hint, not_connected, status_badge, table, textarea,
)
from n1.web.format import jst, short, text_of
from n1.web.services import NOT_CONNECTED, get
from n1.web.strings import t

# 5 欄（interfaces §2）と、欄の中に出す表。(鍵, 欄の文言の鍵, [(表の鍵, 表の文言の鍵)])
SPEC_FIELDS = [
    ("purpose", "spec_field_purpose", []),
    ("io", "spec_field_io", [("io_defs", "spec_table_io_defs")]),
    ("classes", "spec_field_classes", [("classes_def", "spec_table_classes_def"), ("terms", "spec_table_terms")]),
    ("acceptance", "spec_field_acceptance", [("requirements", "spec_table_requirements"),
                                             ("acceptance_criteria", "spec_table_acceptance_criteria"),
                                             ("trace", "spec_table_trace")]),
    ("tradeoffs", "spec_field_tradeoffs", [("out_of_scope", "spec_table_out_of_scope"),
                                           ("tradeoff_items", "spec_table_tradeoff_items")]),
]
SPEC_KEYS = [key for key, _, _ in SPEC_FIELDS]
SPEC_TABLES = [name for _, _, tables in SPEC_FIELDS for name, _ in tables]

GATE_STATUS = {
    "pass": ("○", "gate_pass", "ok"),
    "flag": ("△", "gate_flag", "warn"),
    "missing": ("×", "gate_missing", "bad"),
    "na": ("－", "gate_na", "na"),
}


def _spec_text(spec: dict | None, key: str) -> str:
    fields = (spec or {}).get("fields") or {}
    value = fields.get(key, "")
    return value if isinstance(value, str) else ""


def _table_text(spec: dict | None, key: str) -> str:
    value = (spec or {}).get(key)
    if not value:
        return ""
    return json.dumps(value, ensure_ascii=False, indent=1)


def draft_form(att: Any, request_id: str, spec: dict | None = None) -> Raw:
    """DRAFT0（初稿）。5 欄だけ。粗い初稿でよい（設計 §3.2・M2）。"""
    parts = [
        f'<form method="post" action="/ui/attempts/{e(att.attempt_id)}/draft">',
        hidden("request_id", request_id),
        hidden("revision", att.revision),
        hint(t("spec_draft_hint")),
    ]
    for key, label_key, _ in SPEC_FIELDS:
        parts.append(field_label(t(label_key), f"f-{key}"))
        parts.append(textarea(key, value=_spec_text(spec, key), rows=4, field_id=f"f-{key}"))
    parts.append(f'<p>{advance_button(t("spec_draft_save"))}</p></form>')
    return join_raw(parts)


def spec_editor(att: Any, spec: dict | None, request_id: str, *, gate_connected: bool, save_connected: bool,
                generate_connected: bool) -> Raw:
    """5 欄＋欄の中の表（JSON）。形式ゲート・保存・生成はそれぞれのボタンで送る。"""
    aid = e(att.attempt_id)
    parts = [
        f'<form method="post" action="/ui/attempts/{aid}/gate">',
        hidden("request_id", request_id),
        hidden("revision", att.revision),
        hint(t("spec_editor_hint")),
    ]
    for key, label_key, tables in SPEC_FIELDS:
        label = t(label_key)
        parts.append(field_label(label, f"s-{key}"))
        parts.append(textarea(key, value=_spec_text(spec, key), rows=4, field_id=f"s-{key}"))
        for tkey, tlabel_key in tables:
            parts.append(field_label(f"{label}: {t(tlabel_key)}", f"s-{tkey}", f" <code>{e(tkey)}</code>"))
            parts.append(textarea(tkey, value=_table_text(spec, tkey), rows=3, field_id=f"s-{tkey}"))
    revision = (spec or {}).get("revision") or {}
    parts.append(field_label(t("spec_revision_note"), "s-note"))
    parts.append(textarea("revision_note", value=revision.get("note", "") if isinstance(revision, dict) else "",
                          rows=2, field_id="s-note"))
    parts.append(hidden("parent_spec_sha", revision.get("parent_spec_sha") or "" if isinstance(revision, dict) else ""))
    buttons = []
    buttons.append(button(t("spec_run_gate")) if gate_connected
                   else f'<span class="not-connected">{e(t("spec_gate_what"))}: {e(NOT_CONNECTED)}</span>')
    buttons.append(button(t("spec_save"), formaction=f"/ui/attempts/{aid}/spec") if save_connected
                   else f'<span class="not-connected">{e(t("spec_save_what"))}: {e(NOT_CONNECTED)}</span>')
    buttons.append(button(t("spec_generate"), formaction=f"/ui/attempts/{aid}/generate") if generate_connected
                   else f'<span class="not-connected">{e(t("spec_generate_what"))}: {e(NOT_CONNECTED)}</span>')
    parts.append("<p>" + " ".join(buttons) + "</p></form>")
    return join_raw(parts)


def _locations(locs: Any) -> str:
    if not isinstance(locs, (list, tuple)):
        return ""
    out = []
    for loc in locs:
        path, start, end = get(loc, "path"), get(loc, "start"), get(loc, "end")
        out.append(f'<code>{e(path)}</code> [{e(start)}–{e(end)}]')
    return "<br>".join(out)


def gate_panel(result: Any, *, heading: str, for_professor: bool) -> Raw:
    """M7 の表示：規則 ID・状態・位置・根拠・改善例・規則版。総合評点は出さない。"""
    rules = get(result, "rules") or []
    rows = []
    for rule in rules:
        status = str(get(rule, "status") or "")
        icon, label_key, kind = GATE_STATUS.get(status, ("?", "", "na"))
        label = t(label_key) if label_key else status
        rows.append([e(get(rule, "rule_id")), status_badge(kind, f"{icon} {label}"), _locations(get(rule, "locations")),
                     e(text_of(get(rule, "evidence"))), e(text_of(get(rule, "suggestion")))])
    parts = [
        f'<h3>{e(heading)}</h3>',
        f'<p><strong>{e(t("gate_not_a_grade_head"))}</strong> {e(t("gate_not_a_grade_body"))}</p>',
        f'<p class="hint">{e(t("gate_versions"))} <code>{e(get(result, "ruleset_version"))}</code> / '
        f'{e(t("gate_dictionary"))} <code>{e(get(result, "dictionary_version"))}</code></p>',
    ]
    if for_professor:
        rate = get(result, "format_rate")
        if rate:
            parts.append(hint(t("gate_format_rate", num=get(rate, "num"), den=get(rate, "den"))))
    parts.append(str(table([t("gate_col_rule"), t("gate_col_status"), t("gate_col_location"), t("gate_col_evidence"),
                            t("gate_col_suggestion")], rows, mono_cols=(0,))))
    return join_raw(parts)


def replay_label(is_replay: Any) -> str:
    if is_replay in (True, 1):
        return f'<span class="replay">⟲ {e(t("gen_replay"))}</span>'
    return e(t("gen_fresh"))


ARTIFACT_META_ROWS = (("phase", "gen_meta_phase"), ("spec_sha", "gen_meta_spec_sha"), ("artifact_id", "gen_meta_artifact_id"))


def _artifact_block(artifact: Any, heading: str) -> str:
    files = get(artifact, "files")
    names = sorted(files) if isinstance(files, dict) else []
    meta = get(artifact, "meta")
    meta = meta if isinstance(meta, dict) else {}
    meta_rows = "".join(
        f'<tr><th>{e(t(label_key))}</th><td class="mono">{e(meta[key])}</td></tr>'
        for key, label_key in ARTIFACT_META_ROWS if meta.get(key) is not None
    )
    resent = hint(t("gen_resent")) if meta.get("replayed") is True else ""
    return (
        f'<h3>{e(heading)}</h3>'
        f'<p>{replay_label(get(artifact, "is_replay"))}</p>'
        + resent +
        '<table>'
        f'<tr><th>{e(t("gen_provider"))}</th><td>{e(get(artifact, "provider"))}</td></tr>'
        f'<tr><th>{e(t("gen_artifact_sha"))}</th><td class="mono">{e(get(artifact, "artifact_sha"))}</td></tr>'
        f'<tr><th>{e(t("gen_files"))}</th><td>{e(", ".join(names)) if names else "—"}</td></tr>'
        + meta_rows +
        '</table>'
    )


def generation_panel(*, artifacts: list[Any], generated: Any, connected: bool, allowed: bool) -> Raw:
    """生成結果は保存済み生成物の再生であることを必ず表示する（設計 §8 G6、layers §0 D1）。"""
    parts = [hint(t("gen_replay_note"))]
    if not allowed:
        parts.append(hint(t("gen_not_allowed")))
    elif not connected:
        parts.append(str(not_connected(t("gen_what"))))
    if generated is not None:
        parts.append(_artifact_block(generated, t("gen_this_result")))
    if artifacts:
        rows = [[e(a["provider"]), e(short(a["artifact_sha"])), replay_label(a["is_replay"]), e(jst(a["created_at_utc"]))]
                for a in artifacts]
        parts.append(f'<h3>{e(t("gen_recorded"))}</h3>' + str(table(
            [t("gen_provider"), t("gen_col_sha"), t("gen_col_mode"), t("gen_col_time")], rows, mono_cols=(1,))))
    return join_raw(parts)
