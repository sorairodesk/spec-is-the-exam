"""multipart/form-data の本文を読む（interfaces §9.8 の「HTTP の本文」）。標準ライブラリだけで書き、cgi は使わない。

ブラウザの送る形（RFC 7578）だけを受け付ける。行の区切りは CRLF。壊れた本文は InvalidRequest（422）にする。
filename は送られたまま返す。フォルダのアップロード（webkitdirectory）では `src/pkg/a.py` のような相対パスが入る。
パスの検査（絶対パス・`..` など）は取り込み（L3 の intake）が行う。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import unquote

from n1.contracts import InvalidRequest

# RFC 2046 の boundary に使える文字（末尾の空白は不可）。長さは 1〜70。
_BOUNDARY = re.compile(r"^[0-9A-Za-z'()+_,\-./:=? ]{0,69}[0-9A-Za-z'()+_,\-./:=?]$")
_CRLF = b"\r\n"


@dataclass(frozen=True)
class Part:
    name: str
    filename: str | None  # ファイルでない欄は None
    content_type: str | None  # 部分の Content-Type がなければ None
    data: bytes


def _split_params(value: str) -> tuple[str, dict[str, str]]:
    """`form-data; name="a"; filename="b"` を ("form-data", {name, filename}) に分ける。

    引用符の中はブラウザの送り方（HTML の仕様：`"` と改行は %22・%0D・%0A にする）に合わせ、
    次の `"` までをそのまま値にする。バックスラッシュは特別に扱わない（Windows のパスが壊れないように）。
    """
    head, _, rest = value.partition(";")
    params: dict[str, str] = {}
    i, n = 0, len(rest)
    while i < n:
        while i < n and rest[i] in " \t;":
            i += 1
        if i >= n:
            break
        eq = rest.find("=", i)
        if eq < 0:
            raise InvalidRequest("multipart の部分の見出しが壊れている")
        key = rest[i:eq].strip().lower()
        i = eq + 1
        if i < n and rest[i] == '"':
            end = rest.find('"', i + 1)
            if end < 0:
                raise InvalidRequest("multipart の部分の見出しの引用符が閉じていない")
            val = rest[i + 1:end]
            i = end + 1
            while i < n and rest[i] in " \t":
                i += 1
            if i < n and rest[i] != ";":  # 引用符の後ろは ; か末尾だけ
                raise InvalidRequest("multipart の部分の見出しの引用符のあとが壊れている")
        else:
            end = rest.find(";", i)
            end = n if end < 0 else end
            val = rest[i:end].strip()
            i = end
        if not key or key in params:
            raise InvalidRequest("multipart の部分の見出しが壊れている")
        params[key] = val
    return head.strip().lower(), params


def _ext_value(value: str) -> str:
    """RFC 5987 の `UTF-8''%E3%81%82` を戻す。"""
    charset, sep, rest = value.partition("'")
    _, sep2, encoded = rest.partition("'")
    if not sep or not sep2 or charset.lower() != "utf-8":
        raise InvalidRequest("multipart の filename* が読めない")
    try:
        return unquote(encoded, encoding="utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise InvalidRequest("multipart の filename* が読めない") from exc


def boundary_of(content_type: str | None) -> bytes:
    """Content-Type から boundary を取り出す。multipart/form-data でない・boundary がない・不正なら 422。"""
    if not content_type:
        raise InvalidRequest("Content-Type がない（multipart/form-data が要る）")
    kind, params = _split_params(content_type)
    if kind != "multipart/form-data":
        raise InvalidRequest("Content-Type が multipart/form-data でない")
    boundary = params.get("boundary")
    if not boundary:
        raise InvalidRequest("multipart の boundary がない")
    if not _BOUNDARY.match(boundary):
        raise InvalidRequest("multipart の boundary が不正")
    return boundary.encode("ascii")


def _parse_headers(block: bytes) -> dict[str, str]:
    try:
        text = block.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InvalidRequest("multipart の部分の見出しが UTF-8 でない") from exc
    headers: dict[str, str] = {}
    for line in text.split("\r\n"):
        name, sep, value = line.partition(":")
        if not sep or not name.strip() or name != name.strip():
            raise InvalidRequest("multipart の部分の見出しが壊れている")
        key = name.lower()
        if key in headers:
            raise InvalidRequest("multipart の部分の見出しが重なっている")
        headers[key] = value.strip()
    return headers


def _make_part(headers: dict[str, str], data: bytes) -> Part:
    disposition = headers.get("content-disposition")
    if disposition is None:
        raise InvalidRequest("multipart の部分に Content-Disposition がない")
    kind, params = _split_params(disposition)
    if kind != "form-data":
        raise InvalidRequest("multipart の部分が form-data でない")
    name = params.get("name")
    if not name:
        raise InvalidRequest("multipart の部分に name がない")
    if "filename*" in params:
        filename: str | None = _ext_value(params["filename*"])
    else:
        filename = params.get("filename")
    return Part(name=name, filename=filename, content_type=headers.get("content-type"), data=data)


def parse(body: bytes, content_type: str | None) -> list[Part]:
    """本文を Part の列にする。順番は送られた順（同じ name の複数のファイルもその順）。"""
    boundary = boundary_of(content_type)
    dash = b"--" + boundary
    delim = _CRLF + dash
    # 先頭の区切り（前置きは許す。ブラウザは送らない）
    if body.startswith(dash):
        pos = len(dash)
    else:
        found = body.find(delim)
        if found < 0:
            raise InvalidRequest("multipart の本文に boundary がない")
        pos = found + len(delim)
    parts: list[Part] = []
    while True:
        if body.startswith(b"--", pos):
            # 終わりの区切り。`--` のあとは空白（transport padding）と CRLF か本文の末尾。
            # 付記（epilogue）は CRLF のあとだけ許し、無視する。
            end = pos + 2
            while end < len(body) and body[end] in b" \t":
                end += 1
            if end < len(body) and not body.startswith(_CRLF, end):
                raise InvalidRequest("multipart の終わりの区切りが壊れている")
            return parts
        # 区切りの行の末尾の空白（transport padding）は許す
        while pos < len(body) and body[pos] in b" \t":
            pos += 1
        if not body.startswith(_CRLF, pos):
            raise InvalidRequest("multipart の区切りの行が壊れている")
        pos += 2
        head_end = body.find(_CRLF + _CRLF, pos)
        if body.startswith(_CRLF, pos):
            headers: dict[str, str] = {}
            data_start = pos + 2
        elif head_end < 0:
            raise InvalidRequest("multipart の部分の見出しが終わっていない")
        else:
            headers = _parse_headers(body[pos:head_end])
            data_start = head_end + 4
        data_end = body.find(delim, data_start)
        if data_end < 0:
            raise InvalidRequest("multipart の本文が途中で切れている（終わりの boundary がない）")
        parts.append(_make_part(headers, body[data_start:data_end]))
        pos = data_end + len(delim)
