"""保存した 2 つの仕様の版を比べて、変わった決まりだけを取り出す。画面にも DB にも触れない純粋な関数。

比べるのは、仕様の `requirements`（決まり）と `acceptance_criteria`（受け入れの確認）。
同じ ID どうしを突き合わせ、本文の差を語のまとまりで切り出す。固定の文は持たない。
"""

from __future__ import annotations

import re
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any, Mapping

RULE = "rule"            # requirements の項目
CHECK = "check"          # acceptance_criteria の項目

CHANGED, ADDED, REMOVED, RENUMBERED = "changed", "added", "removed", "renumbered"
REPLACE, INSERT, DELETE, FIELD = "replace", "insert", "delete", "field"

# 本文以外で、名前を付けて知らせる欄（requirements だけ）。これ以外の欄が変わったときは「details」として知らせる
RULE_FIELDS = ("ops", "stability")

_TOKEN = re.compile(r"\d+(?:[.,]\d+)*|\w+|[^\w\s]", re.UNICODE)
_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*$")
# 変わった箇所がこれより多い、または本文の似かたがこれより低いときは、箇所ごとの差をやめて文ぜんたいを前後に並べる
MAX_SEGMENTS = 4
MIN_SIMILARITY = 0.45
# 差の計算量の上限。GET のたびに計算するので、長い文や反復の多い文で画面のサーバーを止めないようにする。
# 超えたら差を計算せず、前後の文をそのまま並べる（変わったことは示す）。
MAX_CHARS = 3000            # 片側の文字数（語に分ける前）
MAX_TOKENS = 400            # 片側の語の数
MAX_CELLS = 400 * 400 * 6   # 画面1枚ぜんたいの（前の語数 × 後の語数）の合計。LCS の表の升の数そのものが計算量


class Budget:
    """画面1枚ぶんの差の計算量の残り。"""

    def __init__(self, cells: int = MAX_CELLS) -> None:
        self.cells = cells

    def take(self, cost: int) -> bool:
        if cost > self.cells:
            return False
        self.cells -= cost
        return True


@dataclass(frozen=True)
class Segment:
    """本文の中の 1 か所の変更。FIELD は欄（field）の値が変わったことを表す。"""

    kind: str
    before: str = ""
    after: str = ""
    field: str = ""


Parts = tuple[tuple[str, bool], ...]


@dataclass(frozen=True)
class Change:
    kind: str                # RULE | CHECK
    ref: str                 # 決まりの番号（R3・A2 など）。画面では従の表示。RENUMBERED では付け替えたあとの番号
    status: str              # CHANGED | ADDED | REMOVED | RENUMBERED
    before_text: str
    after_text: str
    segments: tuple[Segment, ...]
    before_parts: Parts = ()   # 前の文を (文字列, 変わった箇所か) に分けたもの。CHANGED と RENUMBERED で入る
    after_parts: Parts = ()
    old_ref: str = ""          # RENUMBERED のとき、付け替える前の番号
    whole: bool = False        # 上限を超えて、差を計算せずに前後の文をそのまま並べた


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


def _items(spec: Any, key: str) -> list[tuple[str, Mapping[str, Any]]]:
    """spec[key] から [(ID, 項目)] を並びのまま作る。ID のない項目と読めない値は捨てる。同じ ID は何度でも残す。"""
    rows = spec.get(key) if isinstance(spec, Mapping) else None
    return [(row["id"], row) for row in rows if isinstance(row, Mapping) and isinstance(row.get("id"), str) and row["id"]
            ] if isinstance(rows, (list, tuple)) else []


def _text(row: Mapping[str, Any]) -> str:
    value = row.get("text")
    return value.strip() if isinstance(value, str) else ""


def rule_texts(spec: Any) -> dict[str, str]:
    """{決まりの番号: 短い文}。要件と受け入れの確認の両方（R3・A2 など）を引けるようにする。同じ番号は先のものを使う。

    文が空の番号も "" で残す。「仕様にない番号」と「あるが文が空の番号」を画面で区別するため。
    """
    texts: dict[str, str] = {}
    for key in ("requirements", "acceptance_criteria"):
        found: dict[str, str] = {}
        for ref, row in _items(spec, key):
            if not found.get(ref):
                found[ref] = _text(row)
        texts.update({ref: text for ref, text in found.items() if text or ref not in texts})
    return texts


def _tokens(text: str) -> list[tuple[int, int]]:
    return [m.span() for m in _TOKEN.finditer(text)]


def _slice(text: str, spans: list[tuple[int, int]], lo: int, hi: int) -> str:
    return text[spans[lo][0]:spans[hi - 1][1]] if hi > lo else ""


@dataclass(frozen=True)
class _Diff:
    before: str
    after: str
    a: list[str]
    b: list[str]
    a_spans: list[tuple[int, int]]
    b_spans: list[tuple[int, int]]
    ops: list[tuple[str, int, int, int, int]]   # equal を除く
    ratio: float


def _diff(before: str, after: str, budget: Budget) -> _Diff | None:
    """語の単位の差を 1 回だけ計算する。上限を超えるときは計算せず None を返す。"""
    if len(before) > MAX_CHARS or len(after) > MAX_CHARS:
        return None
    a_spans, b_spans = _tokens(before), _tokens(after)
    if len(a_spans) > MAX_TOKENS or len(b_spans) > MAX_TOKENS or not budget.take(len(a_spans) * len(b_spans)):
        return None
    a = [before[s:e] for s, e in a_spans]
    b = [after[s:e] for s, e in b_spans]
    opcodes, ratio = _opcodes(a, b)
    return _Diff(before, after, a, b, a_spans, b_spans, [op for op in opcodes if op[0] != "equal"], ratio)


def _opcodes(a: list[str], b: list[str]) -> tuple[list[tuple[str, int, int, int, int]], float]:
    """語の列の差。共通の前を削り、残りを LCS（最長共通部分列）の動的計画法で求める。計算量は O(n·m) で、最悪でも升の数に収まる。

    共通の後ろは削らない。文末に文を足したとき、前の文の「.」が足した文の「.」と結ばれ、足した文の区切りがずれるため。

    返すのは difflib.SequenceMatcher.get_opcodes() と同じ形（equal・replace・delete・insert）と、2×一致数/合計語数。
    """
    n, m = len(a), len(b)
    lo = 0
    while lo < n and lo < m and a[lo] == b[lo]:
        lo += 1
    x, y = a[lo:], b[lo:]
    # table[i][j] = x[i:] と y[j:] の LCS の長さ
    table = [[0] * (len(y) + 1) for _ in range(len(x) + 1)]
    for i in range(len(x) - 1, -1, -1):
        row, below, xi = table[i], table[i + 1], x[i]
        for j in range(len(y) - 1, -1, -1):
            row[j] = below[j + 1] + 1 if xi == y[j] else max(below[j], row[j + 1])
    matches = [(i, i) for i in range(lo)]
    i = j = 0
    while i < len(x) and j < len(y):
        if x[i] == y[j]:
            matches.append((lo + i, lo + j))
            i, j = i + 1, j + 1
        elif table[i + 1][j] >= table[i][j + 1]:
            i += 1
        else:
            j += 1
    ops, i, j = [], 0, 0
    for mi, mj in matches + [(n, m)]:
        if i < mi and j < mj:
            ops.append(("replace", i, mi, j, mj))
        elif i < mi:
            ops.append(("delete", i, mi, j, j))
        elif j < mj:
            ops.append(("insert", i, i, j, mj))
        if mi < n and mj < m:   # 末尾の番兵は一致ではない
            if ops and ops[-1][0] == "equal" and ops[-1][2] == mi and ops[-1][4] == mj:
                ops[-1] = ("equal", ops[-1][1], mi + 1, ops[-1][3], mj + 1)
            else:
                ops.append(("equal", mi, mi + 1, mj, mj + 1))
        i, j = mi + 1, mj + 1
    return ops, 2.0 * len(matches) / (n + m) if n + m else 1.0


def _cut(text: str, spans: list[tuple[int, int]], marked: list[tuple[int, int]]) -> Parts:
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


def _parts(d: _Diff) -> tuple[Parts, Parts]:
    return (_cut(d.before, d.a_spans, [(i1, i2) for _, i1, i2, _, _ in d.ops if i2 > i1]),
            _cut(d.after, d.b_spans, [(j1, j2) for _, _, _, j1, j2 in d.ops if j2 > j1]))


def _segments(d: _Diff) -> tuple[Segment, ...]:
    if not d.ops:  # 空白だけの差
        return ()
    if len(d.ops) > MAX_SEGMENTS or d.ratio < MIN_SIMILARITY:
        return (Segment(REPLACE, d.before, d.after),)
    a, b, segments = d.a, d.b, []
    for tag, i1, i2, j1, j2 in d.ops:
        if tag == "replace" and all(_NUMBER.match(x) for x in a[i1:i2] + b[j1:j2]):
            # 数字だけが変わったときは、あとに続く同じ単位の語（days など）も添える
            if i2 < len(a) and j2 < len(b) and a[i2] == b[j2] and _WORD.fullmatch(a[i2]):
                i2, j2 = i2 + 1, j2 + 1
        if tag == "replace":
            segments.append(Segment(REPLACE, _slice(d.before, d.a_spans, i1, i2), _slice(d.after, d.b_spans, j1, j2)))
        elif tag == "insert":
            segments.append(Segment(INSERT, after=_slice(d.after, d.b_spans, j1, j2)))
        else:
            segments.append(Segment(DELETE, before=_slice(d.before, d.a_spans, i1, i2)))
    return tuple(segments)


def text_segments(before: str, after: str, budget: Budget | None = None) -> tuple[Segment, ...]:
    """本文の差を、前 → 後の形の箇所に切る。差がなければ空。上限を超えたら文ぜんたいを 1 か所の置き換えにする。"""
    if before == after or before.split() == after.split():
        return ()
    d = _diff(before, after, budget or Budget())
    return (Segment(REPLACE, before, after),) if d is None else _segments(d)


def _text_change(before: str, after: str, budget: Budget) -> tuple[tuple[Segment, ...], Parts, Parts, bool]:
    """本文の差の箇所、前後の文の分け方、上限を超えて計算しなかったか。差の計算は 1 回だけにする。"""
    if before == after or before.split() == after.split():
        return (), ((before, False),) if before else (), ((after, False),) if after else (), False
    d = _diff(before, after, budget)
    if d is None:
        return (Segment(REPLACE, before, after),), ((before, True),) if before else (), ((after, True),) if after else (), True
    segments = _segments(d)
    before_parts, after_parts = _parts(d)
    return segments, before_parts, after_parts, False


def inline_parts(before: str, after: str, budget: Budget | None = None) -> tuple[Parts, Parts]:
    """前の文と後の文を、(文字列, 変わった箇所か) の並びにする。画面で <del>・<ins> を付けるために使う。"""
    _, before_parts, after_parts, _ = _text_change(before, after, budget or Budget())
    return before_parts, after_parts


def _field_text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value)
    return "" if value is None else str(value)


def _same_field(field: str, old: Mapping[str, Any], new: Mapping[str, Any]) -> bool:
    a, b = old.get(field), new.get(field)
    if field == "ops" and isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return sorted(map(str, a)) == sorted(map(str, b))   # 並べ替えだけは変更にしない
    return a == b


def _field_segments(kind: str, old: Mapping[str, Any], new: Mapping[str, Any]) -> tuple[Segment, ...]:
    named = RULE_FIELDS if kind == RULE else ()
    segments = [Segment(FIELD, _field_text(old.get(f)), _field_text(new.get(f)), field=f)
                for f in named if not _same_field(f, old, new)]
    # 名前を付けた欄と本文、番号のほかの欄が変わったことは、中身を出さずに知らせる（中身は折りたたみの全文で読む）
    skip = {"id", "text", *named}
    if {k: v for k, v in old.items() if k not in skip} != {k: v for k, v in new.items() if k not in skip}:
        segments.append(Segment(FIELD, field="details"))
    return tuple(segments)


def _match(old: list[tuple[str, Mapping[str, Any]]], new: list[tuple[str, Mapping[str, Any]]]
           ) -> tuple[dict[int, tuple[int, bool]], list[int]]:
    """前と後の項目の対応づけ。{前の位置: (後の位置, 番号の付け替えか)} と、対応のない後の位置の並び。

    先に、番号も本文も同じもの、次に、番号だけ違って本文が完全に同じもの（付け替え）、
    最後に、本文が違っても番号が同じもの（本文の変更）を結ぶ。残りが消えた項目と足された項目になる。
    """
    # 各段で、前の項目を並びの順に見て、空いている後の位置のうち最小を選ぶ。辞書に位置の列（昇順の deque）を持ち、使用済みは先頭から読み飛ばす。
    # 第2段は文だけのキーでよい。第1段のあとに、同じ番号・同じ文の空きが前後の両側に残ることはないため。
    by_both: dict[tuple[str, str], deque[int]] = defaultdict(deque)
    by_text: dict[str, deque[int]] = defaultdict(deque)
    by_ref: dict[str, deque[int]] = defaultdict(deque)
    for j, (ref, row) in enumerate(new):
        by_both[ref, _text(row)].append(j)
        by_text[_text(row)].append(j)
        by_ref[ref].append(j)
    pairs: dict[int, tuple[int, bool]] = {}
    used: set[int] = set()

    def take(queue: deque[int] | None) -> int | None:
        while queue:
            j = queue.popleft()
            if j not in used:
                used.add(j)
                return j
        return None

    # (付け替えか, 空文を飛ばすか) の順に結ぶ
    for stage, (renumber, same_text) in enumerate(((False, True), (True, True), (False, False))):
        for i, (ref, row) in enumerate(old):
            text = _text(row)
            if i in pairs or (same_text and not text):
                continue
            queue = (by_both.get((ref, text)), by_text.get(text), by_ref.get(ref))[stage]
            j = take(queue)
            if j is not None:
                pairs[i] = (j, renumber)
    return pairs, [j for j in range(len(new)) if j not in used]


def compare_specs(before: Any, after: Any, budget: Budget | None = None) -> Comparison:
    """前の版と後の版の仕様を比べる。どちらかが辞書でなければ、中身がないものとして扱う。"""
    budget = budget or Budget()
    changes: list[Change] = []
    unchanged: list[Item] = []
    for kind, key in ((RULE, "requirements"), (CHECK, "acceptance_criteria")):
        old, new = _items(before, key), _items(after, key)
        pairs, added = _match(old, new)
        for i, (ref, o) in enumerate(old):
            if i not in pairs:
                changes.append(Change(kind, ref, REMOVED, _text(o), "", ()))
                continue
            j, renumbered = pairs[i]
            new_ref, n = new[j]
            segments, before_parts, after_parts, whole = _text_change(_text(o), _text(n), budget)
            fields = _field_segments(kind, o, n)
            if renumbered:
                changes.append(Change(kind, new_ref, RENUMBERED, _text(o), _text(n), fields,
                                      before_parts, after_parts, old_ref=ref))
            elif segments or fields:
                changes.append(Change(kind, new_ref, CHANGED, _text(o), _text(n), segments + fields,
                                      before_parts, after_parts, whole=whole))
            else:
                unchanged.append(Item(kind, new_ref, _text(n)))
        for j in added:
            changes.append(Change(kind, new[j][0], ADDED, "", _text(new[j][1]), ()))
    return Comparison(tuple(changes), tuple(unchanged))
