"""M1 判断ログ（設計 §4 M1）。

4欄（サーバー日時、R 参照を含む理由、捨てた具体案、代償）がそろって確定する。
サーバー日時は利用者から受け取らず、確定のときにサーバーが付ける。
捨てた具体案に「なし」のような中身のない値は認めない。
初期設計（P1）と方針転換（P2）に各1件が最低限（P1 は凍結の証拠として L1 が確かめる）。
"""

from __future__ import annotations

import json
import re
import unicodedata

from n1.contracts import InvalidRequest

INPUT_FIELDS = ("reason", "rejected_alternative", "cost")
_REQ_REF = re.compile(r"(?<![A-Za-z0-9])R\d+(?![0-9])")
# 「なし」と同じ扱いにする値（NFKC・空白除去・casefold の後で比べる）
_EMPTY_ALTERNATIVES = {
    "なし", "無し", "特になし", "特に無し", "ありません", "ない", "無い",
    "none", "nothing", "n/a", "na", "nil", "null", "-", "--", "ー", "―", "なし。", "特になし。",
}
_MAX_LEN = 4000


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).casefold()


def normalize_text(text: str) -> str:
    """比較用に正規化した文字列（NFKC・空白除去・casefold）。"""
    return _norm(text)


def is_empty_value(text: str) -> bool:
    """「なし」と同じ扱いにする、中身のない値か。"""
    return _norm(text) in {_norm(x) for x in _EMPTY_ALTERNATIVES}


def unknown_requirement_refs(reason: str, known_requirements: set) -> list[str]:
    """理由の本文の R の ID のうち、known_requirements（台帳の要件 ID）にないもの。"""
    return [r for r in requirement_refs(reason) if r not in known_requirements]


def requirement_refs(reason: str) -> list[str]:
    """理由の本文に出る R の ID（出た順、重複なし）。"""
    seen = []
    for m in _REQ_REF.finditer(unicodedata.normalize("NFKC", reason)):
        if m.group() not in seen:
            seen.append(m.group())
    return seen


def missing_fields(body: dict) -> list[str]:
    """確定に足りない欄（入力の3欄。サーバー日時は確定時に付く）。"""
    out = []
    for key in INPUT_FIELDS:
        value = body.get(key)
        if not isinstance(value, str) or not value.strip():
            out.append(key)
    return out


def problems(body: dict, *, known_requirements: set | None = None) -> list[str]:
    """確定できない理由の一覧（空なら確定できる）。"""
    if not isinstance(body, dict):
        return ["本文は JSON オブジェクト"]
    out = [f"{k} が空" for k in missing_fields(body)]
    for key in INPUT_FIELDS:
        value = body.get(key)
        if isinstance(value, str) and len(value) > _MAX_LEN:
            out.append(f"{key} が長すぎる（{_MAX_LEN} 文字まで）")
    reason = body.get("reason")
    if isinstance(reason, str) and reason.strip():
        refs = requirement_refs(reason)
        if not refs:
            out.append("reason に要件 ID（R1 など）の参照が要る")
        elif known_requirements is not None:
            unknown = [r for r in refs if r not in known_requirements]
            if unknown:
                out.append("reason が仕様にない要件を参照している: " + "、".join(unknown))
    alt = body.get("rejected_alternative")
    if isinstance(alt, str) and alt.strip() and _norm(alt) in {_norm(x) for x in _EMPTY_ALTERNATIVES}:
        out.append("rejected_alternative は捨てた具体案を書く（「なし」は不可）")
    extra = set(body) - set(INPUT_FIELDS) - {"server_time_utc", "requirement_refs"}
    if extra:
        out.append(f"未知のキー: {sorted(extra)}")
    return out


def validate(body: dict, *, known_requirements: set | None = None) -> dict:
    """確定できる入力なら、保存する値（requirement_refs を含む）を返す。できなければ 422。

    利用者が送った server_time_utc・requirement_refs は使わない（サーバーが決める）。
    """
    found = problems(body, known_requirements=known_requirements)
    if found:
        raise InvalidRequest("判断ログを確定できない: " + "／".join(found))
    return {
        "reason": body["reason"],
        "rejected_alternative": body["rejected_alternative"],
        "cost": body["cost"],
        "requirement_refs": requirement_refs(body["reason"]),
    }


def row_to_dict(row) -> dict:
    refs = row["requirement_refs"]
    try:
        refs = json.loads(refs) if refs else []
    except ValueError:
        refs = []
    return {
        "decision_id": row["decision_id"],
        "attempt_id": row["attempt_id"],
        "phase": row["phase"],
        "reason": row["reason"],
        "requirement_refs": refs,
        "rejected_alternative": row["rejected_alternative"],
        "cost": row["cost"],
        "server_time_utc": row["server_time_utc"],
    }
