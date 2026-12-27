"""Zoom の会議リンクの検査。貼れるのは https の zoom.us とそのサブドメインだけ。"""

from __future__ import annotations

from urllib.parse import urlsplit

MAX_URL_CHARS = 500


def normalize_zoom_url(raw: str) -> str:
    """検査を通ったリンクを返す。通らなければ ValueError。空文字は「未設定」として空文字を返す。"""
    url = (raw or "").strip()
    if not url:
        return ""
    if len(url) > MAX_URL_CHARS:
        raise ValueError("too long")
    if any(ch.isspace() or ch == "\\" or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        raise ValueError("bad character")
    if not url.isascii():
        raise ValueError("non-ascii")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise ValueError("unparsable") from exc
    if parts.scheme != "https" or not host:
        raise ValueError("https required")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ValueError("credentials not allowed")
    if port not in (None, 443):
        raise ValueError("port not allowed")
    if not (host == "zoom.us" or host.endswith(".zoom.us")):
        raise ValueError("not a zoom.us host")
    if host.startswith(".") or ".." in host:
        raise ValueError("bad host")
    return url
