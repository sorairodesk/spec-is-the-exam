"""正規 JSON（interfaces.md §1）の小さな実装。L0 の資産ハッシュ用。

L7 が src/n1/core/canonical.py との一致を検収する。規則:
  UTF-8、キーはコードポイント順、区切りは ',' と ':'、末尾改行なし、
  数は整数か {"num","den"}（既約、den>0）、float は ValueError、
  None は null、タプルは配列、date は "YYYY-MM-DD"。
  文字列（値とキー）の CRLF と CR は、直列化の前に LF へ直す（interfaces §9.2）。
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from fractions import Fraction


def _lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _norm(obj):
    if obj is None or isinstance(obj, bool):
        return obj
    if isinstance(obj, str):
        return _lf(obj)
    if isinstance(obj, float):
        raise ValueError("float is not allowed in canonical JSON")
    if isinstance(obj, int):
        return obj
    if isinstance(obj, Fraction):
        return {"num": obj.numerator, "den": obj.denominator}
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, (list, tuple)):
        return [_norm(v) for v in obj]
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if not isinstance(k, str):
                raise ValueError("keys must be str")
            key = _lf(k)
            if key in out:
                raise ValueError("keys collide after newline normalization: %r" % key)
            out[key] = _norm(v)
        return out
    raise ValueError(f"unsupported type: {type(obj).__name__}")


def dumps(obj) -> bytes:
    text = json.dumps(
        _norm(obj),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return text.encode("utf-8")


def sha256(obj) -> str:
    return hashlib.sha256(dumps(obj)).hexdigest()
