"""口頭試問の予約の処理。画面（api/ui/booking_*.py）はここを呼ぶだけにする。

- 日時は UTC の文字列（YYYY-MM-DDTHH:MM:SSZ）で保存し、表示だけ JST にする。
- 二重予約は、取引（BEGIN IMMEDIATE）と DB の一意索引（40-booking.sql）の両方で防ぐ。
- 採点には触れない。
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from dataclasses import dataclass

from n1.booking.zoom import normalize_zoom_url
from n1.contracts import Forbidden, InvalidRequest, NotFound, StateConflict
from n1.core import canonical
from n1.core.db import new_id

FORMATS = ("presentation", "interview")
JST = dt.timezone(dt.timedelta(hours=9), "JST")
JOIN_LEAD = dt.timedelta(minutes=10)  # 開始のこの時間前から Join を押せる
MAX_SLOTS_PER_BATCH = 200
MIN_SLOT_MINUTES, MAX_SLOT_MINUTES, MAX_BREAK_MINUTES = 5, 120, 60
_FMT = "%Y-%m-%dT%H:%M:%SZ"


def utcnow() -> dt.datetime:
    """現在時刻（UTC）。テストでは差し替える。"""
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def _audit(conn: sqlite3.Connection, actor_id: str, action: str, target: str, payload: dict, moment: str) -> None:
    """予約の変更を、既存の監査記録（audit_events）に同じ取引で残す。"""
    conn.execute(
        "INSERT INTO audit_events(event_id, actor_id, action, target, payload_json, server_time_utc) VALUES (?,?,?,?,?,?)",
        (new_id("ev_"), actor_id, action, target, canonical.dumps(payload).decode(), moment),
    )


def to_utc_text(value: dt.datetime) -> str:
    return value.astimezone(dt.timezone.utc).strftime(_FMT)


def from_utc_text(text: str) -> dt.datetime:
    return dt.datetime.strptime(text, _FMT).replace(tzinfo=dt.timezone.utc)


def parse_jst_local(text: str) -> dt.datetime:
    """<input type=datetime-local> の値（例 2026-12-24T10:00）を JST の日時として読む。"""
    try:
        naive = dt.datetime.fromisoformat((text or "").strip())
    except ValueError as exc:
        raise InvalidRequest("datetime") from exc
    if naive.tzinfo is not None:
        raise InvalidRequest("datetime")
    return naive.replace(tzinfo=JST)


def format_range_jst(starts_at_utc: str, ends_at_utc: str) -> str:
    s, e = from_utc_text(starts_at_utc).astimezone(JST), from_utc_text(ends_at_utc).astimezone(JST)
    return f"{s:%Y-%m-%d %H:%M}–{e:%H:%M} JST"


@dataclass(frozen=True)
class Slot:
    slot_id: str
    course_id: str
    format: str
    starts_at_utc: str
    ends_at_utc: str
    zoom_url: str
    reservation_id: str | None = None
    attempt_id: str | None = None
    student_id: str | None = None
    student_name: str | None = None
    had_reservation: int = 0  # 解除済みを含め、予約が一度でもあった枠は消せない

    @property
    def is_booked(self) -> bool:
        return self.reservation_id is not None


_SLOT_SELECT = (
    "SELECT s.slot_id, s.course_id, s.format, s.starts_at_utc, s.ends_at_utc, s.zoom_url,"
    " r.reservation_id, r.attempt_id, r.student_id, u.display_name AS student_name,"
    " EXISTS(SELECT 1 FROM booking_reservations h WHERE h.slot_id=s.slot_id) AS had_reservation"
    " FROM booking_slots s"
    " LEFT JOIN booking_reservations r ON r.slot_id=s.slot_id AND r.released_at_utc IS NULL"
    " LEFT JOIN users u ON u.user_id=r.student_id"
)


def _slot(row: sqlite3.Row) -> Slot:
    return Slot(**{k: row[k] for k in row.keys()})


def _is_professor(conn: sqlite3.Connection, course_id: str, user_id: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM enrollments WHERE course_id=? AND user_id=? AND role='professor'", (course_id, user_id)
    ).fetchone() is not None


def professor_courses(conn: sqlite3.Connection, user_id: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT c.course_id, c.title FROM courses c JOIN enrollments e ON e.course_id=c.course_id"
        " AND e.user_id=? AND e.role='professor' ORDER BY c.course_id", (user_id,)
    ).fetchall()


# ---------------------------------------------------------------- 教授：枠

def plan_slots(range_start: dt.datetime, range_end: dt.datetime, slot_minutes: int, break_minutes: int) -> list[tuple[dt.datetime, dt.datetime]]:
    """範囲を、1 枠の長さと休憩で区切る。範囲に収まらない端の枠は作らない。"""
    if not (MIN_SLOT_MINUTES <= slot_minutes <= MAX_SLOT_MINUTES) or not (0 <= break_minutes <= MAX_BREAK_MINUTES):
        raise InvalidRequest("slot length")
    if range_end <= range_start:
        raise InvalidRequest("range")
    length, gap = dt.timedelta(minutes=slot_minutes), dt.timedelta(minutes=break_minutes)
    out, cursor = [], range_start
    while cursor + length <= range_end:
        out.append((cursor, cursor + length))
        if len(out) > MAX_SLOTS_PER_BATCH:
            raise InvalidRequest("too many slots")
        cursor += length + gap
    if not out:
        raise InvalidRequest("range too short")
    return out


def create_slots(conn: sqlite3.Connection, course_id: str, professor_id: str, *, format: str, range_start: dt.datetime,
                 range_end: dt.datetime, slot_minutes: int, break_minutes: int, zoom_url: str,
                 now: dt.datetime | None = None) -> list[str]:
    if not _is_professor(conn, course_id, professor_id):
        raise Forbidden("professor only")
    if format not in FORMATS:
        raise InvalidRequest("format")
    try:
        link = normalize_zoom_url(zoom_url)
    except ValueError as exc:
        raise InvalidRequest("zoom_url") from exc
    planned = plan_slots(range_start, range_end, slot_minutes, break_minutes)
    ids = []
    conn.execute("BEGIN IMMEDIATE")
    try:
        moment = to_utc_text(now or utcnow())  # 書き込みロックを取ってから時刻を読む
        if to_utc_text(planned[0][0]) <= moment:
            raise InvalidRequest("past")
        # 同じ教授の既存の枠と時間帯が重なる枠は作れない（枠 ID の一意性では防げない）
        for start, end in planned:
            if conn.execute("SELECT 1 FROM booking_slots WHERE created_by=? AND starts_at_utc<? AND ends_at_utc>?",
                            (professor_id, to_utc_text(end), to_utc_text(start))).fetchone():
                raise StateConflict("slot overlaps")
        for start, end in planned:
            slot_id = new_id("slot_")
            conn.execute(
                "INSERT INTO booking_slots(slot_id, course_id, format, starts_at_utc, ends_at_utc, zoom_url, created_by)"
                " VALUES (?,?,?,?,?,?,?)",
                (slot_id, course_id, format, to_utc_text(start), to_utc_text(end), link, professor_id),
            )
            ids.append(slot_id)
            _audit(conn, professor_id, "booking.slot_created", slot_id,
                   {"course_id": course_id, "format": format, "starts_at_utc": to_utc_text(start),
                    "ends_at_utc": to_utc_text(end), "has_zoom_url": bool(link)}, moment)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return ids


def _professor_slot(conn: sqlite3.Connection, slot_id: str, professor_id: str) -> Slot:
    row = conn.execute(_SLOT_SELECT + " WHERE s.slot_id=?", (slot_id,)).fetchone()
    if row is None:
        raise NotFound("slot")
    slot = _slot(row)
    if not _is_professor(conn, slot.course_id, professor_id):
        raise Forbidden("professor only")
    return slot


def set_zoom_url(conn: sqlite3.Connection, slot_id: str, professor_id: str, zoom_url: str) -> None:
    try:
        link = normalize_zoom_url(zoom_url)
    except ValueError as exc:
        raise InvalidRequest("zoom_url") from exc
    conn.execute("BEGIN IMMEDIATE")
    try:
        old = _professor_slot(conn, slot_id, professor_id)
        conn.execute("UPDATE booking_slots SET zoom_url=? WHERE slot_id=?", (link, slot_id))
        _audit(conn, professor_id, "booking.slot_link_changed", slot_id,
               {"had_zoom_url": bool(old.zoom_url), "has_zoom_url": bool(link),
                "changed": old.zoom_url != link}, to_utc_text(utcnow()))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def delete_slot(conn: sqlite3.Connection, slot_id: str, professor_id: str) -> None:
    """予約のない枠だけを消せる。"""
    conn.execute("BEGIN IMMEDIATE")
    try:
        slot = _professor_slot(conn, slot_id, professor_id)
        # 解除済みの予約も履歴として残す（外部キー）ので、予約が一度でもあった枠は消さない
        if slot.is_booked or conn.execute(
                "SELECT 1 FROM booking_reservations WHERE slot_id=?", (slot_id,)).fetchone() is not None:
            raise StateConflict("slot has reservations")
        conn.execute("DELETE FROM booking_slots WHERE slot_id=?", (slot_id,))
        _audit(conn, professor_id, "booking.slot_deleted", slot_id,
               {"course_id": slot.course_id, "starts_at_utc": slot.starts_at_utc, "ends_at_utc": slot.ends_at_utc},
               to_utc_text(utcnow()))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def schedule_for_professor(conn: sqlite3.Connection, professor_id: str) -> list[Slot]:
    rows = conn.execute(
        _SLOT_SELECT + " JOIN enrollments e ON e.course_id=s.course_id AND e.user_id=? AND e.role='professor'"
        " ORDER BY s.starts_at_utc, s.slot_id", (professor_id,)
    ).fetchall()
    return [_slot(r) for r in rows]


# ---------------------------------------------------------------- 学生：予約

def _owned_attempt(conn: sqlite3.Connection, attempt_id: str, student_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT attempt_id, course_id, student_id FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
    if row is None:
        raise NotFound("attempt")
    if row["student_id"] != student_id:
        raise Forbidden("owner only")
    return row


def open_slots(conn: sqlite3.Connection, course_id: str, *, now: dt.datetime | None = None) -> list[Slot]:
    """開始前で、まだ誰も予約していない枠。"""
    rows = conn.execute(
        _SLOT_SELECT + " WHERE s.course_id=? AND s.starts_at_utc>? AND r.reservation_id IS NULL"
        " ORDER BY s.starts_at_utc, s.slot_id", (course_id, to_utc_text(now or utcnow()))
    ).fetchall()
    return [_slot(r) for r in rows]


def current_reservation(conn: sqlite3.Connection, attempt_id: str) -> Slot | None:
    row = conn.execute(_SLOT_SELECT + " WHERE r.attempt_id=? AND r.released_at_utc IS NULL", (attempt_id,)).fetchone()
    return _slot(row) if row else None


def reserve(conn: sqlite3.Connection, attempt_id: str, student_id: str, slot_id: str, *,
            now: dt.datetime | None = None) -> Slot:
    """枠を予約する。すでに予約があれば、開始前に限り付け替える（古い予約は解除として残す）。

    2 人が同時に同じ枠を選ぶと、一方だけが成功し、もう一方は StateConflict になる。
    """
    attempt = _owned_attempt(conn, attempt_id, student_id)
    conn.execute("BEGIN IMMEDIATE")
    try:
        moment = to_utc_text(now or utcnow())  # 書き込みロックを取ってから時刻を読む
        slot_row = conn.execute("SELECT * FROM booking_slots WHERE slot_id=?", (slot_id,)).fetchone()
        if slot_row is None or slot_row["course_id"] != attempt["course_id"]:
            raise NotFound("slot")
        if slot_row["starts_at_utc"] <= moment:
            raise StateConflict("slot started")
        existing = current_reservation(conn, attempt_id)
        if existing is not None:
            if existing.slot_id == slot_id:
                conn.execute("COMMIT")
                return existing
            if existing.starts_at_utc <= moment:
                raise StateConflict("reservation started")
            conn.execute("UPDATE booking_reservations SET released_at_utc=? WHERE reservation_id=?", (moment, existing.reservation_id))
            _audit(conn, student_id, "booking.reservation_released", existing.reservation_id,
                   {"attempt_id": attempt_id, "slot_id": existing.slot_id, "reason": "changed"}, moment)
        reservation_id = new_id("res_")
        try:
            conn.execute(
                "INSERT INTO booking_reservations(reservation_id, slot_id, attempt_id, student_id, reserved_at_utc)"
                " VALUES (?,?,?,?,?)", (reservation_id, slot_id, attempt_id, student_id, moment),
            )
        except sqlite3.IntegrityError as exc:
            raise StateConflict("slot taken") from exc
        _audit(conn, student_id, "booking.reserved", reservation_id,
               {"attempt_id": attempt_id, "slot_id": slot_id}, moment)
        booked = current_reservation(conn, attempt_id)  # 取引の中で返す枠を決める
        assert booked is not None
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return booked


def cancel(conn: sqlite3.Connection, attempt_id: str, student_id: str, *, now: dt.datetime | None = None) -> None:
    _owned_attempt(conn, attempt_id, student_id)
    conn.execute("BEGIN IMMEDIATE")
    try:
        moment = to_utc_text(now or utcnow())  # 書き込みロックを取ってから時刻を読む
        existing = current_reservation(conn, attempt_id)
        if existing is None:
            raise NotFound("reservation")
        if existing.starts_at_utc <= moment:
            raise StateConflict("reservation started")
        conn.execute("UPDATE booking_reservations SET released_at_utc=? WHERE reservation_id=?", (moment, existing.reservation_id))
        _audit(conn, student_id, "booking.reservation_released", existing.reservation_id,
               {"attempt_id": attempt_id, "slot_id": existing.slot_id, "reason": "cancelled"}, moment)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


# ---------------------------------------------------------------- 当日

def can_join(slot: Slot, *, now: dt.datetime | None = None) -> bool:
    """開始の JOIN_LEAD 前から、終了まで。"""
    moment = now or utcnow()
    return from_utc_text(slot.starts_at_utc) - JOIN_LEAD <= moment < from_utc_text(slot.ends_at_utc)


def can_change(slot: Slot, *, now: dt.datetime | None = None) -> bool:
    return from_utc_text(slot.starts_at_utc) > (now or utcnow())
