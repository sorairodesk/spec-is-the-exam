"""M8 の2指標（設計 §6.2）。得点とは別の診断で、READY の成績ごとに1行を m8_results に残す。

    metrics(*, format_rate, mutation, p1, p2, rules) -> dict   純粋な計算
    compute(conn, attempt_id, grade, rules) -> dict            記録から計算する
    m8_effect(attempt_id, grade_id, result) -> (sql, params)   READY の遷移と同じ取引で書く
    m8_result(conn, attempt_id, grade_id=None) -> dict | None

- ① Format–prediction discrepancy：P1 凍結時の形式充足率（P1 snapshot の gate_runs の format_rate。
  分母の規則は L3 が m8-rules の denominator_rule_ids で決める）− P2 変異の確定点の率（P2-MUTATION/10）。
  単位はポイント（百分率の差）。閾値 rules.m8_threshold_points を超えれば「要確認」。
- ② Part-change delta：100×(P2/60 − P1/40)。rules.delta_flag_low 以下は「要確認」、
  rules.delta_note_high 以上は「伸びを確認」（参考表示。M9 のフラグにしない）。
- N/A は証拠の欠測・採点の未判定・障害の保留だけ。①が N/A でも②は算出する。
- source は Quiz の source（student_revision | reference）。reference なら fallback_reason を併記する。
値は Fraction のまま {num, den} で保存し、表示だけ小数第2位の half-up。
"""

from __future__ import annotations

import json
import sqlite3
from fractions import Fraction
from typing import Any, Mapping

from n1.core import canonical
from n1.grading import evidence
from n1.grading.score import Pending, Score, display_half_up, fraction_json

FLAG = "要確認"
GROWTH = "伸びを確認"
OK = "該当なし"

P1_POINTS = 40
P2_POINTS = 60
MUTATION_POINTS = 10


def _value(x: Fraction) -> dict:
    return {**fraction_json(x), "display": display_half_up(x)}


def metrics(
    *, format_rate: Fraction | None, mutation: Score, p1: Score, p2: Score, rules: Mapping,
    p1_points: Fraction | int = P1_POINTS, p2_points: Fraction | int = P2_POINTS,
    mutation_points: Fraction | int = MUTATION_POINTS,
) -> dict:
    """{"format_gap": {...}, "delta": {...}}。各指標は {"value", "status"} か {"na": 理由}。

    満点は既定（v1 の 40・60・10）。配点を変えた v2 の試験では、その満点で割る（interfaces §9.9）。
    """
    out: dict[str, dict] = {}
    if format_rate is None:
        out["format_gap"] = {"na": "P1 凍結時の形式率を観測できない（適用規則が0件か記録がない）"}
    elif isinstance(mutation, Pending):
        out["format_gap"] = {"na": f"P2 変異の点が未判定（{mutation.reason}）"}
    elif mutation_points == 0:
        out["format_gap"] = {"na": "Quick check の配点が 0"}
    else:
        gap = 100 * (format_rate - Fraction(mutation) / mutation_points)
        status = FLAG if gap > _rule(rules, "m8_threshold_points") else OK
        out["format_gap"] = {"value": _value(gap), "status": status,
                             "format_rate": fraction_json(format_rate),
                             "mutation_rate": fraction_json(Fraction(mutation) / mutation_points)}
    pending = [f"{name}（{v.reason}）" for name, v in (("P1", p1), ("P2", p2)) if isinstance(v, Pending)]
    if pending:
        out["delta"] = {"na": "部別得点が未確定: " + "、".join(pending)}
    elif p1_points == 0 or p2_points == 0:
        out["delta"] = {"na": "P1 か P2 の配点が 0"}
    else:
        delta = 100 * (Fraction(p2) / p2_points - Fraction(p1) / p1_points)
        if delta <= _rule(rules, "delta_flag_low"):
            status = FLAG
        elif delta >= _rule(rules, "delta_note_high"):
            status = GROWTH
        else:
            status = OK
        out["delta"] = {"value": _value(delta), "status": status}
    return out


def _rule(rules: Mapping, name: str) -> Fraction:
    v = rules.get(name)
    if isinstance(v, bool) or not isinstance(v, (int, Mapping)):
        raise ValueError(f"マニフェストの rules.{name} が数でない")
    return Fraction(v["num"], v["den"]) if isinstance(v, Mapping) else Fraction(v)


def needs_review(result: Mapping) -> bool:
    """M9 のフラグ：①か②が「要確認」（②の「伸びを確認」は含めない）。"""
    return any((result.get(k) or {}).get("status") == FLAG for k in ("format_gap", "delta"))


def delta_available(result: Mapping) -> bool:
    return "value" in (result.get("delta") or {})


def p1_format_rate(conn: sqlite3.Connection, attempt_id: str) -> Fraction | None:
    """P1 snapshot の最新のゲート記録の形式率。"""
    p1 = evidence.snapshot(conn, attempt_id, "P1")
    if p1 is None:
        return None
    row = conn.execute(
        "SELECT format_rate_num, format_rate_den FROM gate_runs WHERE attempt_id=? AND snapshot_id=?"
        " ORDER BY rowid DESC LIMIT 1", (attempt_id, p1["snapshot_id"]),
    ).fetchone()
    if row is None or row["format_rate_den"] in (None, 0):
        return None
    return Fraction(row["format_rate_num"], row["format_rate_den"])


def quiz_source(conn: sqlite3.Connection, attempt_id: str) -> tuple[str | None, str | None]:
    """有効な Quiz の (source, fallback_reason)。ペア単位なので2問は同じ source になる。"""
    rows = conn.execute(
        "SELECT source, fallback_reason FROM quizzes WHERE attempt_id=? AND superseded_by IS NULL ORDER BY slot",
        (attempt_id,),
    ).fetchall()
    sources = {r["source"] for r in rows}
    if not sources:
        return None, None
    source = "reference" if "reference" in sources else "student_revision"
    reasons = sorted({r["fallback_reason"] for r in rows if r["fallback_reason"]})
    return source, ("、".join(reasons) or None)


def _slot_value(grade: Mapping[str, Any], slot_id: str) -> Score:
    return grade["slots"][slot_id]["value"]


def compute(conn: sqlite3.Connection, attempt_id: str, grade: Mapping[str, Any], rules: Mapping) -> dict:
    """成績（compute_grade の戻り値）から M8 を計算する。"""
    out = metrics(
        format_rate=p1_format_rate(conn, attempt_id),
        mutation=_slot_value(grade, "P2-MUTATION"),
        p1=grade["p1"], p2=grade["p2"], rules=rules,
        p1_points=grade.get("p1_max", P1_POINTS), p2_points=grade.get("p2_max", P2_POINTS),
        mutation_points=grade["slots"]["P2-MUTATION"]["points"],
    )
    source, reason = quiz_source(conn, attempt_id)
    out["source"] = source
    out["fallback_reason"] = reason
    return out


def m8_effect(attempt_id: str, grade_id: str, result: Mapping) -> tuple[str, tuple]:
    """m8_results の1行（READY の成績と同じ取引で書く）。"""
    return (
        "INSERT INTO m8_results(attempt_id, grade_id, format_gap_json, delta_json, source, fallback_reason)"
        " VALUES (?,?,?,?,?,?)",
        (attempt_id, grade_id, canonical.dumps(result["format_gap"]).decode("utf-8"),
         canonical.dumps(result["delta"]).decode("utf-8"), result["source"], result["fallback_reason"]),
    )


def _row_to_result(row: sqlite3.Row) -> dict:
    return {
        "grade_id": row["grade_id"],
        "format_gap": json.loads(row["format_gap_json"] or "{}"),
        "delta": json.loads(row["delta_json"] or "{}"),
        "source": row["source"],
        "fallback_reason": row["fallback_reason"],
        "created_at_utc": row["created_at_utc"],
    }


def m8_result(conn: sqlite3.Connection, attempt_id: str, grade_id: str | None = None) -> dict | None:
    """M8 の結果。grade_id を省けば最新の READY の成績に対するもの。"""
    if grade_id is None:
        g = conn.execute(
            "SELECT grade_id FROM grades WHERE attempt_id=? AND state='ready' ORDER BY rowid DESC LIMIT 1", (attempt_id,)
        ).fetchone()
        if g is None:
            return None
        grade_id = g["grade_id"]
    row = conn.execute("SELECT * FROM m8_results WHERE attempt_id=? AND grade_id=?", (attempt_id, grade_id)).fetchone()
    return None if row is None else _row_to_result(row)


SOURCES = ("student_revision", "reference")
METRICS = ("format_gap", "delta")


def _median(values: list[Fraction]) -> Fraction | None:
    """Fraction のままの中央値。偶数件は中央2件の平均。0件は None。"""
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2


def cohort_summary(conn: sqlite3.Connection, exam_version_id: str) -> dict:
    """試験の版ごとの source 別の参考集計（点・順位には使わない）。

    Attempt ごとに、m8_result と同じ選び方（最新の READY の成績の m8_results の1行）を1件だけ使う。
    N/A（value のない指標）は n に数えず、0 で埋めない。2つの source は混ぜない。
    """
    rows = conn.execute(
        "SELECT attempt_id FROM attempts WHERE exam_version_id=? ORDER BY attempt_id", (exam_version_id,),
    ).fetchall()
    values: dict[str, dict[str, list[Fraction]]] = {s: {m: [] for m in METRICS} for s in SOURCES}
    counts = {s: 0 for s in SOURCES}
    without_m8 = without_source = 0
    for row in rows:
        result = m8_result(conn, row["attempt_id"])
        if result is None:
            without_m8 += 1
            continue
        source = result["source"]
        if source not in values:
            without_source += 1
            continue
        counts[source] += 1
        for metric in METRICS:
            v = (result.get(metric) or {}).get("value")
            if isinstance(v, Mapping) and "num" in v and "den" in v:
                values[source][metric].append(Fraction(v["num"], v["den"]))
    out: dict[str, Any] = {"exam_version_id": exam_version_id, "sources": {}}
    for source in SOURCES:
        entry: dict[str, Any] = {"attempts": counts[source]}
        for metric in METRICS:
            med = _median(values[source][metric])
            entry[metric] = {"n": len(values[source][metric]), "median": None if med is None else _value(med)}
        out["sources"][source] = entry
    out["without_m8"] = without_m8
    out["without_source"] = without_source
    return out
