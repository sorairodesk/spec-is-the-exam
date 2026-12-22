"""マニフェスト n1.manifest/v1（interfaces.md §5、設計 §3.1）。

manifest_sha256 は本体（entries/rules/m9/grading/runner と manifest_schema）の正規 JSON の SHA。
承認メタデータ（approved_by・approved_at_utc）は外枠で、ハッシュに入れない。
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any, Callable, Mapping, Optional

from n1.contracts import (
    MANIFEST_SCHEMA,
    ExamVersion,
    Forbidden,
    InvalidRequest,
    NotFound,
    Problem,
    StateConflict,
    Visibility,
)
from n1.core import canonical
from n1.core.attempts import is_course_professor
from n1.core.db import new_id, utc_now

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_ENTRY_KEYS = ("item_id", "version", "immutable_ref", "sha256", "visibility")
_BODY_KEYS = ("manifest_schema", "entries", "rules", "m9", "grading", "runner")
_RULES_KEYS = ("ruleset_version", "dictionary_version", "m8_format_rule_ids", "m8_threshold_points", "delta_flag_low", "delta_note_high")
_M9_KEYS = ("algorithm", "python_version", "min_k", "rate", "order", "later_batch_rule")
_GRADING_KEYS = ("p1", "p2", "rounding")
_RUNNER_KEYS = ("image_digest", "limits_id", "scorer_commit")

Resolver = Callable[[str], Optional[bytes]]


def build(entries: list[Mapping], rules: Mapping, m9: Mapping, grading: Mapping, runner: Mapping) -> dict:
    """マニフェスト本体を作る。entries は item_id 順に並べ、重複は ValueError。"""
    seen: set[str] = set()
    out_entries = []
    for entry in entries:
        item_id = entry.get("item_id")
        if item_id in seen:
            raise ValueError(f"item_id が重複: {item_id}")
        seen.add(item_id)
        out_entries.append(dict(entry))
    out_entries.sort(key=lambda e: str(e.get("item_id")))
    body = {
        "manifest_schema": MANIFEST_SCHEMA,
        "entries": out_entries,
        "rules": dict(rules),
        "m9": dict(m9),
        "grading": dict(grading),
        "runner": dict(runner),
    }
    canonical.dumps(body)  # float などの混入をここで検出（ValueError）
    return body


def manifest_sha(manifest: Mapping) -> str:
    body = {key: manifest[key] for key in _BODY_KEYS if key in manifest}
    return canonical.sha256(body)


def public_view(manifest: Mapping) -> dict:
    """学生向け: staff の資産と、その SHA を含まない写し。"""
    out = {key: manifest[key] for key in _BODY_KEYS if key in manifest and key != "runner"}
    out["entries"] = [dict(e) for e in manifest.get("entries", []) if e.get("visibility") == Visibility.PUBLIC.value]
    return out


def verify(manifest: Mapping, resolver: Resolver | None = None) -> list[Problem]:
    """存在・ハッシュ・組合せを検証する。resolver(immutable_ref) は実バイトか None（欠落）を返す。"""
    problems: list[Problem] = []

    def add(code: str, item: str | None, message: str) -> None:
        problems.append(Problem(code, item, message))

    if manifest.get("manifest_schema") != MANIFEST_SCHEMA:
        add("schema", None, f"manifest_schema が {MANIFEST_SCHEMA} ではない")
    for key in _BODY_KEYS:
        if key not in manifest:
            add("missing_key", None, f"{key} がない")
    for section, keys in (("rules", _RULES_KEYS), ("m9", _M9_KEYS), ("grading", _GRADING_KEYS), ("runner", _RUNNER_KEYS)):
        value = manifest.get(section)
        if isinstance(value, Mapping):
            for key in keys:
                if key not in value:
                    add("missing_key", None, f"{section}.{key} がない")
        elif section in manifest:
            add("bad_type", None, f"{section} がオブジェクトではない")
    grading = manifest.get("grading")
    if isinstance(grading, Mapping) and grading.get("p1") is not None and grading.get("p2") is not None:
        if grading["p1"] + grading["p2"] != 100:
            add("grading_total", None, "p1 + p2 が 100 ではない")

    try:
        canonical.dumps({key: manifest[key] for key in _BODY_KEYS if key in manifest})
    except (ValueError, TypeError) as exc:
        add("not_canonical", None, str(exc))

    seen: set[str] = set()
    entries = manifest.get("entries")
    if not isinstance(entries, list):
        if "entries" in manifest:
            add("bad_type", None, "entries が配列ではない")
        entries = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            add("bad_entry", None, "entries の要素がオブジェクトではない")
            continue
        item_id = entry.get("item_id")
        missing = [k for k in _ENTRY_KEYS if k not in entry]
        if missing:
            add("bad_entry", item_id, f"キーがない: {missing}")
            continue
        if not isinstance(item_id, str) or not item_id:
            add("bad_entry", None, "item_id が空")
            continue
        if item_id in seen:
            add("duplicate", item_id, "item_id が重複")
        seen.add(item_id)
        if entry["visibility"] not in {v.value for v in Visibility}:
            add("bad_visibility", item_id, f"visibility が不正: {entry['visibility']!r}")
        if not isinstance(entry["sha256"], str) or not _HEX64.match(entry["sha256"]):
            add("bad_sha", item_id, "sha256 が 64 桁の小文字 16 進ではない")
            continue
        if resolver is not None:
            data = resolver(entry["immutable_ref"])
            if data is None:
                add("missing_asset", item_id, f"資産が見つからない: {entry['immutable_ref']}")
            else:
                import hashlib

                if hashlib.sha256(data).hexdigest() != entry["sha256"]:
                    add("sha_mismatch", item_id, "実バイトの SHA-256 が一致しない")
    return problems


def _load(conn: sqlite3.Connection, exam_version_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM exam_versions WHERE exam_version_id=?", (exam_version_id,)).fetchone()
    if row is None:
        raise NotFound("ExamVersion が見つからない")
    return row


def _to_exam_version(row: sqlite3.Row) -> ExamVersion:
    return ExamVersion(
        exam_version_id=row["exam_version_id"],
        course_id=row["course_id"],
        manifest_schema=row["manifest_schema"],
        manifest_sha256=row["manifest_sha256"],
        approved_by=row["approved_by"],
        approved_at_utc=row["approved_at_utc"],
        selected_card=row["selected_card"],
        manifest=json.loads(row["manifest_json"]),
    )


def get_exam_version(conn: sqlite3.Connection, exam_version_id: str) -> ExamVersion:
    return _to_exam_version(_load(conn, exam_version_id))


def register(conn: sqlite3.Connection, *, exam_version_id: str, course_id: str, manifest: Mapping, selected_card: str) -> ExamVersion:
    """未承認の ExamVersion 行を作る（interfaces.md §7 にない補助。approve の前提）。"""
    if selected_card not in ("C2", "C1", "C6"):
        raise InvalidRequest("selected_card が不正")
    try:
        text = canonical.dumps(manifest).decode("utf-8")
        sha = manifest_sha(manifest)
    except (ValueError, TypeError) as exc:
        raise InvalidRequest(str(exc)) from exc
    try:
        conn.execute(
            "INSERT INTO exam_versions(exam_version_id, course_id, manifest_schema, manifest_sha256, manifest_json, selected_card)"
            " VALUES (?,?,?,?,?,?)",
            (exam_version_id, course_id, manifest.get("manifest_schema", ""), sha, text, selected_card),
        )
    except sqlite3.IntegrityError as exc:
        raise InvalidRequest(f"ExamVersion を登録できない: {exc}") from exc
    return get_exam_version(conn, exam_version_id)


def approve(conn: sqlite3.Connection, exam_version_id: str, approver: str, *, resolver: Resolver | None = None) -> ExamVersion:
    """教授が承認する。承認メタデータはハッシュの外。resolver を渡すと全件を検証してから承認する。"""
    if conn.in_transaction:
        raise RuntimeError("approve は取引の外から呼ぶ")
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = _load(conn, exam_version_id)
        if not is_course_professor(conn, row["course_id"], approver):
            raise Forbidden("承認できるのはこのコースの教授だけ")
        if row["approved_by"] is not None:
            raise StateConflict("承認済み")
        manifest = json.loads(row["manifest_json"])
        if manifest_sha(manifest) != row["manifest_sha256"]:
            raise InvalidRequest("保存したマニフェストの SHA が一致しない")
        problems = verify(manifest, resolver)
        if problems:
            raise InvalidRequest("マニフェストの検証に失敗: " + "; ".join(f"{p.code}:{p.item_id}" for p in problems))
        now = utc_now()
        conn.execute(
            "UPDATE exam_versions SET approved_by=?, approved_at_utc=? WHERE exam_version_id=?",
            (approver, now, exam_version_id),
        )
        conn.execute(
            "INSERT INTO audit_events(event_id, actor_id, action, target, payload_json, server_time_utc) VALUES (?,?,?,?,?,?)",
            (new_id("ev_"), approver, "exam_version.approve", exam_version_id, canonical.dumps({"manifest_sha256": row["manifest_sha256"]}).decode(), now),
        )
        result = _to_exam_version(_load(conn, exam_version_id))
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
    return result
