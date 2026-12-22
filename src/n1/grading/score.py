"""L5 の点の計算（設計 §6、staff/rubric-internal.json）。DB に触れない純粋関数だけを置く。

- 点はすべて `fractions.Fraction` で計算する。浮動小数点数は受け取らない。
- 表示だけ小数第2位の half-up（`display_half_up`）。計算の途中では丸めない。
- 未観測・欠測・分母0は `Pending`（未判定）で、0点とは区別する。合計に1つでも `Pending` があれば合計も `Pending`。

枠（合計 100 = P1 40 + P2 60）：

| 枠 | 点 | 内訳 |
|---|---|---|
| P1-CONTRACT | 10 | 合格数 / 22 × 10 |
| P1-TRACE | 10 | 確認できた対応 / 必須の対応 × 10 |
| P1-JUDGMENT | 20 | reason_alternative・cost_responsibility（各 0/5/10） |
| P2-PREDICT | 10 | 変更・維持の Jaccard（各5。L4 の M5） |
| P2-REVISION | 15 | f2p 5・p2p 5（比率）、spec_revision（0/2.5/5） |
| P2-MUTATION | 10 | Quiz 2問 × (Q1–Q3 各1 + Q4 2 = 二部分 × 0/½/1) |
| P2-TURN-DECISION | 10 | 0/5/10 |
| P2-ORAL | 15 | 問1 0/2.5/5、問2 = 結果 0/2.5/5 + 根拠 0/2.5/5 |
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Iterable, Mapping

from n1.contracts import InvalidRequest, StateConflict


@dataclass(frozen=True)
class Pending:
    """未判定（未観測・欠測・分母0・人手の保留）。0点とは別。"""

    reason: str


Score = Fraction | Pending

HALF = Fraction(1, 2)
LEVELS_10 = (Fraction(0), Fraction(5), Fraction(10))
LEVELS_5 = (Fraction(0), Fraction(5, 2), Fraction(5))
Q4_PART_LEVELS = (Fraction(0), HALF, Fraction(1))

# (slot_id, part, 満点)。rubric-internal.json の slots と同じ順・同じ点。
SLOTS: tuple[tuple[str, str, int], ...] = (
    ("P1-CONTRACT", "p1", 10),
    ("P1-TRACE", "p1", 10),
    ("P1-JUDGMENT", "p1", 20),
    ("P2-PREDICT", "p2", 10),
    ("P2-REVISION", "p2", 15),
    ("P2-MUTATION", "p2", 10),
    ("P2-TURN-DECISION", "p2", 10),
    ("P2-ORAL", "p2", 15),
)
PART_POINTS = {"p1": 40, "p2": 60}
P1_CONTRACT_DENOMINATOR = 22

# YES/NO の Q4 の二部分の名前（rubric-internal.json の mutation_composition.q4_parts）。
Q4_PART_NAMES = {"YES": ("mechanism", "effect"), "NO": ("invariance", "contrast")}

# quiz_scores.q4_mech・q4_effect の文字列（schema の CHECK と同じ）。
_Q4_DB = {Fraction(0): "0", HALF: "0.5", Fraction(1): "1"}


# ---------------------------------------------------------------- 有理数の入出力

def to_fraction(value: Any, *, name: str = "値") -> Fraction:
    """int・Fraction・{"num","den"}・"1/2" や "0.5" の文字列を Fraction にする。float と bool は拒否する。"""
    if isinstance(value, bool):
        raise InvalidRequest(f"{name} は数ではない")
    if isinstance(value, Fraction):
        return value
    if isinstance(value, int):
        return Fraction(value)
    if isinstance(value, Mapping):
        if set(value) != {"num", "den"}:
            raise InvalidRequest(f"{name} は {{num, den}} で表す")
        num, den = value["num"], value["den"]
        if any(isinstance(x, bool) or not isinstance(x, int) for x in (num, den)) or den <= 0:
            raise InvalidRequest(f"{name} の num・den は整数で den は正")
        return Fraction(num, den)
    if isinstance(value, str):
        try:
            return Fraction(value)
        except (ValueError, ZeroDivisionError) as exc:
            raise InvalidRequest(f"{name} を有理数にできない: {value!r}") from exc
    raise InvalidRequest(f"{name} を有理数にできない（float は使わない）")


def to_level(value: Any, levels: Iterable[Fraction], *, name: str) -> Fraction:
    """尺度の段階のどれかであることを確かめて返す。"""
    allowed = tuple(levels)
    fr = to_fraction(value, name=name)
    if fr not in allowed:
        raise InvalidRequest(f"{name} は {', '.join(display_half_up(x) for x in allowed)} のどれか")
    return fr


def fraction_json(value: Fraction) -> dict:
    return {"num": value.numerator, "den": value.denominator}


def display_half_up(value: Fraction, places: int = 2) -> str:
    """表示用の文字列。小数第 places 位の half-up（0 から遠い側へ）。"""
    scale = 10**places
    scaled = abs(value) * scale
    # floor(scaled + 1/2) を整数だけで計算する
    n = (2 * scaled.numerator + scaled.denominator) // (2 * scaled.denominator)
    sign = "-" if value < 0 and n != 0 else ""
    if places == 0:
        return f"{sign}{n}"
    return f"{sign}{n // scale}.{n % scale:0{places}d}"


def score_json(value: Score) -> dict:
    """応答・components_json 用。Fraction は {num, den, display}、未判定は {pending: true, reason}。"""
    if isinstance(value, Pending):
        return {"pending": True, "reason": value.reason}
    return {**fraction_json(value), "display": display_half_up(value)}


def score_from_json(obj: Mapping) -> Score:
    if obj.get("pending"):
        return Pending(str(obj.get("reason", "")))
    return Fraction(obj["num"], obj["den"])


# ---------------------------------------------------------------- 合成

def total(values: Iterable[Score]) -> Score:
    """和。1つでも未判定があれば、理由を並べた未判定を返す（0で埋めない）。"""
    acc = Fraction(0)
    reasons: list[str] = []
    for v in values:
        if isinstance(v, Pending):
            reasons.append(v.reason)
        else:
            acc += v
    if reasons:
        return Pending("、".join(dict.fromkeys(reasons)))
    return acc


def ratio_points(passed: Any, denominator: Any, points: int, *, name: str) -> Score:
    """passed / denominator × points。欠測と分母0は未判定。"""
    if passed is None or denominator is None:
        return Pending(f"{name} の記録がない")
    if isinstance(passed, bool) or isinstance(denominator, bool) or not isinstance(passed, int) or not isinstance(denominator, int):
        raise InvalidRequest(f"{name} の件数は整数")
    if denominator == 0:
        return Pending(f"{name} の分母が0")
    if denominator < 0 or passed < 0 or passed > denominator:
        raise InvalidRequest(f"{name} の件数が範囲外（{passed}/{denominator}）")
    return Fraction(points * passed, denominator)


# ---------------------------------------------------------------- 変異 Quiz（P2-MUTATION）

def q4_points(part_a: Any, part_b: Any) -> Score:
    """Q4 の点（二部分 × 0/½/1、最大2）。どちらかが None か "pending" なら未判定。"""
    if part_a is None or part_b is None or part_a == "pending" or part_b == "pending":
        return Pending("Q4 が未採点")
    a = to_level(part_a, Q4_PART_LEVELS, name="Q4 の部分 a")
    b = to_level(part_b, Q4_PART_LEVELS, name="Q4 の部分 b")
    return a + b


def q4_named_parts(kind: str, parts: Mapping[str, Any]) -> tuple[Any, Any]:
    """YES は (mechanism, effect)、NO は (invariance, contrast) を (a, b) に並べる。"""
    try:
        names = Q4_PART_NAMES[kind]
    except KeyError as exc:
        raise InvalidRequest(f"Q4 の種類は YES か NO: {kind!r}") from exc
    unknown = set(parts) - set(names)
    if unknown:
        raise InvalidRequest(f"{kind} の Q4 に未知の部分: {sorted(unknown)}")
    return parts.get(names[0]), parts.get(names[1])


def q4_points_named(kind: str, parts: Mapping[str, Any]) -> Score:
    return q4_points(*q4_named_parts(kind, parts))


def q4_db_value(part: Fraction) -> str:
    return _Q4_DB[to_level(part, Q4_PART_LEVELS, name="Q4 の部分")]


def quiz_points(q1: Any, q2: Any, q3: Any, q4_a: Any, q4_b: Any) -> Score:
    """1問の点（最大5）。Q1–Q3 は機械の 0/1、Q4 は教員。Q1 の誤りで Q2–Q4 を連鎖して減点しない。"""
    parts: list[Score] = []
    for name, v in (("Q1", q1), ("Q2", q2), ("Q3", q3)):
        if v is None:
            parts.append(Pending(f"{name} が未採点"))
        elif isinstance(v, bool) or v not in (0, 1):
            raise InvalidRequest(f"{name} は 0 か 1")
        else:
            parts.append(Fraction(v))
    parts.append(q4_points(q4_a, q4_b))
    return total(parts)


# ---------------------------------------------------------------- 口頭（P2-ORAL）

ORAL_QUESTIONS = {"q1": ("score",), "q2": ("result", "basis")}


def oral_question_points(question_id: str, parts: Mapping[str, Any]) -> tuple[Fraction, dict]:
    """問ごとの点と、正規化した部分点（{名前: {num, den}}）。問1 は score、問2 は result + basis。"""
    try:
        names = ORAL_QUESTIONS[question_id]
    except KeyError as exc:
        raise InvalidRequest(f"question_id は q1 か q2: {question_id!r}") from exc
    if not isinstance(parts, Mapping) or set(parts) != set(names):
        raise InvalidRequest(f"{question_id} の部分点は {list(names)} をそろえる")
    levels = {n: to_level(parts[n], LEVELS_5, name=f"{question_id}.{n}") for n in names}
    return sum(levels.values(), Fraction(0)), {n: fraction_json(v) for n, v in levels.items()}


# ---------------------------------------------------------------- 成績

def check_grading(grading: Mapping | None) -> None:
    """マニフェストの grading が P1 40・P2 60・表示 half-up であることを確かめる（枠の合計と食い違えば 409）。"""
    if not isinstance(grading, Mapping):
        raise StateConflict("マニフェストに grading がない")
    for part, points in PART_POINTS.items():
        if grading.get(part) != points:
            raise StateConflict(f"マニフェストの grading.{part} が枠の合計 {points} と一致しない")
    if grading.get("rounding") != "display_half_up_2":
        raise StateConflict("マニフェストの grading.rounding が display_half_up_2 ではない")


def slot_values(sub: Mapping[str, Score]) -> dict[str, dict]:
    """内訳（sub）から枠の値を作る。sub のキーは次のとおり（欠ければ未判定）。

    p1_contract, p1_trace, p1_judgment.reason_alternative, p1_judgment.cost_responsibility,
    p2_predict, p2_revision.f2p, p2_revision.p2p, p2_revision.spec_revision,
    p2_mutation.slot1, p2_mutation.slot2, p2_turn_decision, p2_oral.q1, p2_oral.q2
    """
    groups = {
        "P1-CONTRACT": ("p1_contract",),
        "P1-TRACE": ("p1_trace",),
        "P1-JUDGMENT": ("p1_judgment.reason_alternative", "p1_judgment.cost_responsibility"),
        "P2-PREDICT": ("p2_predict",),
        "P2-REVISION": ("p2_revision.f2p", "p2_revision.p2p", "p2_revision.spec_revision"),
        "P2-MUTATION": ("p2_mutation.slot1", "p2_mutation.slot2"),
        "P2-TURN-DECISION": ("p2_turn_decision",),
        "P2-ORAL": ("p2_oral.q1", "p2_oral.q2"),
    }
    out = {}
    for slot_id, part, points in SLOTS:
        items = {k: sub.get(k, Pending(f"{k} が未入力")) for k in groups[slot_id]}
        value = total(items.values())
        if not isinstance(value, Pending) and not (0 <= value <= points):
            raise StateConflict(f"{slot_id} が満点 {points} の範囲外")
        out[slot_id] = {"part": part, "points": points, "value": value, "sub": items}
    return out


def compute_grade(sub: Mapping[str, Score], grading: Mapping | None) -> dict:
    """枠・P1・P2・合計。値は Score のまま返す（JSON 化は grade_json）。"""
    check_grading(grading)
    slots = slot_values(sub)
    p1 = total(s["value"] for s in slots.values() if s["part"] == "p1")
    p2 = total(s["value"] for s in slots.values() if s["part"] == "p2")
    return {"slots": slots, "p1": p1, "p2": p2, "total": total([p1, p2])}


def grade_json(grade: Mapping) -> dict:
    return {
        "slots": [
            {
                "slot_id": slot_id,
                "part": s["part"],
                "points": s["points"],
                "value": score_json(s["value"]),
                "sub": {k: score_json(v) for k, v in s["sub"].items()},
            }
            for slot_id, s in grade["slots"].items()
        ],
        "p1": score_json(grade["p1"]),
        "p2": score_json(grade["p2"]),
        "total": score_json(grade["total"]),
        "rounding": "display_half_up_2",
    }


def pending_slots(grade: Mapping) -> list[str]:
    return [f"{slot_id}（{s['value'].reason}）" for slot_id, s in grade["slots"].items() if isinstance(s["value"], Pending)]
