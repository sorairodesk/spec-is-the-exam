"""教授の閲覧・読了・準備と口頭の分数の記録（設計 §6.2・§7 M9、interfaces §9.16）。

    record_view(conn, attempt_id, *, professor_id) -> str
    record_reading(conn, attempt_id, *, kind, minutes=None, actor_id, request_id) -> dict
    reading_state(conn, attempt_id) -> dict
    reading_summary(conn, exam_version_id) -> dict
    timing_view(conn, attempt_id) -> dict           D2：公開→初回閲覧、初回閲覧→改訂提出

記録は別の表（professor_views・professor_readings）に追記するだけで、Attempt の revision・状態、点、M8、
M9 の分類と抽選、READY・FINAL の条件のどれにも使わない。FINAL のあとも記録できる。
"""

from __future__ import annotations

import datetime
import json
import sqlite3
from typing import Any

from n1.contracts import Forbidden, InvalidRequest, NotFound, StateConflict
from n1.core import attempts, canonical
from n1.core.db import new_id, utc_now
from n1.grading import m9

READ, PREP, ORAL = "read", "prep", "oral"
KINDS = (READ, PREP, ORAL)
MINUTES_MAX = 600
OPERATION = "reading.record"
READABLE = (m9.FLAG, m9.SAMPLE)


def scope(attempt_id: str) -> str:
    return f"reading:{attempt_id}"


def _require_professor(conn: sqlite3.Connection, att, user_id: str) -> None:
    if not attempts.is_course_professor(conn, att.course_id, user_id):
        raise Forbidden("閲覧・読了を記録できるのはコースの教授だけ")


def _write(conn: sqlite3.Connection, body):
    """取引の外なら BEGIN IMMEDIATE で囲む。外側の取引の中なら、その取引に載せる。"""
    if conn.in_transaction:
        return body()
    conn.execute("BEGIN IMMEDIATE")
    try:
        result = body()
        conn.execute("COMMIT")
        return result
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


# ---------------------------------------------------------------- 閲覧

def record_view(conn: sqlite3.Connection, attempt_id: str, *, professor_id: str) -> str:
    """教授がこの答案を初めて開いた時刻を返す。初回だけ記録し、開き直しても行は増えない。"""
    att = attempts.get_attempt(conn, attempt_id)
    _require_professor(conn, att, professor_id)

    def write() -> str:
        conn.execute(
            "INSERT OR IGNORE INTO professor_views(attempt_id, professor_id, first_viewed_at_utc) VALUES (?,?,?)",
            (attempt_id, professor_id, utc_now()),
        )
        return conn.execute(
            "SELECT first_viewed_at_utc FROM professor_views WHERE attempt_id=? AND professor_id=?",
            (attempt_id, professor_id),
        ).fetchone()["first_viewed_at_utc"]

    return _write(conn, write)


# ---------------------------------------------------------------- 読了・分数

def _check_minutes(kind: str, minutes: Any) -> int | None:
    if kind == READ:
        if minutes is not None:
            raise InvalidRequest("read には分数を付けない")
        return None
    if isinstance(minutes, bool) or not isinstance(minutes, int) or not 0 <= minutes <= MINUTES_MAX:
        raise InvalidRequest(f"minutes は 0〜{MINUTES_MAX} の整数")
    return minutes


def record_reading(
    conn: sqlite3.Connection,
    attempt_id: str,
    *,
    kind: str,
    minutes: int | None = None,
    actor_id: str,
    request_id: str,
) -> dict:
    """読了（read）、準備の分数（prep）、口頭の分数（oral）を記録する。

    同じ要求 ID の再送は保存済みの結果を返し（replayed）、本文が違えば 409。read は M9 で flag か
    sample_pool に分類したあとだけ。1 人の教授の read は 1 答案に 1 回だけ（2 回目以降は行を増やさない）。
    """
    if kind not in KINDS:
        raise InvalidRequest(f"kind は {', '.join(KINDS)} のどれか")
    value = _check_minutes(kind, minutes)
    if not isinstance(request_id, str) or not request_id:
        raise InvalidRequest("request_id が必要")
    att = attempts.get_attempt(conn, attempt_id)
    _require_professor(conn, att, actor_id)
    body_sha = canonical.sha256({"operation": OPERATION, "attempt_id": attempt_id, "kind": kind, "minutes": value})

    def write() -> dict:
        replay = attempts.find_replay(conn, scope(attempt_id), request_id, body_sha, actor_id=actor_id, operation=OPERATION)
        if replay is not None:
            return {**replay["response"], "replayed": True}
        if kind == READ:
            cls = m9.classification(conn, attempt_id)
            if not isinstance(cls, dict) or cls.get("category") not in READABLE:
                raise StateConflict("M9 で精読の対象に分類する前と、対象外の答案には読了を記録しない")
        existing = None
        if kind == READ:
            existing = conn.execute(
                "SELECT reading_id, recorded_at_utc FROM professor_readings"
                " WHERE attempt_id=? AND professor_id=? AND kind='read' ORDER BY rowid LIMIT 1",
                (attempt_id, actor_id)).fetchone()
        if existing is not None:
            response = {"reading_id": existing["reading_id"], "attempt_id": attempt_id, "kind": kind,
                        "minutes": None, "recorded_at_utc": existing["recorded_at_utc"]}
        else:
            reading_id, now = new_id("rd_"), utc_now()
            conn.execute(
                "INSERT INTO professor_readings(reading_id, attempt_id, professor_id, kind, minutes, recorded_at_utc)"
                " VALUES (?,?,?,?,?,?)", (reading_id, attempt_id, actor_id, kind, value, now))
            response = {"reading_id": reading_id, "attempt_id": attempt_id, "kind": kind, "minutes": value,
                        "recorded_at_utc": now}
        stored = {"response": response, "actor_id": actor_id, "operation": OPERATION}
        conn.execute("INSERT INTO idempotency(scope, request_id, body_sha, response_json) VALUES (?,?,?,?)",
                     (scope(attempt_id), request_id, body_sha, json.dumps(stored, ensure_ascii=False)))
        return {**response, "replayed": False}

    return _write(conn, write)


def _latest_minutes(conn: sqlite3.Connection, where: str, args: tuple) -> dict[tuple[str, str, str], int]:
    """(答案, 教授, 種類) ごとの最新の分数。"""
    out: dict[tuple[str, str, str], int] = {}
    rows = conn.execute(
        f"SELECT attempt_id, professor_id, kind, minutes FROM professor_readings WHERE kind IN ('prep','oral') AND {where}"
        " ORDER BY rowid", args)
    for r in rows:
        out[(r["attempt_id"], r["professor_id"], r["kind"])] = r["minutes"]
    return out


def reading_state(conn: sqlite3.Connection, attempt_id: str) -> dict:
    views = [dict(r) for r in conn.execute(
        "SELECT professor_id, first_viewed_at_utc FROM professor_views WHERE attempt_id=? ORDER BY first_viewed_at_utc, professor_id",
        (attempt_id,))]
    read_by = [r["professor_id"] for r in conn.execute(
        "SELECT DISTINCT professor_id FROM professor_readings WHERE attempt_id=? AND kind='read' ORDER BY professor_id",
        (attempt_id,))]
    minutes = _latest_minutes(conn, "attempt_id=?", (attempt_id,))
    return {
        "attempt_id": attempt_id,
        "viewed": bool(views),
        "views": views,
        "read": bool(read_by),
        "read_by": read_by,
        "prep_minutes": {p: m for (_, p, k), m in minutes.items() if k == PREP},
        "oral_minutes": {p: m for (_, p, k), m in minutes.items() if k == ORAL},
    }


def reading_summary(conn: sqlite3.Connection, exam_version_id: str) -> dict:
    ids = [r["attempt_id"] for r in conn.execute(
        "SELECT attempt_id FROM attempts WHERE exam_version_id=? ORDER BY attempt_id", (exam_version_id,))]
    counts = {m9.FLAG: 0, m9.SAMPLE: 0, m9.EXCLUDED: 0, "unclassified": 0}
    selected = 0
    for aid in ids:
        cls = m9.classification(conn, aid)
        if not isinstance(cls, dict) or cls.get("category") not in counts:
            counts["unclassified"] += 1
            continue
        counts[cls["category"]] += 1
        if cls["category"] == m9.SAMPLE and cls.get("selected"):
            selected += 1
    where = "attempt_id IN (SELECT attempt_id FROM attempts WHERE exam_version_id=?)"
    viewed = conn.execute(f"SELECT COUNT(DISTINCT attempt_id) FROM professor_views WHERE {where}", (exam_version_id,)).fetchone()[0]
    read = conn.execute(f"SELECT COUNT(DISTINCT attempt_id) FROM professor_readings WHERE kind='read' AND {where}",
                        (exam_version_id,)).fetchone()[0]
    minutes = _latest_minutes(conn, where, (exam_version_id,))

    def total(kind: str) -> tuple[int, int]:
        picked = [(a, m) for (a, _, k), m in minutes.items() if k == kind]
        return sum(m for _, m in picked), len({a for a, _ in picked})

    prep_total, prep_attempts = total(PREP)
    oral_total, oral_attempts = total(ORAL)
    return {
        "exam_version_id": exam_version_id,
        "attempts": len(ids),
        "flag": counts[m9.FLAG],
        "sample_pool": counts[m9.SAMPLE],
        "sample_selected": selected,
        "excluded": counts[m9.EXCLUDED],
        "unclassified": counts["unclassified"],
        "unique_viewed": viewed,
        "read": read,
        "prep_minutes_total": prep_total,
        "prep_attempts": prep_attempts,
        "oral_minutes_total": oral_total,
        "oral_attempts": oral_attempts,
    }


# ---------------------------------------------------------------- D2 経過

def _ts(text: str | None) -> datetime.datetime | None:
    if not text:
        return None
    try:
        dt = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=datetime.timezone.utc)


def _gap(start: str | None, end: str | None) -> int | None:
    a, b = _ts(start), _ts(end)
    if a is None or b is None or b < a:
        return None
    return int((b - a).total_seconds())


def _has_accommodation(text: str | None) -> bool:
    if not text:
        return False
    try:
        value = json.loads(text)
    except ValueError:
        return True
    return bool(value)


def timing_view(conn: sqlite3.Connection, attempt_id: str) -> dict:
    """D2：公開→初回閲覧と、初回閲覧→改訂提出（P2 の snapshot）を別々の秒数で返す。欠けていれば None。

    extended は、配慮の記録があるか、この試験版の最も早い締切より締切が後ろのとき真。配慮の中身は返さない。
    disrupted は、この答案に infra_error の Run が1つでもあれば真（延長とは別の印）。診断だけに使う P1 側の
    p2_contract の Run（§9.17）は数えない。
    並べ替えや順位には使わない。
    """
    att = conn.execute("SELECT exam_version_id, deadline_utc, accommodation_json FROM attempts WHERE attempt_id=?",
                       (attempt_id,)).fetchone()
    if att is None:
        raise NotFound("attempt が見つからない")
    view = conn.execute(
        "SELECT v.first_viewed_at_utc, r.released_at_utc FROM change_views v"
        " JOIN change_releases r ON r.change_release_id=v.change_release_id"
        " WHERE v.attempt_id=? ORDER BY v.first_viewed_at_utc LIMIT 1", (attempt_id,)).fetchone()
    p2 = conn.execute("SELECT created_at_utc FROM snapshots WHERE attempt_id=? AND phase='P2'", (attempt_id,)).fetchone()
    first_viewed = view["first_viewed_at_utc"] if view else None
    earliest = conn.execute("SELECT MIN(deadline_utc) FROM attempts WHERE exam_version_id=? AND deadline_utc IS NOT NULL",
                            (att["exam_version_id"],)).fetchone()[0]
    later = _gap(earliest, att["deadline_utc"]) if earliest and att["deadline_utc"] else None
    disrupted = conn.execute(
        "SELECT 1 FROM runs WHERE attempt_id=? AND status='infra_error'"
        " AND NOT (purpose='p2_contract' AND IFNULL(phase, '')='P1') LIMIT 1", (attempt_id,)).fetchone()
    return {
        "release_to_first_view_seconds": _gap(view["released_at_utc"], first_viewed) if view else None,
        "first_view_to_revision_seconds": _gap(first_viewed, p2["created_at_utc"]) if p2 else None,
        "extended": _has_accommodation(att["accommodation_json"]) or bool(later),
        "disrupted": disrupted is not None,
    }
