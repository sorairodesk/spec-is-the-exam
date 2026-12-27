"""学生の画面：7 Pick a time、8 当日（Show your work 5 min、Questions 5 min、Join Zoom）。"""

from __future__ import annotations

import datetime as dt

from n1.web.render import Raw, escape as e
from n1.booking import service as booking
from n1.web.components import advance_button, button, card, card_rows, chip, choice, choice_static, hint
from n1.web.pages import common_stages
from n1.web.strings import t

PICK_STAGE = 7
DAY_STAGE = 8


def slot_label(slot: booking.Slot) -> str:
    return f"{booking.format_range_jst(slot.starts_at_utc, slot.ends_at_utc)} · {format_name(slot.format)}"


def format_name(fmt: str) -> str:
    return t("booking_format_presentation") if fmt == "presentation" else t("booking_format_interview")


def _pick_form(attempt_id: str, slots: list[booking.Slot], *, label: str, main: bool = True) -> str:
    options = "".join(choice(slot_label(s), name="slot_id", value=s.slot_id, input_type="radio", required=True) for s in slots)
    return (f'<form method="post" action="/ui/attempts/{e(attempt_id)}/booking">'
            f'<div class="booking-choices">{options}</div>'
            f'{advance_button(label) if main else button(label)}</form>')


def not_yet_page() -> Raw:
    """ORAL_PENDING より前は、枠のフォームを出さない。"""
    return Raw(common_stages.lead(t("booking_lead_wait")) + card(f'<p>{chip("na", t("booking_chip_not_open"), title=t("booking_not_yet"))}</p>'))


def pick_page(attempt_id: str, current: booking.Slot | None, open_slots: list[booking.Slot], *,
              now: dt.datetime | None = None, finished: bool = False) -> Raw:
    """空き枠から 1 つ選ぶ。予約があれば、開始前に限り付け替え・取り消しができる。

    finished（採点の確定後）は、予約がなければ選ばせず、終わったことだけを伝える。
    """
    parts: list[str] = []
    if finished and current is None:
        return Raw(common_stages.lead(t("booking_lead_finished"))
                   + card(f'<p>{chip("ok", t("booking_chip_finished"))}</p>'))
    if current is not None:
        parts.append(f'<h3>{e(t("booking_your_slot"))}</h3>' + choice_static(slot_label(current), selected=True))
        if booking.can_change(current, now=now):
            if open_slots:
                parts.append(_pick_form(attempt_id, open_slots, label=t("booking_change"), main=False))
            parts.append(f'<form method="post" action="/ui/attempts/{e(attempt_id)}/booking/cancel">'
                         f'<button type="submit" class="btn btn-cancel">{e(t("booking_cancel"))}</button></form>')
        else:
            parts.append(hint(t("booking_started")))
        lead = common_stages.lead(t("booking_lead_booked"))
        strip = (f'<p class="stage-next stage-done">{chip("ok", t("booking_chip_booked"))}'
                 f'<a class="btn btn-advance" href="/ui/attempts/{e(attempt_id)}/day">{e(t("booking_go_day"))}</a></p>')
        return Raw(lead + strip + card("".join(parts)))
    elif open_slots:
        parts.append(_pick_form(attempt_id, open_slots, label=t("booking_book")))
    else:
        return Raw(common_stages.lead(t("booking_lead_no_slots")) + card(hint(t("booking_no_slots"))))
    return Raw(common_stages.lead(t("booking_lead_pick")) + card("".join(parts)))


def _join_control(slot: booking.Slot, now: dt.datetime | None) -> str:
    """リンクは、押せる時間のあいだだけ HTML に出す（早く開いても、リンクの文字列は載せない）。"""
    if not slot.zoom_url:
        return button(t("booking_join"), disabled=True, kind="button") + hint(t("booking_join_no_link"))
    if booking.can_join(slot, now=now):
        return (f'<a class="btn btn-advance" href="{e(slot.zoom_url)}" target="_blank" '
                f'rel="noopener noreferrer">{e(t("booking_join"))}</a>')
    ended = booking.from_utc_text(slot.ends_at_utc) <= (now or booking.utcnow())
    note = t("booking_join_closed") if ended else t("booking_join_not_yet", minutes=int(booking.JOIN_LEAD.total_seconds() // 60))
    return button(t("booking_join"), disabled=True, kind="button") + hint(note)


def day_page(attempt_id: str, slot: booking.Slot | None, *, now: dt.datetime | None = None) -> Raw:
    if slot is None:
        return Raw(common_stages.lead(t("booking_lead_day_none")) + card(
            hint(t("booking_no_reservation"))
            + f'<p><a class="btn btn-advance" href="/ui/attempts/{e(attempt_id)}/booking">'
              f'{e(t("booking_pick_a_time"))}</a></p>'))
    rows = [
        f'<strong>{e(slot_label(slot))}</strong>',
        f'<strong>{e(t("booking_day_show"))}</strong> <span>{e(t("booking_day_show_minutes"))}</span>',
        f'<strong>{e(t("booking_day_questions"))}</strong> <span>{e(t("booking_day_questions_minutes"))}</span>',
        _join_control(slot, now),
    ]
    return Raw(common_stages.lead(t("booking_lead_day")) + card(card_rows(rows)))
