"""Attempt の一覧・概要・保存した版・実行の記録（学生と教授で共通）。"""

from __future__ import annotations

import json
from typing import Any, Iterable, Mapping

from n1.web.render import Raw, escape as e
from n1.web.components import card, chip, kv_table, readable, link_button, link_table, state_steps, table
from n1.web import spec_compare
from n1.web.pages import common_stages
from n1.web.pages.student_progress import completed_stages
from n1.web.format import jst, pretty_json, short, state_label
from n1.web.strings import t

FINAL = "FINAL"

# ---------------------------------------------------------------- 一覧


def attempt_rows(rows: Iterable[Any], *, show_student: bool) -> Raw:
    headers = [t("attempts_col_attempt")] + ([t("attempts_col_student")] if show_student else []) + [
        t("attempts_col_state"), t("attempts_col_revision"), t("attempts_col_deadline")]
    body = []
    for r in rows:
        cells = [f'<span class="mono">{e(r["attempt_id"])}</span>']
        if show_student:
            cells.append(e(r["student_name"]))
        cells += [e(state_label(r["state"])), e(r["revision"]), e(jst(r["deadline_utc"]))]
        body.append((f'/ui/attempts/{r["attempt_id"]}', cells, False))
    if not body:
        return Raw(f"<p>{e(t('attempts_none'))}</p>")
    return link_table(headers, body)


def _sentence_case(text: str) -> str:
    return text[:1].upper() + text[1:]


def _home_task(state: str) -> str:
    stage = common_stages.entry_stage(state) if state != FINAL else None
    return t("student_home_task", name=common_stages.stage_name(stage)) if stage else t("student_steps_all_done")


def student_attempts(rows: Iterable[Any], done: Mapping[str, Iterable[int]] | None = None) -> Raw:
    """学生の一覧。done は {attempt_id: 終わった段階}（api 側が実データから集める）。なければ状態だけで決める。内部の ID は出さず、状態・期限・次へ進むボタンだけを 1 枚のカードに置く。"""
    rows = list(rows)
    if not rows:
        return Raw(common_stages.lead(t("student_home_none_lead")) + card(f"<p>{e(t('attempts_none'))}</p>"))
    all_final = all(r["state"] == FINAL for r in rows)
    out = [common_stages.lead(t("student_home_lead_final" if all_final else "student_home_lead"))]
    for r in rows:
        stage = common_stages.entry_stage(r["state"]) if r["state"] != FINAL else None
        main = (f'<a class="btn btn-advance" href="{e(common_stages.stage_url(r["attempt_id"], stage))}">'
                f'{e(t("stage_continue", name=common_stages.stage_name(stage)))}</a>') if stage else ""
        side = f'<a class="side-link" href="/ui/attempts/{e(r["attempt_id"])}">{e(t("student_back_attempt"))}</a>'
        kind = {"ORAL_PENDING": "warn", "READY": "ok", "FINAL": "ok"}.get(r["state"], "info")
        out.append(card(
            f'<p class="home-attempt">{chip(kind, _sentence_case(state_label(r["state"])))} '
            f'<span class="hint">{e(t("student_home_due", when=jst(r["deadline_utc"])))}</span></p>'
            f'{step_list(r["state"], (done or {}).get(r["attempt_id"]))}'
            f'<p class="home-task">{e(_home_task(r["state"]))}</p>'
            f'<p class="stage-next">{main}{side}</p>', cls="home-card"))
    return Raw("".join(out))


# ---------------------------------------------------------------- 学生の入口（今の状態に合う段階へ）


def stage_entry(attempt_id: str, state: str) -> Raw:
    """学生が次に進む段階への入口。状態に合う段階がないとき、試験が終わったあとは空。"""
    stage = common_stages.entry_stage(state) if state != FINAL else None
    if stage is None:
        return Raw("")
    label = t("student_next_stage", name=common_stages.stage_name(stage))
    href = common_stages.stage_url(attempt_id, stage)
    return Raw(f'<p class="stage-entry"><a class="btn btn-advance" href="{e(href)}">{e(label)}</a></p>')


# ---------------------------------------------------------------- 概要


def attempt_summary(att: Any, *, viewer_role: str, done: Iterable[int] | None = None) -> Raw:
    if viewer_role != "professor":
        return _student_summary(att, done)
    viewer = t("attempts_viewer_professor")
    return Raw(
        '<section class="panel card">'
        f'{state_steps(att.state.value)}'
        + str(kv_table([
            (t("attempts_col_state"), e(state_label(att.state.value))),
            (t("attempts_revision_long"), e(att.revision)),
            (t("attempts_col_deadline"), e(jst(att.deadline_utc))),
            (t("attempts_viewer"), e(viewer)),
        ]))
        + '</section>'
    )


def step_list(state: str, done: Iterable[int] | None = None) -> str:
    """学生向けの 8 つの段階。終わった段階だけ緑のチェック、今の段階に印を付ける。"""
    finished = set(done if done is not None else completed_stages(state))
    current = common_stages.entry_stage(state) if state != FINAL else None
    items = []
    for n in range(1, 9):
        name = e(common_stages.stage_name(n))
        if n in finished:
            items.append(f'<li class="done">&#10003; {name}</li>')
        elif n == current:
            items.append(f'<li class="current" aria-current="step">{name} {e(t("state_current"))}</li>')
        else:
            items.append(f"<li>{name}</li>")
    return f'<ol class="steps" aria-label="{e(t("student_steps_label"))}">' + "".join(items) + "</ol>"


def _student_summary(att: Any, done: Iterable[int] | None) -> Raw:
    state = att.state.value
    stage = common_stages.entry_stage(state) if state != FINAL else None
    current = common_stages.stage_name(stage) if stage else t("student_steps_all_done")
    history = (f'<details class="attempt-history"><summary>{e(t("student_history"))}</summary>'
               f'{state_steps(state)}'
               + str(kv_table([(t("attempts_col_state"), e(state_label(state))),
                               (t("attempts_revision_long"), e(att.revision))]))
               + '</details>')
    return Raw(
        '<section class="panel card">'
        f'{step_list(state, done)}'
        + str(kv_table([(t("student_current_step"), e(current)),
                        (t("attempts_col_deadline"), e(jst(att.deadline_utc)))]))
        + history + '</section>'
    )


PHASE_LABEL_KEYS = {"DRAFT0": "phase_draft0", "P1": "phase_p1", "P2": "phase_p2"}


def phase_label(phase: str | None) -> str:
    """版の内部名（DRAFT0・P1・P2）を、読んで分かる英語にする。保存する値は変えない。"""
    key = PHASE_LABEL_KEYS.get(phase or "")
    return t(key) if key else (phase or "—")


def snapshots_table(snaps: list[Any]) -> Raw:
    """保存した版の一覧。版の名前と受け取った時刻だけを表に出し、SHA と内部の ID は折りたたみの中に置く。"""
    if not snaps:
        return Raw(f"<p>{e(t('attempts_no_snapshots'))}</p>")
    rows = [[e(phase_label(s["phase"])), e(jst(s["created_at_utc"]))] for s in snaps]
    main = table([t("attempts_snap_phase"), t("attempts_snap_received")], rows)
    tech = table(
        [t("attempts_snap_phase"), t("attempts_snap_id"), t("attempts_snap_spec"), t("attempts_snap_code"),
         t("attempts_snap_test")],
        [[e(phase_label(s["phase"])), e(s["snapshot_id"]), e(short(s["spec_sha"])), e(short(s["code_sha"])),
          e(short(s["student_test_sha"]))] for s in snaps], mono_cols=(1, 2, 3, 4))
    return Raw(str(main) + f'<details data-snapshot-tech><summary>{e(t("attempts_snap_tech"))}</summary>{tech}</details>')


# ---------------------------------------------------------------- 仕様の版の比較

def _marked(parts: Iterable[tuple[str, bool]], tag: str) -> str:
    """変わった箇所を <del>・<ins> で囲む（色だけに頼らず、取り消し線と下線で示す）。"""
    return "".join(f"<{tag}>{e(text)}</{tag}>" if changed else e(text) for text, changed in parts)


def _field_value(field: str, value: str) -> str:
    if field == "stability":
        try:
            return t(f"spec_stability_{value}")
        except KeyError:
            return value
    return value or "—"


LARGE_PAIR_MAX = 80  # 前と後を合わせた文字数。これより長い対は大きい字にせず、前後の文を読める大きさで出す


def _is_long_pair(seg: Any) -> bool:
    return seg.kind == spec_compare.REPLACE and len(seg.before) + len(seg.after) > LARGE_PAIR_MAX


def _segment_html(seg: Any) -> str:
    if seg.kind == spec_compare.REPLACE:
        return (f'<p class="vc-pair" data-vc-pair><span class="vc-before" data-vc-before><del>{e(seg.before)}</del></span>'
                f'<span class="vc-arrow" aria-hidden="true">&rarr;</span>'
                f'<span class="vc-after" data-vc-after><ins>{e(seg.after)}</ins></span></p>')
    if seg.kind == spec_compare.INSERT:
        return (f'<p class="vc-note" data-vc-added><span class="vc-tag">+ {e(t("vc_seg_added"))}</span> '
                f'<ins>{e(seg.after)}</ins></p>')
    if seg.kind == spec_compare.DELETE:
        return (f'<p class="vc-note" data-vc-removed><span class="vc-tag">&minus; {e(t("vc_seg_removed"))}</span> '
                f'<del>{e(seg.before)}</del></p>')
    if seg.field == "details":
        return f'<p class="vc-note"><strong>{e(t("vc_field_details"))}.</strong> {e(t("vc_field_details_hint"))}</p>'
    return (f'<p class="vc-field" data-vc-field="{e(seg.field)}"><span class="vc-tag">{e(t(f"vc_field_{seg.field}"))}</span> '
            f'<del>{e(_field_value(seg.field, seg.before))}</del> <span aria-hidden="true">&rarr;</span> '
            f'<ins>{e(_field_value(seg.field, seg.after))}</ins></p>')


def _before_after_html(c: Any, large: bool = False) -> str:
    return (f'<dl class="vc-text{" vc-text-large" if large else ""}"><dt>{e(t("vc_before"))}</dt><dd data-vc-text-before>{_marked(c.before_parts, "del")}</dd>'
            f'<dt>{e(t("vc_after"))}</dt><dd data-vc-text-after>{_marked(c.after_parts, "ins")}</dd></dl>')


def _change_html(c: Any) -> str:
    kind = t("vc_kind_rule" if c.kind == spec_compare.RULE else "vc_kind_check")
    status = t(f"vc_status_{c.status}")
    head = (f'<p class="vc-head"><span class="vc-status" data-vc-status>{e(status)}</span> '
            f'<span class="vc-kind">{e(kind)}</span> <small class="vc-ref" data-vc-ref>{e(c.ref)}</small></p>')
    if c.status == spec_compare.CHANGED:
        segments = sorted(c.segments, key=lambda s: s.kind != spec_compare.REPLACE)  # 前 → 後の対を先に出す
        if c.whole:  # 差を計算せずに文ぜんたいを並べたとき。大きい対は出さず、前後の文だけを出す
            segments = [s for s in segments if s.kind != spec_compare.REPLACE]
        shown = [s for s in segments if not _is_long_pair(s)]
        body = "".join(_segment_html(s) for s in shown) + _before_after_html(c, large=len(shown) < len(segments))
    elif c.status == spec_compare.RENUMBERED:
        body = (f'<p class="vc-field" data-vc-renumber><span class="vc-tag">{e(t("vc_renumber"))}</span> '
                f'<del>{e(c.old_ref)}</del> <span aria-hidden="true">&rarr;</span> <ins>{e(c.ref)}</ins></p>'
                f'<p class="vc-text-line">{e(c.after_text)}</p>' + "".join(_segment_html(s) for s in c.segments))
    elif c.status == spec_compare.ADDED:
        body = f'<p class="vc-text-line"><ins>{e(c.after_text)}</ins></p>'
    else:
        body = f'<p class="vc-text-line"><del>{e(c.before_text)}</del></p>'
    return (f'<li class="vc-change vc-{e(c.status)}" data-vc-change data-vc-kind="{e(c.kind)}" '
            f'data-vc-status-value="{e(c.status)}" data-vc-id="{e(c.ref)}">{head}{body}</li>')


def _unchanged_html(comparison: Any) -> str:
    rules = comparison.unchanged_of(spec_compare.RULE)
    checks = comparison.unchanged_of(spec_compare.CHECK)
    if not rules and not checks:
        return ""

    def block(items: Iterable[Any]) -> str:
        return "<ul>" + "".join(
            f'<li>{e(i.text)} <small class="vc-ref">{e(i.ref)}</small></li>' for i in items) + "</ul>"

    summary = (f'<span data-vc-unchanged-rules="{len(rules)}">{e(t("vc_unchanged_rules", n=len(rules)))}</span>'
               f'<span class="vc-sep" aria-hidden="true"> &middot; </span>'
               f'<span data-vc-unchanged-checks="{len(checks)}">{e(t("vc_unchanged_checks", n=len(checks)))}</span>')
    return (f'<details class="vc-unchanged" data-vc-unchanged><summary>{summary}</summary>'
            f'{block(rules)}{block(checks)}</details>')


def version_compare(comparison: Any | None, *, before: str = "", after: str = "", missing: str | None = None,
                    saved: str = "") -> Raw:
    """仕様の版の比較。いちばん上に、変わった決まりだけを前 → 後の形で大きく見せる。

    comparison が None のときは、比べられない理由（missing）を出す。none＝まだ版がない、single＝比べる 2 つがそろっていない
    （saved に今ある版の名前）、unreadable＝読めない版がある。
    """
    attrs = "data-version-compare"
    if comparison is None:
        state = missing if missing in ("none", "single") else "unreadable"
        message = {"none": t("vc_nothing_saved"), "single": t("vc_single", phase=saved or "—"),
                   "unreadable": t("vc_unreadable")}[state]
        return Raw(f'<div class="version-compare" {attrs} data-vc-state="{state}">'
                   f'<p class="hint" data-vc-empty>{e(message)}</p></div>')
    if not comparison.changes:
        return Raw(f'<div class="version-compare" {attrs} data-vc-state="same">'
                   f'<p class="vc-none" data-vc-empty>{e(t("vc_none", before=before, after=after))}</p>'
                   f'{_unchanged_html(comparison)}</div>')
    lead = f'<p class="hint">{e(t("vc_lead", before=before, after=after))}</p>'
    items = "".join(_change_html(c) for c in comparison.changes)
    return Raw(f'<div class="version-compare" {attrs} data-vc-state="changed" data-vc-count="{len(comparison.changes)}">'
               f'{lead}<ul class="vc-list">{items}</ul>{_unchanged_html(comparison)}</div>')


SPEC_FIELDS = (("purpose", "spec_field_purpose"), ("io", "spec_field_io"), ("classes", "spec_field_classes"),
               ("acceptance", "spec_field_acceptance"), ("tradeoffs", "spec_field_tradeoffs"))
SPEC_TABLES = ("requirements", "acceptance_criteria", "io_defs", "classes_def", "terms", "trace",
               "tradeoff_items", "out_of_scope")


def _spec_sections(spec: Mapping[str, Any]) -> dict[str, Any]:
    """仕様の本文の欄と表のうち、中身があるものを「見出し → 値」で返す。"""
    fields = spec.get("fields")
    fields = fields if isinstance(fields, dict) else {}
    names = dict(SPEC_FIELDS)
    shown = {t(names[k]) if k in names else k: fields[k] for k in [*names, *fields] if fields.get(k)}
    shown.update({t(f"spec_table_{k}"): spec[k] for k in SPEC_TABLES if spec.get(k)})
    return shown


def spec_views(specs: list[tuple[str, Any]]) -> Raw:
    """初稿・凍結版を並べて読む（設計 §3.2「教員は初稿／凍結版を並べて読める」）。仕様は欄ごとの読める表示にする。"""
    if not specs:
        return Raw("")
    cells = []
    for label, spec in specs:
        shown = _spec_sections(spec) if isinstance(spec, dict) else {}
        if shown:
            body = f'<div class="spec">{readable(shown)}</div>'
        elif isinstance(spec, dict):
            body = f'<pre class="spec">{e(pretty_json(spec))}</pre>'
        else:
            body = f'<p class="hint">{e(spec)}</p>'
        cells.append(f"<div><h3>{e(label)}</h3>{body}</div>")
    return Raw('<div class="side-by-side">' + "".join(cells) + "</div>")


# ---------------------------------------------------------------- 実行の記録（Run）

RUN_PURPOSES = ("p1_contract", "p2_contract", "f2p", "p2p", "mutation")


def run_runner(result_json: str | None) -> str | None:
    try:
        result = json.loads(result_json or "")
    except ValueError:
        return None
    runner = result.get("runner") if isinstance(result, dict) else None
    return runner if isinstance(runner, str) else None


def run_purpose_label(purpose: str) -> str:
    return t(f"run_purpose_{purpose}") if purpose in RUN_PURPOSES else purpose


def runs_table(runs: list[Any]) -> Raw:
    """Run の記録。結果の中身（ケースごとの合否・期待値）は出さず、目的・状態・実行方式だけを示す。

    runner が "fake" の Run は、隔離 worker で学生コードを動かしていない偽の実行だと明示する（interfaces §9.6）。
    """
    if not runs:
        return Raw(f'<p class="hint">{e(t("runs_none"))}</p>')
    rows = []
    any_fake = False
    for r in runs:
        runner = run_runner(r["result_json"])
        if runner == "fake":
            any_fake = True
            runner_cell = f'<strong class="fake-run">⚠ {e(t("runs_fake_label"))}</strong>'
        else:
            runner_cell = e(runner or "—")
        rows.append([e(run_purpose_label(r["purpose"])), e(phase_label(r["phase"])), e(r["status"]), runner_cell,
                     e(jst(r["created_at_utc"]))])
    warn = (f'<p class="fake-run" role="note"><strong>⚠ {e(t("runs_fake_warn_head"))}</strong>'
            f'{e(t("runs_fake_warn_body"))}</p>' if any_fake else "")
    return Raw(warn + str(table([t("runs_col_purpose"), t("runs_col_phase"), t("runs_col_status"),
                                 t("runs_col_runner"), t("runs_col_time")], rows)))
