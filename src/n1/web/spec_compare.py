"""保存した 2 つの仕様の版を比べて、変わった決まりだけを取り出す。画面にも DB にも触れない純粋な関数。

比べるのは、仕様の `requirements`（決まり）と `acceptance_criteria`（受け入れの確認）。
同じ ID どうしを突き合わせ、本文の差を語のまとまりで切り出す。固定の文は持たない。
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from typing import Any, Mapping

RULE = "rule"            # requirements の項目
CHECK = "check"          # acceptance_criteria の項目

CHANGED, ADDED, REMOVED = "changed", "added", "removed"
REPLACE, INSERT, DELETE, FIELD = "replace", "insert", "delete", "field"

# 本文以外で、変わったら知らせる欄（requirements だけ）。値は欄の名前と、値の読み方に使う。
RULE_FIELDS = ("ops", "stability")

_TOKEN = re.compile(r"\d+(?:[.,]\d+)*|\w+|[^\w\s]", re.UNICODE)
_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*$")
# 変わった箇所がこれより多い、または本文の似かたがこれより低いときは、箇所ごとの差をやめて文ぜんたいを前後に並べる
MAX_SEGMENTS = 4
MIN_SIMILARITY = 0.45


@dataclass(frozen=True)
class Segment:
    """本文の中の 1 か所の変更。FIELD は欄（field）の値が変わったことを表す。"""

    kind: str
    before: str = ""
    after: str = ""
    field: str = ""


@dataclass(frozen=True)
class Change:
    kind: str                # RULE | CHECK
    ref: str                 # 決まりの番号（R3・A2 など）。画面では従の表示
    status: str              # CHANGED | ADDED | REMOVED
    before_text: str
    after_text: str
    segments: tuple[Segment, ...]


@dataclass(frozen=True)
class Item:
    kind: str
    ref: str
    text: str


@dataclass(frozen=True)
class Comparison:
    changes: tuple[Change, ...]
    unchanged: tuple[Item, ...]

    def unchanged_of(self, kind: str) -> tuple[Item, ...]:
        return tuple(i for i in self.unchanged if i.kind == kind)

    def changes_of(self, kind: str) -> tuple[Change, ...]:
        return tuple(c for c in self.changes if c.kind == kind)


def _items(spec: Any, key: str) -> dict[str, Mapping[str, Any]]:
    """spec[key] から {ID: 項目} を作る。ID のない項目と読めない値は捨てる。"""
    rows = spec.get(key) if isinstance(spec, Mapping) else None
    found: dict[str, Mapping[str, Any]] = {}
    for row in rows if isinstance(rows, (list, tuple)) else []:
        if isinstance(row, Mapping) and isinstance(row.get("id"), str) and row["id"]:
            found.setdefault(row["id"], row)
    return found


def _text(row: Mapping[str, Any]) -> str:
    value = row.get("text")
    return value.strip() if isinstance(value, str) else ""


def rule_texts(spec: Any) -> dict[str, str]:
    """{決まりの番号: 短い文}。要件と受け入れの確認の両方（R3・A2 など）を引けるようにする。"""
    texts: dict[str, str] = {}
    for key in ("requirements", "acceptance_criteria"):
        texts.update({ref: _text(row) for ref, row in _items(spec, key).items() if _text(row)})
    return texts


def _tokens(text: str) -> list[tuple[int, int]]:
    return [m.span() for m in _TOKEN.finditer(text)]


def _slice(text: str, spans: list[tuple[int, int]], lo: int, hi: int) -> str:
    return text[spans[lo][0]:spans[hi - 1][1]] if hi > lo else ""


def text_segments(before: str, after: str) -> tuple[Segment, ...]:
    """本文の差を、前 → 後の形の箇所に切る。差がなければ空。"""
    if before == after:
        return ()
    a_spans, b_spans = _tokens(before), _tokens(after)
    a = [before[s:e] for s, e in a_spans]
    b = [after[s:e] for s, e in b_spans]
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    ops = [op for op in matcher.get_opcodes() if op[0] != "equal"]
    if not ops:  # 空白だけの差
        return ()
    if len(ops) > MAX_SEGMENTS or matcher.ratio() < MIN_SIMILARITY:
        return (Segment(REPLACE, before, after),)
    segments = []
    for tag, i1, i2, j1, j2 in ops:
        if tag == "replace" and all(_NUMBER.match(x) for x in a[i1:i2] + b[j1:j2]):
            # 数字だけが変わったときは、あとに続く同じ単位の語（days など）も添える
            if i2 < len(a) and j2 < len(b) and a[i2] == b[j2] and _WORD.fullmatch(a[i2]):
                i2, j2 = i2 + 1, j2 + 1
        if tag == "replace":
            segments.append(Segment(REPLACE, _slice(before, a_spans, i1, i2), _slice(after, b_spans, j1, j2)))
        elif tag == "insert":
            segments.append(Segment(INSERT, after=_slice(after, b_spans, j1, j2)))
        else:
            segments.append(Segment(DELETE, before=_slice(before, a_spans, i1, i2)))
    return tuple(segments)


def _field_text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value)
    return "" if value is None else str(value)


def _field_segments(kind: str, old: Mapping[str, Any], new: Mapping[str, Any]) -> tuple[Segment, ...]:
    if kind == RULE:
        return tuple(Segment(FIELD, _field_text(old.get(f)), _field_text(new.get(f)), field=f)
                     for f in RULE_FIELDS if old.get(f) != new.get(f))
    # 確認の項目は、本文以外が変わったことだけを知らせる（中身は折りたたみの全文で読む）
    rest_old = {k: v for k, v in old.items() if k != "text"}
    rest_new = {k: v for k, v in new.items() if k != "text"}
    return (Segment(FIELD, field="details"),) if rest_old != rest_new else ()


def compare_specs(before: Any, after: Any) -> Comparison:
    """前の版と後の版の仕様を比べる。どちらかが辞書でなければ、中身がないものとして扱う。"""
    changes: list[Change] = []
    unchanged: list[Item] = []
    for kind, key in ((RULE, "requirements"), (CHECK, "acceptance_criteria")):
        old, new = _items(before, key), _items(after, key)
        for ref in [*old, *(r for r in new if r not in old)]:
            o, n = old.get(ref), new.get(ref)
            if o is None:
                changes.append(Change(kind, ref, ADDED, "", _text(n), ()))
            elif n is None:
                changes.append(Change(kind, ref, REMOVED, _text(o), "", ()))
            else:
                segments = text_segments(_text(o), _text(n)) + _field_segments(kind, o, n)
                if segments:
                    changes.append(Change(kind, ref, CHANGED, _text(o), _text(n), segments))
                else:
                    unchanged.append(Item(kind, ref, _text(n)))
    return Comparison(tuple(changes), tuple(unchanged))


def inline_parts(before: str, after: str) -> tuple[tuple[tuple[str, bool], ...], tuple[tuple[str, bool], ...]]:
    """前の文と後の文を、(文字列, 変わった箇所か) の並びにする。画面で <del>・<ins> を付けるために使う。"""
    a_spans, b_spans = _tokens(before), _tokens(after)
    a = [before[s:e] for s, e in a_spans]
    b = [after[s:e] for s, e in b_spans]

    def cut(text: str, spans: list[tuple[int, int]], marked: list[tuple[int, int]]) -> tuple[tuple[str, bool], ...]:
        parts, pos = [], 0
        for lo, hi in marked:
            start, end = spans[lo][0], spans[hi - 1][1]
            if start > pos:
                parts.append((text[pos:start], False))
            parts.append((text[start:end], True))
            pos = end
        if pos < len(text):
            parts.append((text[pos:], False))
        return tuple(parts)

    ops = [op for op in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if op[0] != "equal"]
    return (cut(before, a_spans, [(i1, i2) for _, i1, i2, _, _ in ops if i2 > i1]),
            cut(after, b_spans, [(j1, j2) for _, _, _, j1, j2 in ops if j2 > j1]))
