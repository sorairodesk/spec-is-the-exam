"""正規 JSON（interfaces.md §1）。

UTF-8、キーはコードポイント順、区切りは , と :、末尾改行なし。
float は ValueError、Fraction は {"num","den"}、date は YYYY-MM-DD の文字列。
文字列（キーを含む）の CRLF・CR は直列化の前に LF へ直す（§9.1・§9.2）。
"""

from __future__ import annotations

import datetime
import hashlib
import json
from enum import Enum
from fractions import Fraction
from typing import Any


def _lf(text: str) -> str:
    """文字列中の CRLF と CR を LF へ直す（interfaces.md §9.1・§9.2。直列化の前に行う）。"""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def normalize(obj: Any) -> Any:
    if isinstance(obj, Enum):
        return normalize(obj.value)
    if isinstance(obj, str):
        return _lf(obj)
    if obj is None or isinstance(obj, bool):
        return obj
    if isinstance(obj, int):
        return int(obj)
    if isinstance(obj, float):
        raise ValueError("float は正規 JSON に入れられない（整数か {num, den} を使う）")
    if isinstance(obj, Fraction):
        return {"num": obj.numerator, "den": obj.denominator}
    if isinstance(obj, datetime.datetime):
        raise ValueError("datetime は正規 JSON に入れられない（UTC の ISO 文字列にして渡す）")
    if isinstance(obj, datetime.date):
        return obj.isoformat()
    if isinstance(obj, dict):
        out = {}
        for key, value in obj.items():
            if not isinstance(key, str):
                raise ValueError(f"キーは文字列だけ: {key!r}")
            key = _lf(key)
            if key in out:
                raise ValueError(f"改行の正規化でキーが重複: {key!r}")
            out[key] = normalize(value)
        return out
    if isinstance(obj, (list, tuple)):
        return [normalize(v) for v in obj]
    raise TypeError(f"正規 JSON にできない型: {type(obj).__name__}")


def dumps(obj: Any) -> bytes:
    return json.dumps(
        normalize(obj),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def sha256(obj: Any) -> str:
    return hashlib.sha256(dumps(obj)).hexdigest()
