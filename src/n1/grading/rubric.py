"""採点の枠・段階・項目（interfaces §9.9）。マニフェストが指す rubric の版（v1／v2）から読む。

- v1：マニフェストに `staff/rubric-internal-v2.json` がない試験。`staff/rubric-internal.json` と同じ内容を
  `V1` に持つ（テストで同じであることを確かめる）。項目の概念がなく、点の配分は変えられない。
- v2：マニフェストに `staff/rubric-internal-v2.json` がある試験。枠・sub・項目（behavior など7つ）を
  その JSON から読む。試験ごとの配点（`exam_points`）で、項目の点を変えられる。

sub の「種類」（機械・教授・記述・口頭・Quiz）は採点の入口が違うので、sub のキーから決める（`KINDS`）。
JSON に `key` があればそれを、なければ「枠 ID を小文字・下線にしたもの」に「.id」を付けたものを sub のキーにする。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Mapping

from n1.change import materials as materials_mod
from n1.contracts import InvalidRequest, StateConflict

V2_ITEM = "staff/rubric-internal-v2.json"

MACHINE, M5, PROFESSOR, WRITTEN, QUIZ, ORAL = "machine", "m5", "professor", "written", "quiz", "oral"

# sub のキー → 採点の入口
KINDS: dict[str, str] = {
    "p1_contract": MACHINE,
    "p1_trace": MACHINE,
    "p1_judgment.reason_alternative": PROFESSOR,
    "p1_judgment.cost_responsibility": PROFESSOR,
    "p1_judgment.stack_rationale": WRITTEN,
    "p1_judgment.design_intent": WRITTEN,
    "p2_predict": M5,  # v1：変更集合と不変集合の合計10点
    "p2_predict.change_set": M5,  # v2：5点ずつに分ける
    "p2_predict.keep_set": M5,
    "p2_revision.f2p": MACHINE,
    "p2_revision.p2p": MACHINE,
    "p2_revision.spec_revision": PROFESSOR,
    "p2_mutation.slot1": QUIZ,
    "p2_mutation.slot2": QUIZ,
    "p2_turn_decision": PROFESSOR,
    "p2_presentation.craft": PROFESSOR,
    "p2_presentation.delivery": PROFESSOR,
    "p2_oral.q1": ORAL,
    "p2_oral.q2": ORAL,
}

# v2 にない sub（v1 の記述 2 つと、10 点の p2_predict）
_V1_ONLY = frozenset({"p1_judgment.reason_alternative", "p1_judgment.cost_responsibility", "p2_predict"})

# JSON の sub の id が短いときの読み替え（v1 の rubric-internal.json の書き方）
_ID_ALIASES = {"quiz_slot_1": "slot1", "quiz_slot_2": "slot2"}
_KEY_ALIASES = {"p2_mutation.quiz_slot_1": "p2_mutation.slot1", "p2_mutation.quiz_slot_2": "p2_mutation.slot2"}


@dataclass(frozen=True)
class SubSpec:
    key: str
    points: Fraction  # 既定の満点
    item: str | None  # 項目（v1 は None）

    @property
    def kind(self) -> str:
        return KINDS[self.key]

    def levels(self) -> tuple[Fraction, ...]:
        """教授・記述の段階：0・半分・満点。"""
        return (Fraction(0), self.points / 2, self.points)


@dataclass(frozen=True)
class SlotSpec:
    slot_id: str
    part: str
    subs: tuple[SubSpec, ...]

    @property
    def points(self) -> Fraction:
        return sum((s.points for s in self.subs), Fraction(0))


@dataclass(frozen=True)
class Rubric:
    version: str  # "v1" | "v2"
    slots: tuple[SlotSpec, ...]
    items: dict[str, Fraction] = field(default_factory=dict)  # 項目 → 既定の点（v1 は空）
    oral_parts: dict[str, tuple[str, ...]] = field(default_factory=dict)

    @property
    def has_items(self) -> bool:
        return bool(self.items)

    def part_points(self) -> dict[str, Fraction]:
        out = {"p1": Fraction(0), "p2": Fraction(0)}
        for slot in self.slots:
            out[slot.part] += slot.points
        return out

    def subs(self) -> tuple[SubSpec, ...]:
        return tuple(sub for slot in self.slots for sub in slot.subs)

    def sub(self, key: str) -> SubSpec | None:
        for s in self.subs():
            if s.key == key:
                return s
        return None

    def keys_of_kind(self, kind: str) -> tuple[SubSpec, ...]:
        return tuple(s for s in self.subs() if s.kind == kind)

    def professor_fields(self) -> dict[str, tuple[Fraction, ...]]:
        """教授が段階を選ぶ sub（POST professor_inputs の項目）。"""
        return {s.key: s.levels() for s in self.keys_of_kind(PROFESSOR)}

    def default_points(self) -> dict[str, int]:
        return {k: int(v) for k, v in self.items.items()}

    def factors(self, points: Mapping[str, int] | None) -> dict[str, Fraction]:
        """sub のキー → 満点にかける比（項目の点 ÷ 項目の既定の点）。v1 と配点なしは常に 1。"""
        out: dict[str, Fraction] = {}
        for s in self.subs():
            if points is None or s.item is None:
                out[s.key] = Fraction(1)
            else:
                out[s.key] = Fraction(points[s.item]) / self.items[s.item]
        return out


def _sub(key: str, points: int, item: str | None = None) -> SubSpec:
    return SubSpec(key, Fraction(points), item)


# rubric-internal.json（v1）と同じ。枠の順・点とも変えない。
V1 = Rubric(
    version="v1",
    slots=(
        SlotSpec("P1-CONTRACT", "p1", (_sub("p1_contract", 10),)),
        SlotSpec("P1-TRACE", "p1", (_sub("p1_trace", 10),)),
        SlotSpec("P1-JUDGMENT", "p1", (_sub("p1_judgment.reason_alternative", 10), _sub("p1_judgment.cost_responsibility", 10))),
        SlotSpec("P2-PREDICT", "p2", (_sub("p2_predict", 10),)),
        SlotSpec("P2-REVISION", "p2", (_sub("p2_revision.f2p", 5), _sub("p2_revision.p2p", 5), _sub("p2_revision.spec_revision", 5))),
        SlotSpec("P2-MUTATION", "p2", (_sub("p2_mutation.slot1", 5), _sub("p2_mutation.slot2", 5))),
        SlotSpec("P2-TURN-DECISION", "p2", (_sub("p2_turn_decision", 10),)),
        SlotSpec("P2-ORAL", "p2", (_sub("p2_oral.q1", 5), _sub("p2_oral.q2", 10))),
    ),
    oral_parts={"q1": ("score",), "q2": ("result", "basis")},
)


# ---------------------------------------------------------------- v2 の読み込み

def _to_fraction(value: Any, where: str) -> Fraction:
    if isinstance(value, bool):
        raise StateConflict(f"rubric v2 の {where} が数でない")
    if isinstance(value, int):
        return Fraction(value)
    if isinstance(value, Mapping) and set(value) == {"num", "den"} and isinstance(value["num"], int) \
            and isinstance(value["den"], int) and value["den"] > 0:
        return Fraction(value["num"], value["den"])
    raise StateConflict(f"rubric v2 の {where} が整数か {{num, den}} でない")


def _slot_prefix(slot_id: str) -> str:
    return slot_id.lower().replace("-", "_")


def parse_v2(doc: Mapping[str, Any]) -> Rubric:
    """rubric-internal-v2.json を読む。形が違えば StateConflict（採点に使わない）。"""
    if not isinstance(doc, Mapping):
        raise StateConflict("rubric v2 が JSON オブジェクトでない")
    raw_items = doc.get("items")
    items: dict[str, Fraction] = {}
    if isinstance(raw_items, Mapping):
        for name, pts in raw_items.items():
            items[str(name)] = _to_fraction(pts, f"items.{name}")
    elif isinstance(raw_items, list):
        for entry in raw_items:
            if not isinstance(entry, Mapping) or "id" not in entry:
                raise StateConflict("rubric v2 の items の要素が {id, default_points} でない")
            pts = entry.get("default_points", entry.get("points"))
            items[str(entry["id"])] = _to_fraction(pts, f"items.{entry['id']}")
    if not items:
        raise StateConflict("rubric v2 に items（項目と既定の点）がない")
    slots: list[SlotSpec] = []
    for raw in doc.get("slots") or []:
        if not isinstance(raw, Mapping):
            raise StateConflict("rubric v2 の slots の要素がオブジェクトでない")
        slot_id, part = raw.get("slot_id"), raw.get("part")
        if not isinstance(slot_id, str) or part not in ("p1", "p2"):
            raise StateConflict("rubric v2 の枠に slot_id・part（p1/p2）がない")
        slot_item = raw.get("item")
        subs: list[SubSpec] = []
        raw_subs = raw.get("sub")
        if raw_subs:
            for rs in raw_subs:
                sid = _ID_ALIASES.get(str(rs.get("id")), str(rs.get("id")))
                key = rs.get("key") or f"{_slot_prefix(slot_id)}.{sid}"
                key = _KEY_ALIASES.get(key, key)
                subs.append(_checked_sub(key, rs.get("points"), rs.get("item", slot_item), items, slot_id))
        else:
            key = raw.get("key") or _slot_prefix(slot_id)
            subs.append(_checked_sub(key, raw.get("points"), slot_item, items, slot_id))
        slots.append(SlotSpec(slot_id, part, tuple(subs)))
    rubric = Rubric(
        version="v2", slots=tuple(slots), items=items,
        oral_parts={"q1": ("score",), "q2": ("score",)},
    )
    _check_v2(rubric)
    return rubric


def _checked_sub(key: Any, points: Any, item: Any, items: Mapping[str, Fraction], slot_id: str) -> SubSpec:
    if key not in KINDS:
        raise StateConflict(f"rubric v2 の {slot_id} に未知の sub: {key!r}")
    if item not in items:
        raise StateConflict(f"rubric v2 の {key} の項目が items にない: {item!r}")
    return SubSpec(key, _to_fraction(points, f"{key} の points"), item)


def _check_v2(rubric: Rubric) -> None:
    keys = [s.key for s in rubric.subs()]
    if len(set(keys)) != len(keys):
        raise StateConflict("rubric v2 の sub のキーが重なっている")
    for name, default in rubric.items.items():
        total = sum((s.points for s in rubric.subs() if s.item == name), Fraction(0))
        if total != default:
            raise StateConflict(f"rubric v2 の項目 {name} の既定 {default} と sub の和 {total} が違う")
    if sum(rubric.items.values(), Fraction(0)) != 100:
        raise StateConflict("rubric v2 の項目の既定の点の合計が 100 ではない")
    missing = (set(KINDS) - _V1_ONLY) - set(keys)
    unexpected = set(keys) & _V1_ONLY
    if unexpected:
        raise StateConflict(f"rubric v2 に v1 の sub がある: {sorted(unexpected)}")
    if missing:
        raise StateConflict(f"rubric v2 に足りない sub: {sorted(missing)}")


def load(manifest: Mapping[str, Any], resolver: materials_mod.Resolver | None = None) -> Rubric:
    """マニフェストが指す rubric。v2 の資産がなければ v1。v2 は SHA を照合してから読む。"""
    entry = next(
        (e for e in (manifest.get("entries") or []) if isinstance(e, Mapping) and e.get("item_id") == V2_ITEM), None
    )
    if entry is None:
        return V1
    data = materials_mod.read_verified(entry, resolver or materials_mod.default_resolver())
    try:
        return parse_v2(json.loads(data.decode("utf-8")))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StateConflict(f"rubric v2 を読めない: {exc}") from exc


def validate_points(rubric: Rubric, body: Any) -> dict[str, int]:
    """配点の本文を確かめる。項目がちょうどそろい、0 以上の整数で、合計が 100。違えば 422。"""
    if not rubric.has_items:
        raise StateConflict("この試験の rubric は v1 で、配点を変えられない")
    if isinstance(body, Mapping) and set(body) == {"points"}:
        body = body["points"]
    if not isinstance(body, Mapping) or set(body) != set(rubric.items):
        raise InvalidRequest(f"配点は項目 {sorted(rubric.items)} をそろえる")
    out: dict[str, int] = {}
    for name in rubric.items:
        v = body[name]
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            raise InvalidRequest(f"{name} は 0 以上の整数")
        out[name] = v
    if sum(out.values()) != 100:
        raise InvalidRequest(f"配点の合計は 100（現在 {sum(out.values())}）")
    return out
