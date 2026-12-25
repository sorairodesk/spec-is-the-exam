"""Attempt の一覧・概要・保存した版・実行の記録（学生と教授で共通）。"""

from __future__ import annotations

import json
from typing import Any, Iterable

from n1.api.render import Raw, escape as e
from n1.web.components import card, chip, kv_table, link_button, link_table, state_steps, table
from n1.web.pages import common_stages
from n1.web.format import jst, pretty_json, short, state_label
from n1.web.strings import t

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


def student_attempts(rows: Iterable[Any]) -> Raw:
    """学生の一覧。内部の ID は出さず、状態・期限・次へ進むボタンだけを 1 枚のカードに置く。"""
    rows = list(rows)
    if not rows:
        return Raw(common_stages.lead(t("student_home_none_lead")) + card(f"<p>{e(t('attempts_none'))}</p>"))
    out = [common_stages.lead(t("student_home_lead"))]
    for r in rows:
        stage = common_stages.entry_stage(r["state"])
        main = (f'<a class="btn btn-advance" href="{e(common_stages.stage_url(r["attempt_id"], stage))}">'
                f'{e(t("stage_continue", name=common_stages.stage_name(stage)))}</a>') if stage else ""
        side = f'<a class="side-link" href="/ui/attempts/{e(r["attempt_id"])}">{e(t("student_back_attempt"))}</a>'
        out.append(card(
            f'<p class="home-attempt">{chip("info", _sentence_case(state_label(r["state"])))} '
            f'<span class="hint">{e(t("student_home_due", when=jst(r["deadline_utc"])))}</span></p>'
            f'<p class="stage-next">{main}{side}</p>', cls="home-card"))
    return Raw("".join(out))


# ---------------------------------------------------------------- 学生の入口（今の状態に合う段階へ）


def stage_entry(attempt_id: str, state: str) -> Raw:
    """学生が次に進む段階への入口。状態に合う段階がなければ空。"""
    stage = common_stages.entry_stage(state)
    if stage is None:
        return Raw("")
    label = t("stage_continue", name=common_stages.stage_name(stage))
    return Raw(f'<p class="stage-entry">{link_button(label, common_stages.stage_url(attempt_id, stage))}</p>')


# ---------------------------------------------------------------- 概要


def attempt_summary(att: Any, *, viewer_role: str) -> Raw:
    viewer = t("attempts_viewer_professor") if viewer_role == "professor" else t("attempts_viewer_student")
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


def snapshots_table(snaps: list[Any]) -> Raw:
    if not snaps:
        return Raw(f"<p>{e(t('attempts_no_snapshots'))}</p>")
    rows = [
        [e(s["phase"]), e(s["snapshot_id"]), e(short(s["spec_sha"])), e(short(s["code_sha"])),
         e(short(s["student_test_sha"])), e(jst(s["created_at_utc"]))]
        for s in snaps
    ]
    return table([t("attempts_snap_phase"), t("attempts_snap_id"), t("attempts_snap_spec"), t("attempts_snap_code"),
                  t("attempts_snap_test"), t("attempts_snap_received")], rows, mono_cols=(1, 2, 3, 4))


def spec_views(specs: list[tuple[str, Any]]) -> Raw:
    """初稿・凍結版を並べて読む（設計 §3.2「教員は初稿／凍結版を並べて読める」）。"""
    if not specs:
        return Raw("")
    cells = []
    for label, spec in specs:
        if isinstance(spec, dict):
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
        rows.append([e(run_purpose_label(r["purpose"])), e(r["phase"] or "—"), e(r["status"]), runner_cell,
                     e(jst(r["created_at_utc"]))])
    warn = (f'<p class="fake-run" role="note"><strong>⚠ {e(t("runs_fake_warn_head"))}</strong>'
            f'{e(t("runs_fake_warn_body"))}</p>' if any_fake else "")
    return Raw(warn + str(table([t("runs_col_purpose"), t("runs_col_phase"), t("runs_col_status"),
                                 t("runs_col_runner"), t("runs_col_time")], rows)))
