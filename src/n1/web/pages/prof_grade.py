"""教授の採点の画面：成績の表、P1-TRACE、準備保留、Q4 の採点、口頭の記録、教授の入力。"""

from __future__ import annotations

from typing import Any

from n1.api.render import Raw, escape as e, join_raw
from n1.web.components import advance_button, button, hidden, hint, not_connected, select
from n1.web.display_en import staff_text
from n1.web.format import jst
from n1.web.pages.prof_reasons import reason_text, score_label as score_text
from n1.web.pages.student_change import MAX_REASON_CHARS  # noqa: F401  (再エクスポート用)
from n1.web.services import get
from n1.web.strings import t

P1_TRACE_SLOT = "P1-TRACE"  # L5 の score.SLOTS の枠 ID
P1_TRACE_STATUS = {"confirmed": "trace_status_confirmed", "pending": "trace_status_pending"}

Q4_LEVELS = (("0", "0"), ("1/2", "1/2"), ("1", "1"))  # L5 の Q4_PART_LEVELS（0・1/2・1）
ORAL_LEVELS = (("0", "0"), ("5/2", "2.5"), ("5", "5"))  # L5 の LEVELS_5
# L5 の ORAL_QUESTIONS。値は (欄の名前, 文言の鍵)
ORAL_PARTS = {"q1": (("score", "oral_part_score"),), "q2": (("result", "oral_part_result"), ("basis", "oral_part_basis"))}
ORAL_MODES = (("in_person", "oral_mode_in_person"), ("remote", "oral_mode_remote"), ("sync_written", "oral_mode_sync_written"))
MAX_ORAL_MEMO = 2000  # L5 の上限と同じ
PROFESSOR_FIELDS = (  # L5 の PROFESSOR_FIELDS と段階。(欄, 文言の鍵, 段階, P2 か)
    ("p1_judgment.reason_alternative", "pf_reason_alternative", (("0", "0"), ("5", "5"), ("10", "10")), False),
    ("p1_judgment.cost_responsibility", "pf_cost_responsibility", (("0", "0"), ("5", "5"), ("10", "10")), False),
    ("p2_revision.spec_revision", "pf_spec_revision", ORAL_LEVELS, True),
    ("p2_turn_decision", "pf_turn_decision", (("0", "0"), ("5", "5"), ("10", "10")), True),
)


def p1_trace_text(trace: Any) -> str:
    """L3 の p1_trace の結果を「確認 n / 必須 m」の 1 行にする。数えるのは L3。"""
    if not isinstance(trace, dict):
        return ""
    if trace.get("pending"):
        return t("trace_pending_line", required=trace.get("required"))
    return t("trace_line", confirmed=trace.get("confirmed"), required=trace.get("required"))


def p1_trace_items(trace: Any) -> Raw:
    """確認できなかった必須の組（教授だけ）。status は L3 の理由をそのまま出す。"""
    items = [i for i in (trace.get("items") or []) if i.get("status") != "confirmed"] if isinstance(trace, dict) else []
    if not items:
        return Raw("")
    rows = "".join(
        f'<tr><td class="mono">{e(i.get("r_id"))}</td><td class="mono">{e(i.get("ac_id"))}</td>'
        f'<td>{e(t(P1_TRACE_STATUS[i.get("status")]) if i.get("status") in P1_TRACE_STATUS else i.get("status"))}</td></tr>'
        for i in items
    )
    return Raw(f'<h3>{e(t("trace_unconfirmed_head"))}</h3>'
               f'<table><tr><th>R</th><th>AC</th><th>{e(t("trace_col_reason"))}</th></tr>' + rows + "</table>")


def professor_grade(view: dict, final: Any, *, trace: Any = None, trace_note: str | None = None) -> Raw:
    """教授向け：L5 の grade_view をそのまま表にする（値は L5 の計算結果）。

    P1-TRACE の行には、L3 の p1_trace の確認数と必須数（trace）か、読めなかった理由（trace_note）を添える。
    """
    slots = view.get("slots") or []
    rows = []
    for s in slots:
        sub = s.get("sub") or {}
        sub_text = "<br>".join(f'<span class="mono">{e(k)}</span>: {e(score_text(v))}' for k, v in sub.items())
        if s.get("slot_id") == P1_TRACE_SLOT and (trace is not None or trace_note):
            extra = p1_trace_text(trace) if trace is not None else t("trace_unreadable", note=trace_note)
            sub_text = (sub_text + "<br>" if sub_text else "") + f'<span class="p1-trace">{e(extra)}</span>'
        rows.append(
            f'<tr><td class="mono">{e(s.get("slot_id"))}</td><td>{e(s.get("part"))}</td><td>{e(s.get("points"))}</td>'
            f'<td>{e(score_text(s.get("value")))}</td><td>{sub_text}</td></tr>'
        )
    parts = [
        f'<table><tr><th>{e(t("grade_col_slot"))}</th><th>{e(t("grade_col_part"))}</th><th>{e(t("grade_col_points"))}</th>'
        f'<th>{e(t("grade_col_value"))}</th><th>{e(t("grade_col_breakdown"))}</th></tr>' + "".join(rows) + "</table>",
        '<table>'
        f'<tr><th>P1</th><td>{e(score_text(view.get("p1")))}</td></tr>'
        f'<tr><th>P2</th><td>{e(score_text(view.get("p2")))}</td></tr>'
        f'<tr><th>{e(t("grade_total"))}</th><td class="grade-total">{e(score_text(view.get("total")))}</td></tr>'
        f'<tr><th>{e(t("grade_key_version"))}</th><td class="mono">{e(view.get("answer_key_version") or "—")}</td></tr>'
        '</table>',
    ]
    parts.append(str(p1_trace_items(trace)))
    pending = view.get("pending") or []
    if pending:
        parts.append(f'<h3>{e(t("grade_pending_slots"))}</h3><ul>' + "".join(f"<li>{e(reason_text(p))}</li>" for p in pending) + "</ul>")
    if isinstance(final, dict):
        parts.append(f'<p>{e(t("grade_finalized_line", time=jst(final.get("finalized_at_utc")), by=final.get("finalized_by")))} '
                     f'{e(t("grade_finalized_total", total=score_text((final.get("components") or {}).get("total"))))}</p>')
    return join_raw(parts)


def p1_contract_pending(*, for_professor: bool, infra_reason: str | None) -> Raw:
    """P1 契約の Run が infra_error のときの注記。障害の理由は教授にだけ出す。"""
    if not for_professor:
        return Raw(f'<p class="pending-notice">{e(t("pending_student"))}</p>')
    reason = f'<p class="hint">{e(t("pending_reason"))} <span class="mono">{e(infra_reason or t("pending_no_record"))}</span></p>'
    return Raw(f'<p class="pending-notice">{e(t("pending_professor"))}</p>{reason}')


def quiz_scoring(att: Any, view: dict, answers: dict, request_id: str, *, q4_connected: bool) -> Raw:
    """教授：Quiz 2 問の答えと採点の状態、Q4 の入力（ORAL_PENDING の間だけ）。"""
    quiz = view.get("quiz") or {}
    parts = []
    for slot in sorted(quiz, key=str):
        s = quiz[slot] or {}
        quiz_id = s.get("quiz_id")
        record = s.get("record")
        parts.append(f'<h3>Quiz {e(slot)}</h3><p>{e(t("qs_points"))} {e(score_text(s.get("score")))}</p>')
        answer = answers.get(quiz_id) if quiz_id else None
        if answer is not None:
            parts.append(
                '<table>'
                f'<tr><th>Q1</th><td>{e(answer["q1"])}</td></tr>'
                f'<tr><th>Q2</th><td class="mono">{e(answer["q2_json"])}</td></tr>'
                f'<tr><th>Q3</th><td class="mono">{e(answer["q3_json"])}</td></tr>'
                f'<tr><th>Q4</th><td><pre class="answer">{e(answer["q4_text"])}</pre></td></tr>'
                f'<tr><th>{e(t("qs_submitted"))}</th><td>{e(jst(answer["submitted_at_utc"]))}</td></tr>'
                '</table>'
            )
        if isinstance(record, dict):
            parts.append(f'<p class="hint">{e(t("qs_scored"))} Q1 {e(record.get("q1"))}, Q2 {e(record.get("q2"))}, Q3 {e(record.get("q3"))}, '
                         f'Q4 a {e(record.get("q4_a"))}, b {e(record.get("q4_b"))} ({e(record.get("scored_by"))})</p>')
        elif answer is not None and att.state.value == "ORAL_PENDING":
            if not q4_connected:
                parts.append(str(not_connected(t("qs_q4_what"))))
            else:
                parts.append(
                    f'<form method="post" action="/ui/attempts/{e(att.attempt_id)}/quizzes/{e(quiz_id)}/q4">'
                    f'{hidden("request_id", request_id)}{hidden("revision", att.revision)}{hidden("answer_id", answer["answer_id"])}'
                    f'<label>Q4 a {select("q4_a", Q4_LEVELS)}</label> <label>Q4 b {select("q4_b", Q4_LEVELS)}</label> '
                    f'{advance_button(t("qs_q4_submit"))}</form>'
                )
    return Raw("".join(parts) or hint(t("qs_none")))


def oral_panel(att: Any, card: dict, request_id: str, *, record_connected: bool) -> Raw:
    """教授：口頭カード（対象 SHA・条項・質問版）と、問ごとの記録フォーム（ORAL_PENDING の間だけ）。"""
    target = card.get("target") or {}
    parts = [
        '<table>'
        f'<tr><th>{e(t("oral_card"))}</th><td class="mono">{e(card.get("card"))}</td></tr>'
        f'<tr><th>{e(t("oral_clause"))}</th><td class="mono">{e(card.get("clause_id"))}</td></tr>'
        f'<tr><th>{e(t("oral_spec_sha"))}</th><td class="mono">{e(target.get("spec_sha"))}</td></tr>'
        f'<tr><th>{e(t("oral_code_sha"))}</th><td class="mono">{e(target.get("code_sha"))}</td></tr>'
        f'<tr><th>{e(t("oral_test_sha"))}</th><td class="mono">{e(target.get("student_test_sha"))}</td></tr>'
        '</table>'
    ]
    variants = card.get("variants") or {}
    questions = card.get("questions") or {}
    open_ = att.state.value == "ORAL_PENDING"
    for q, names in ORAL_PARTS.items():
        status = questions.get(q) or {}
        parts.append(f'<h3>{e(t("oral_question", q=q))}</h3><p>{e(t("oral_current"))} {e(score_text(status.get("score")))}</p>')
        for p in status.get("problems") or []:
            parts.append(f'<p class="not-connected">{e(t("oral_mismatch"))} {e(p)}</p>')
        if not open_:
            continue
        if not record_connected:
            parts.append(str(not_connected(t("oral_what"))))
            continue
        form = [
            f'<form method="post" action="/ui/attempts/{e(att.attempt_id)}/oral">',
            hidden("request_id", request_id), hidden("revision", att.revision), hidden("question_id", q),
            hidden("clause_id", card.get("clause_id") or ""),
            hidden("target_spec_sha", target.get("spec_sha") or ""),
            hidden("target_code_sha", target.get("code_sha") or ""),
            hidden("target_student_test_sha", target.get("student_test_sha") or ""),
            f'<fieldset><legend>{e(t("oral_variant"))}</legend>',
        ]
        for v in variants.get(q) or []:
            form.append(f'<label><input type="radio" name="question_variant_id" value="{e(get(v, "id"))}"> '
                        f'<span class="mono">{e(get(v, "id"))}</span> {e(staff_text(get(v, "text")))}</label><br>')
        form.append("</fieldset>")
        for name, label_key in names:
            form.append(f'<label>{e(t(label_key))} {select("part_" + name, ORAL_LEVELS)}</label> ')
        modes = [(v, t(k)) for v, k in ORAL_MODES]
        form.append(f'<label>{e(t("oral_mode"))} {select("mode", modes)}</label>')
        form.append(f'<p><label>{e(t("oral_memo"))}<br><textarea class="input" name="memo" rows="2" maxlength="{MAX_ORAL_MEMO}"></textarea></label></p>')
        form.append(f'{advance_button(t("oral_record", q=q))}</form>')
        parts.append("".join(form))
    return Raw("".join(parts))


def _fields_for(rubric: Any) -> list[tuple[str, str, Any, bool]]:
    """試験の rubric が持つ枠だけを、rubric の段階で出す。rubric が分からなければ v1 の固定の表。"""
    if rubric is None:
        return list(PROFESSOR_FIELDS)
    from n1.api.ui.prof_data import level_options

    available = rubric.professor_fields()
    return [(name, label_key, tuple(level_options(available[name])), is_p2)
            for name, label_key, _levels, is_p2 in PROFESSOR_FIELDS if name in available]


def professor_inputs_form(att: Any, request_id: str, *, include_p2: bool, rubric: Any = None) -> Raw:
    if rubric is None:  # 呼び出し側が渡さないときは、今のリクエストの試験から読む（v2 の欄と段階を出すため）
        from n1.api.ui.prof_data import rubric_of_current_request

        rubric = rubric_of_current_request(att)
    rows = []
    for name, label_key, levels, is_p2 in _fields_for(rubric):
        if is_p2 and not include_p2:
            continue
        rows.append(f'<tr><th>{e(t(label_key))}</th><td>{select(name, levels, blank=t("pf_unchanged"))}</td></tr>')
    return Raw(
        f'<form method="post" action="/ui/attempts/{e(att.attempt_id)}/professor_inputs">'
        f'{hidden("request_id", request_id)}{hidden("revision", att.revision)}'
        f'{hint(t("pf_intro"))}'
        '<table>' + "".join(rows) + f'</table>{button(t("pf_submit"))}</form>'
    )
