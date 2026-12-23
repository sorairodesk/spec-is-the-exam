"""教材の英語の表示（interfaces §9.11）。表示だけに使い、送る値・保存する値・採点に渡す値は原文のまま。

訳は materials/display に 2 つある。
- en-student.json：公開後に学生へ見せてよいもの。
- en-staff.json：職員だけ。学生の画面から読まない（student_text は staff の表を開かない）。

引き方は、原文の文字列の UTF-8 の SHA-256。一致しなければ原文を返す（訳が無い、ファイルが無い、壊れている）。
訳もそのまま返すだけで、HTML のエスケープは呼び出し側が行う。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

DISPLAY_DIR = Path(__file__).resolve().parents[3] / "materials" / "display"
STUDENT_FILE = "en-student.json"
STAFF_FILE = "en-staff.json"

_cache: dict[str, dict[str, str]] = {}


def _load(name: str) -> dict[str, str]:
    """ファイルを初めて使うときだけ読む。読めなければ空の表（原文を出す）。"""
    key = f"{DISPLAY_DIR}/{name}"
    table = _cache.get(key)
    if table is None:
        table = {}
        try:
            data = json.loads((DISPLAY_DIR / name).read_text(encoding="utf-8"))
            entries = data.get("entries")
            if not isinstance(entries, list):
                raise ValueError("entries is not a list")
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                sha, text = entry.get("source_sha256"), entry.get("text")
                if isinstance(sha, str) and isinstance(text, str) and text:
                    table.setdefault(sha, text)
        except (OSError, ValueError, AttributeError, TypeError):
            table = {}
        _cache[key] = table
    return table


def clear_cache() -> None:
    _cache.clear()


def _sha(original: str) -> str:
    return hashlib.sha256(original.encode("utf-8")).hexdigest()


def student_text(original: Any) -> Any:
    """学生の画面用。学生用の訳だけを引く（職員用の表は開かない）。文字列でなければそのまま返す。"""
    if not isinstance(original, str) or not original:
        return original
    return _load(STUDENT_FILE).get(_sha(original), original)


def staff_text(original: Any) -> Any:
    """教授の画面用。職員用の訳を先に、なければ学生用の訳を引く。"""
    if not isinstance(original, str) or not original:
        return original
    digest = _sha(original)
    return _load(STAFF_FILE).get(digest) or _load(STUDENT_FILE).get(digest, original)
