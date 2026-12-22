"""本文の正規化と語の探索。位置は元の文字列（正規化前）のコードポイントで返す。

正規化は Unicode の正規化（辞書の normalization。既定は NFKC）と改行の LF 化。
正規化で文字数が変わっても元の位置に戻せるよう、正規化後の各文字に元の区間を持たせる。
"""

from __future__ import annotations

import re
import unicodedata


def normalize(text: str, form: str = "NFKC") -> str:
    return unicodedata.normalize(form, text).replace("\r\n", "\n").replace("\r", "\n")


def _cut_points(text: str, form: str):
    """区間ごとに正規化しても全文の正規化と同じになる区間 [s, e) を返す。"""
    pieces = []
    start = 0
    for i in range(1, len(text)):
        ch = text[i]
        if text[i - 1] == "\r" and ch == "\n":
            continue  # CR LF は1つの改行
        if unicodedata.combining(ch):
            continue  # 結合文字は前の文字と一緒に扱う
        joined = normalize(text[start:i + 1], form)
        if joined != normalize(text[start:i], form) + normalize(ch, form):
            continue  # ここで切ると合成の結果が変わる
        pieces.append((start, i))
        start = i
    if text:
        pieces.append((start, len(text)))
    return pieces


def normalize_with_map(text: str, form: str = "NFKC"):
    """(正規化後の文字列, 各文字の元の開始位置, 各文字の元の終了位置) を返す。"""
    chars, starts, ends = [], [], []
    for s, e in _cut_points(text, form):
        for ch in normalize(text[s:e], form):
            chars.append(ch)
            starts.append(s)
            ends.append(e)
    out = "".join(chars)
    if out != normalize(text, form):
        raise ValueError("区間ごとの正規化が全文の正規化と一致しない")
    return out, starts, ends


def _word_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch == "_")


def scan_terms(text: str, entries, form: str = "NFKC"):
    """辞書語を探し、最長一致・重複なしの一致を (元の開始, 元の終了, 語) で位置順に返す。

    英語（lang == "en"）は casefold と語境界、日本語は部分文字列で照合する。
    """
    norm, starts, ends = normalize_with_map(text, form)
    folded = norm.casefold()
    if len(folded) != len(norm):
        folded = norm  # casefold で長さが変わる文字があると位置がずれるので折らない
    hits = []
    for entry in entries:
        english = entry["lang"] == "en"
        term = unicodedata.normalize(form, entry["term"])
        if english:
            term = term.casefold()
        if not term:
            continue
        hay = folded if english else norm
        pos = hay.find(term)
        while pos >= 0:
            end = pos + len(term)
            bounded = not english or (
                (pos == 0 or not _word_char(hay[pos - 1]))
                and (end == len(hay) or not _word_char(hay[end]))
            )
            if bounded:
                hits.append((pos, end, entry))
            pos = hay.find(term, pos + 1)
    hits.sort(key=lambda h: (-(h[1] - h[0]), h[0]))
    used = set()
    kept = []
    for p, q, entry in hits:
        span = range(p, q)
        if any(k in used for k in span):
            continue
        used.update(span)
        kept.append((p, q, entry))
    kept.sort(key=lambda h: (h[0], h[1]))
    return [(starts[p], ends[q - 1], entry) for p, q, entry in kept]


_SENTENCE = re.compile(r"[^。.\n]+[。.]?")


def sentences(text: str):
    """(開始位置, 文) を返す。句点・ピリオド・改行で区切る。"""
    for m in _SENTENCE.finditer(text):
        yield m.start(), m.group()
