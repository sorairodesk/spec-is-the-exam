"""教授の 1 人分の画面。点・記述の答え・AI の提案（参考）・Right/Partly/Wrong・Oral・Finalize。

AI の提案は表示するだけで、点にならない。点になるのは教授が選んだ判定だけ（L5 が決める）。
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from n1.api.render import Raw, escape as e
from n1.web.components import advance_button, button, card, hidden, hint, panel, select, text_input
from n1.web.display_en import staff_text
from n1.web.pages.prof_grade import ORAL_LEVELS, ORAL_MODES, MAX_ORAL_MEMO, professor_grade
from n1.web.pages.prof_reasons import reason_text, score_label as score_text
from n1.web.services import get
from n1.web.strings import t

CHOICE_KEYS = (("right", "prof_right"), ("partly", "prof_partly"), ("wrong", "prof_wrong"))
DECIDE_STATES = ("FROZEN", "CHANGE_OPEN", "PREDICTING", "REVISING", "ORAL_PENDING", "READY")
# Part 2 の枠（Spec revision・Turn decision）を保存できる状態。影響予測の確定が前提（L5 の grade.py）。
P2_INPUT_STATES = ("REVISING", "ORAL_PENDING", "READY")
P2_FIELDS = ("p2_revision.spec_revision", "p2_turn_decision")
ITEM_LABELS = {
    "behavior": "prof_item_behavior", "spec": "prof_item_spec", "written": "prof_item_written",
    "change": "prof_item_change", "quick_check": "prof_item_quick_check", "slides": "prof_item_slides",
    "oral": "prof_item_oral",
}
WRITTEN_LABELS = {"stack_rationale": "prof_written_stack_rationale", "design_intent": "prof_written_design_intent"}
SLIDE_LABELS = {"craft": "prof_slides_craft", "delivery": "prof_slides_delivery"}
PART_LABELS = {"score": "prof_oral_score", "result": "prof_oral_result", "basis": "prof_oral_basis"}


def _choice_form(action: str, att: Any, request_id: str, extra: dict[str, str], choice: str, label: str, *,
                 chosen: bool, enabled: bool) -> str:
    fields = "".join(hidden(k, v) for k, v in extra.items())
    cls = "btn is-chosen" if chosen else "btn"
    mark = "✓ " if chosen else ""
    return (f'<form method="post" action="{e(action)}">{hidden("request_id", request_id)}'
            f'{hidden("revision", att.revision)}{fields}{hidden("choice", choice)}'
            f'<button type="submit" class="{cls}"{"" if enabled else " disabled"}>{e(mark + label)}</button></form>')


def _decide_buttons(action: str, att: Any, request_id: str, extra: dict[str, str], current: str | None) -> str:
    enabled = att.state.value in DECIDE_STATES
    return '<div class="prof-decide">' + "".join(
        _choice_form(action, att, request_id, extra, key, t(label), chosen=current == key, enabled=enabled)
        for key, label in CHOICE_KEYS) + "</div>"


def scores_block(grade: dict) -> str:
    view = grade["view"]
    cells = [(t("prof_before"), view.get("p1")), (t("prof_after"), view.get("p2")), (t("prof_total"), view.get("total"))]
    return '<div class="prof-scores">' + "".join(
        f'<div><div class="prof-score-label">{e(label)}</div><div class="prof-score">{e(score_text(v))}</div></div>'
        for label, v in cells) + "</div>"


def items_table(grade: dict) -> Raw:
    rows = []
    for it in grade["items"]:
        rows.append(f'<tr><td>{e(t(ITEM_LABELS[it["item"]]))}</td>'
                    f'<td class="num">{e(score_text(it["earned"]))} / {e(score_text(it["max"]))}</td></tr>')
    return Raw('<table class="prof-items">' + "".join(rows) + "</table>")


def written_section(att: Any, review: dict, request_id: str) -> str:
    parts = []
    for item in review["items"]:
        item_id = item["item_id"]
        answer, proposal, decision = item["answer"], item["proposal"], item["decision"]
        current = decision.get("choice") if isinstance(decision, dict) else None
        body = [f'<h3>{e(t(WRITTEN_LABELS[item_id]))} <span class="hint">{e(score_text(item["points"]))} / {e(score_text(item["max"]))}</span></h3>']
        body.append(f'<div class="prof-answer">{e(answer["body"])}</div>' if answer else hint(t("prof_no_answer")))
        if proposal:
            body.append(f'<h4>{e(t("prof_proposal_head"))}</h4>')
            if proposal.get("suggestion"):
                body.append(hint(t("prof_suggested", choice=proposal["suggestion"])))
            body.append(f'<p><strong>{e(t("prof_rationale"))}</strong> {e(proposal.get("rationale"))}</p>')
            body.append(f'<div class="prof-example right"><strong>{e(t("prof_correct_example"))}</strong><br>{e(proposal.get("correct_example"))}</div>')
            body.append(f'<div class="prof-example wrong"><strong>{e(t("prof_wrong_example"))}</strong><br>{e(proposal.get("wrong_example"))}</div>')
        else:
            body.append(hint(t("prof_proposal_none")))
        action = f"/ui/roster/{att.attempt_id}/decision/{item_id}"
        body.append(_decide_buttons(action, att, request_id, {}, current))
        parts.append("".join(body))
    return panel(t("prof_written_head"), "".join(parts))


def slides_section(att: Any, review: dict, request_id: str, slide_levels: dict[str, dict]) -> str:
    """slide_levels: 欄 → {right, partly, wrong の level 文字列, current: 選んだ判定か None}"""
    parts = []
    for field in ("craft", "delivery"):
        info = slide_levels.get(field)
        if info is None:
            continue
        action = f"/ui/roster/{att.attempt_id}/presentation"
        current_score = review["presentation"].get(field)
        parts.append(f'<h3>{e(t(SLIDE_LABELS[field]))} <span class="hint">{e(score_text(current_score)) if current_score else e(t("prof_not_decided"))}</span></h3>'
                     + _decide_buttons(action, att, request_id, {"field": field}, info["current"]))
    return panel(t("prof_slides_head"), "".join(parts))


def oral_section(att: Any, card_data: dict, parts_by_q: dict, request_id: str) -> str:
    target = card_data.get("target") or {}
    variants = card_data.get("variants") or {}
    questions = card_data.get("questions") or {}
    open_ = att.state.value == "ORAL_PENDING"
    out = []
    for q, names in parts_by_q.items():
        status = questions.get(q) or {}
        out.append(f'<h3>{e(t("prof_oral_question", q=q))} <span class="hint">{e(t("prof_oral_current"))} {e(score_text(status.get("score")))}</span></h3>')
        if not open_:
            continue
        form = [f'<form method="post" action="/ui/roster/{e(att.attempt_id)}/oral">',
                hidden("request_id", request_id), hidden("revision", att.revision), hidden("question_id", q),
                hidden("clause_id", card_data.get("clause_id") or ""),
                hidden("target_spec_sha", target.get("spec_sha") or ""),
                hidden("target_code_sha", target.get("code_sha") or ""),
                hidden("target_student_test_sha", target.get("student_test_sha") or "")]
        form.append(f'<fieldset><legend>{e(t("prof_oral_variant"))}</legend>')
        for v in variants.get(q) or []:
            form.append(f'<label><input type="radio" name="question_variant_id" value="{e(get(v, "id"))}"> {e(staff_text(get(v, "text")))}</label><br>')
        form.append("</fieldset>")
        for name in names:
            form.append(f'<label>{e(t(PART_LABELS.get(name, "prof_oral_score")))} {select("part_" + name, ORAL_LEVELS)}</label> ')
        modes = [(v, t(k.replace("oral_mode_", "prof_oral_"))) for v, k in ORAL_MODES]
        form.append(f'<label>{e(t("prof_oral_mode"))} {select("mode", modes)}</label>')
        form.append(f'<p><label>{e(t("prof_oral_memo"))}<br><textarea class="input" name="memo" rows="2" maxlength="{MAX_ORAL_MEMO}"></textarea></label></p>')
        form.append(advance_button(t("prof_oral_record", q=q)) + "</form>")
        out.append("".join(form))
    return panel(t("prof_oral_head"), "".join(out))


def _selected_options(options: list[tuple[str, str]], current: str | None, blank: str) -> str:
    opts = [f'<option value=""{" selected" if current is None else ""}>{e(blank)}</option>']
    opts += [f'<option value="{e(v)}"{" selected" if v == current else ""}>{e(label)}</option>' for v, label in options]
    return "".join(opts)


def ticket_rows(ticket: dict | None) -> str:
    """学生の変更票（転換判断の根拠）。Turn decision の行の下に出す。"""
    if ticket is None:
        return f'<tr><td colspan="2" class="hint">{e(t("prof_ticket_none"))}</td></tr>'
    rows = [(t("student_ticket_variant"), ticket["variant"]), (t("student_ticket_invariant"), ticket["invariant"]),
            (t("student_ticket_affected"), " ".join(ticket["affected"]))]
    for n, option in enumerate(ticket["options"], 1):
        mark = " ✓" if n == ticket["recommendation"] else ""
        rows.append((t("student_ticket_option", n=n) + mark, f'{option["title"]} / {option["cost"]}'))
    rows += [(t("student_ticket_reason"), ticket["reason"]), (t("student_ticket_cost"), ticket["cost"])]
    inner = "".join(f"<tr><th>{e(k)}</th><td>{e(v)}</td></tr>" for k, v in rows)
    return (f'<tr><td colspan="2"><div class="ticket-view"><strong>{e(t("prof_ticket_head"))}</strong>'
            f'<table>{inner}</table></div></td></tr>')


def inputs_section(att: Any, fields: list[dict], request_id: str, ticket: dict | None = None) -> str:
    """Spec revision・Turn decision などの教授の枠。選べる段階と今の値は L5 の rubric から来る。"""
    if not fields:
        return ""
    in_state = att.state.value in DECIDE_STATES
    rows = []
    open_count = 0
    for f in fields:
        # Part 2 の枠は、影響予測が確定する REVISING から。それより前は L5 が 409 にする。
        field_open = in_state and (f["key"] not in P2_FIELDS or att.state.value in P2_INPUT_STATES)
        open_count += field_open
        select_html = (f'<select class="input" name="{e(f["key"])}"{"" if field_open else " disabled"}>'
                       + _selected_options(f["options"], f["current"], t("prof_input_unchanged")) + "</select>")
        rows.append(f'<tr><th>{e(t(f["label"]))}</th><td>{select_html}</td></tr>')
        if f["key"] == "p2_turn_decision":
            rows.append(ticket_rows(ticket))
    form = (f'<form method="post" action="/ui/roster/{e(att.attempt_id)}/inputs">{hidden("request_id", request_id)}'
            f'{hidden("revision", att.revision)}<table>' + "".join(rows) + "</table>"
            + advance_button(t("prof_input_save"), disabled=not open_count) + "</form>")
    if not in_state:
        note = hint(t("prof_input_locked"))
    elif open_count < len(fields):
        note = hint(t("prof_input_p2_locked"))
    else:
        note = ""
    return panel(t("prof_inputs_head"), note + form)


def quick_check_section(att: Any, rows: list[dict], q4_options: list[tuple[str, str]], request_id: str) -> str:
    """Quick check の答え（Q4）と、教授の採点。Q4 を採点できるのは ORAL_PENDING の間だけ（L5）。"""
    if not rows:
        return panel(t("prof_quick_head"), hint(t("prof_quick_none")))
    open_ = att.state.value == "ORAL_PENDING"
    parts = []
    for r in rows:
        record = r["record"] if isinstance(r["record"], dict) else None
        parts.append(f'<h3>{e(t("prof_quick_slot", n=r["slot"]))}</h3>'
                     f'<h4>{e(t("prof_quick_answer"))}</h4><pre class="answer">{e(r["q4_text"])}</pre>')
        if record is not None:
            parts.append(hint(t("prof_quick_scored", a=record.get("q4_a"), b=record.get("q4_b"))))
        if not open_:
            continue
        current_a = None if record is None else _q4_value(record.get("q4_a"))
        current_b = None if record is None else _q4_value(record.get("q4_b"))
        parts.append(
            f'<form method="post" action="/ui/roster/{e(att.attempt_id)}/quizzes/{e(r["quiz_id"])}/q4">'
            f'{hidden("request_id", request_id)}{hidden("revision", att.revision)}{hidden("answer_id", r["answer_id"])}'
            f'<label>{e(t("prof_quick_a"))} <select class="input" name="q4_a">'
            + _selected_options(q4_options, current_a, "—") + "</select></label> "
            f'<label>{e(t("prof_quick_b"))} <select class="input" name="q4_b">'
            + _selected_options(q4_options, current_b, "—") + "</select></label> "
            + advance_button(t("prof_quick_save")) + "</form>")
    if not open_:
        parts.append(hint(t("prof_quick_oral_only")))
    return panel(t("prof_quick_head"), "".join(parts))


def _q4_value(stored: Any) -> str | None:
    """DB の "0.5" をフォームの値 "1/2" に戻す。それ以外は 0・1 のまま。"""
    if stored is None:
        return None
    text = str(stored)
    return "1/2" if text in ("0.5", "1/2") else text


def m9_section(att: Any, classification: Any, batches: list, request_id: str, *, connected: bool,
               batch_form: Any) -> str:
    """M9 の区分と、バッチを走らせる口。Finalize の前に、この答案が M9 のバッチに入っている必要がある（L5）。"""
    from n1.web.pages.prof_m9 import m9_batches, m9_classification

    if not connected:
        return panel(t("prof_m9_head"), batch_form)
    body = [m9_classification(classification)]
    if not isinstance(classification, dict) and att.state.value == "READY":
        body.append(hint(t("prof_m9_needed")))
    body.append(f'<h3>{e(t("prof_m9_batches"))}</h3>')
    body += [m9_batches(batches), batch_form]
    return panel(t("prof_m9_head"), "".join(str(b) for b in body))


BLOCKER_KEYS = {"m9_unclassified": "prof_blocker_m9_unclassified",
                "amendment_pending": "prof_blocker_amendment_pending"}


def finalize_decision(review: dict, m9_classified: bool | None) -> tuple[bool, list[str]]:
    """Finalize を押せるか、押せない理由（文言）。L5 の finalize_blockers があればそれだけを見る。

    ない（古い L5）ときは can_finalize に M9 の分類の確認を足す。m9_classified が None なら分類を読めなかったので、
    サーバーの判定に任せる。
    """
    blockers = review.get("finalize_blockers")
    if isinstance(blockers, (list, tuple)):
        reasons = [t(BLOCKER_KEYS[c]) if c in BLOCKER_KEYS else t("prof_blocker_other", code=c) for c in blockers]
        return not blockers and bool(review.get("can_finalize", True)), reasons
    can = bool(review.get("can_finalize"))
    if can and m9_classified is False:
        return False, [t(BLOCKER_KEYS["m9_unclassified"])]
    return can, []


def action_section(att: Any, review: dict, request_id: str, m9_classified: bool | None = None) -> str:
    base = f"/ui/roster/{att.attempt_id}"
    state = att.state.value
    missing = review.get("missing") or []
    body = []
    if missing:
        body.append(f'<p class="hint">{e(t("prof_missing_head"))}</p><ul>'
                    + "".join(f"<li>{e(reason_text(m))}</li>" for m in missing) + "</ul>")
    if state == "FINAL":
        body.append(f'<p>{e(t("prof_finalized"))}</p>')
    elif state == "READY":
        can, reasons = finalize_decision(review, m9_classified)
        if reasons:
            body.append('<ul class="hint">' + "".join(f"<li>{e(r)}</li>" for r in reasons) + "</ul>")
        body.append(_post(f"{base}/finalize", request_id, att.revision, t("prof_finalize"), enabled=can,
                          why=t("prof_finalize_why_ready")))
    elif state == "ORAL_PENDING":
        body.append(_post(f"{base}/ready", request_id, att.revision, t("prof_mark_ready"), enabled=not missing,
                          why=t("prof_ready_why")))
    else:
        body.append(_post(f"{base}/finalize", request_id, att.revision, t("prof_finalize"), enabled=False,
                          why=t("prof_finalize_why_state")))
    return card("".join(body))


def _post(action: str, request_id: str, revision: Any, label: str, *, enabled: bool, why: str = "") -> str:
    """押せないときは、ボタンを薄くし、理由を 1 行添える（サーバー側の検査は変えない）。"""
    reason = "" if enabled or not why else f'<p class="hint disabled-reason">{e(why)}</p>'
    return (f'<form method="post" action="{e(action)}">{hidden("request_id", request_id)}{hidden("revision", revision)}'
            f'{advance_button(label, disabled=not enabled)}{reason}</form>')


def v1_body(grade: dict, att: Any) -> str:
    return (scores_block(grade) + str(professor_grade(grade["view"], None))
            + f'<p><a class="btn" href="/ui/attempts/{e(att.attempt_id)}">{e(t("prof_open_record"))}</a></p>')
