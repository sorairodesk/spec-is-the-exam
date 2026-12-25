"""教授の画面：Schedule（予約の一覧と枠の作成）。"""

from __future__ import annotations

from typing import Sequence

from n1.web.render import Raw, escape as e
from n1.booking import service as booking
from n1.web.components import advance_button, button, field_label, hidden, hint, panel, select, text_input
from n1.web.pages.booking_student import format_name
from n1.web.strings import t


def _zoom_cell(slot: booking.Slot) -> str:
    link = (f'<a href="{e(slot.zoom_url)}" target="_blank" rel="noopener noreferrer">{e(t("booking_zoom_open"))}</a>'
            if slot.zoom_url else f'<span class="hint">{e(t("booking_zoom_unset"))}</span>')
    form = (f'<form class="inline" method="post" action="/ui/schedule/slots/{e(slot.slot_id)}/zoom">'
            f'{text_input("zoom_url", value=slot.zoom_url, aria_label=t("booking_col_zoom"))}'
            f'{button(t("booking_zoom_save"))}</form>')
    return link + " " + form


def _student_cell(slot: booking.Slot) -> str:
    if not slot.is_booked:
        return f'<span class="hint">{e(t("booking_open"))}</span>'
    return (f'{e(slot.student_name)} <a class="btn" href="/ui/attempts/{e(slot.attempt_id)}">'
            f'{e(t("booking_open_grade"))}</a>')


def _action_cell(slot: booking.Slot) -> str:
    # 一度でも予約があった枠は履歴を残すため消せない（処理側の規則と同じ）
    if slot.is_booked or slot.had_reservation:
        return ""
    return (f'<form class="inline" method="post" action="/ui/schedule/slots/{e(slot.slot_id)}/delete">'
            f'<button type="submit" class="btn btn-cancel">{e(t("booking_delete_slot"))}</button></form>')


def schedule_table(slots: Sequence[booking.Slot]) -> str:
    if not slots:
        return hint(t("booking_schedule_empty"))
    head = "".join(f"<th>{e(t(k))}</th>" for k in (
        "booking_col_time", "booking_col_format", "booking_col_student", "booking_col_zoom", "booking_col_action"))
    labels = [t(k) for k in (
        "booking_col_time", "booking_col_format", "booking_col_student", "booking_col_zoom", "booking_col_action")]

    def row(s: booking.Slot) -> str:
        cells = [f'<span class="mono">{e(booking.format_range_jst(s.starts_at_utc, s.ends_at_utc))}</span>',
                 e(format_name(s.format)), _student_cell(s), _zoom_cell(s), _action_cell(s)]
        return "<tr>" + "".join(f'<td data-label="{e(lab)}">{c}</td>' for lab, c in zip(labels, cells)) + "</tr>"

    return f'<table class="booking-table schedule-table"><tr>{head}</tr>{"".join(row(s) for s in slots)}</table>'


def _with_id(control: str, field_id: str) -> str:
    """部品が出す input / select に、label の for が指す id を足す。"""
    for tag in ("<input ", "<select "):
        if control.startswith(tag):
            return f'{tag}id="{e(field_id)}" ' + control[len(tag):]
    return control


def create_form(courses: Sequence[object]) -> str:
    """枠を作るフォーム。courses は course_id と title を持つ行。"""
    course_field = (hidden("course_id", courses[0]["course_id"]) if len(courses) == 1  # type: ignore[index]
                    else field_label(t("booking_field_course"), "booking-course")
                    + _with_id(select("course_id", [(c["course_id"], c["title"]) for c in courses], blank=""), "booking-course"))  # type: ignore[index]
    formats = [("presentation", t("booking_format_presentation")), ("interview", t("booking_format_interview"))]
    rows = [
        course_field,
        field_label(t("booking_field_format"), "booking-format") + _with_id(select("format", formats), "booking-format"),
        field_label(t("booking_field_start"), "booking-start") + _with_id(text_input("range_start", kind="datetime-local"), "booking-start"),
        field_label(t("booking_field_end"), "booking-end") + _with_id(text_input("range_end", kind="datetime-local"), "booking-end"),
        field_label(t("booking_field_length"), "booking-length") + _with_id(text_input("slot_minutes", value="15", kind="number"), "booking-length"),
        field_label(t("booking_field_break"), "booking-break") + _with_id(text_input("break_minutes", value="5", kind="number"), "booking-break"),
        field_label(t("booking_field_zoom"), "booking-zoom") + _with_id(text_input("zoom_url", kind="url", maxlength=500), "booking-zoom"),
    ]
    return ('<form class="booking-form booking-form-schedule" method="post" action="/ui/schedule/slots">'
            + "".join(f'<div class="booking-field">{r}</div>' for r in rows)
            + advance_button(t("booking_create")) + "</form>")


def schedule_page(slots: Sequence[booking.Slot], courses: Sequence[object]) -> Raw:
    main = f'<p class="page-intro">{e(t("booking_schedule_intro"))}</p>' + panel(t("booking_schedule_heading"), schedule_table(slots))
    if courses:
        main += panel(t("booking_create_heading"), create_form(courses))
    return Raw(main)
