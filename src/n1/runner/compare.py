"""期待値との照合と F2P/P2P の分類。監督側だけで行う（期待値は worker に渡さない）。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from n1.contracts import CaseResult


@dataclass(frozen=True)
class CaseVerdict:
    """interfaces §4 の CaseVerdict（{"case_id", "verdict", "diff"}）。n1.contracts に無いのでここに置く。"""
    case_id: str
    verdict: Literal["pass", "fail", "invalid"]
    diff: list = field(default_factory=list)


class _Ctx:
    def __init__(self):
        self.bound: dict[str, str] = {}   # bind 名 -> 観測した loan_id
        self.seen: set[str] = set()       # これまでに出た loan_id


def _match(exp, act, path, ctx: _Ctx, diff: list) -> None:
    if isinstance(exp, str) and exp.startswith("$new:"):
        name = exp[5:]
        if not isinstance(act, str) or not act:
            diff.append({"path": path, "expected": exp, "actual": act})
        elif act in ctx.seen:
            diff.append({"path": path, "expected": "new id", "actual": act, "reason": "id_collision"})
        else:
            ctx.bound[name] = act
            ctx.seen.add(act)
        return
    if isinstance(exp, str) and exp.startswith("$") and "." in exp:
        name = exp[1:].split(".", 1)[0]
        if name not in ctx.bound or ctx.bound[name] != act:
            diff.append({"path": path, "expected": exp, "actual": act})
        return
    if isinstance(exp, dict):
        if not isinstance(act, dict) or set(exp) != set(act):
            diff.append({"path": path, "expected": exp, "actual": act})
            return
        for k in sorted(exp):
            _match(exp[k], act[k], path + "." + k, ctx, diff)
        return
    if isinstance(exp, list):
        if not isinstance(act, list) or len(exp) != len(act):
            diff.append({"path": path, "expected": exp, "actual": act})
            return
        for i, (e, a) in enumerate(zip(exp, act)):
            _match(e, a, "%s[%d]" % (path, i), ctx, diff)
        return
    if exp != act or type(exp) is not type(act):
        diff.append({"path": path, "expected": exp, "actual": act})


def _loan_ids(v, out: set, *, literal_only: bool = False) -> None:
    """値の中の loan_id（文字列）を集める。literal_only なら "$" で始まる参照を除く。"""
    if isinstance(v, dict):
        lid = v.get("loan_id")
        if isinstance(lid, str) and lid and not (literal_only and lid.startswith("$")):
            out.add(lid)
        for x in v.values():
            _loan_ids(x, out, literal_only=literal_only)
    elif isinstance(v, list):
        for x in v:
            _loan_ids(x, out, literal_only=literal_only)


def initial_loan_ids(script: dict | None) -> set[str]:
    """台本の init_library の initial_loans にある貸出 ID（{"$raw": ...} の要素は除く）。"""
    out: set[str] = set()
    for step in (script or {}).get("steps", []) or []:
        if not isinstance(step, dict) or step.get("call") != "init_library":
            continue
        loans = (step.get("args") or {}).get("initial_loans")
        if isinstance(loans, list):
            for e in loans:
                if isinstance(e, dict) and set(e) != {"$raw"} and isinstance(e.get("loan_id"), str):
                    out.add(e["loan_id"])
    return out


def compare(expected: dict, result: CaseResult, *, script: dict | None = None) -> CaseVerdict:
    """期待値と観測値を照合する。

    "$new:<bind>" は既存の ID と衝突しないことも確かめる（interfaces §3、P1-12）。既存の ID は、
    (1) 期待値に直書きされた loan_id（初期貸出など）、(2) 台本を渡したときは initial_loans の loan_id、
    (3) それより前の手順の観測値に出た loan_id。script は省略できる（省略時は (1) と (3)）。
    """
    cid = expected.get("case_id", result.case_id)
    if result.outcome in ("malformed", "missing"):
        return CaseVerdict(cid, "invalid", [{"reason": result.outcome}])
    if result.outcome != "completed":
        return CaseVerdict(cid, "fail", [{"reason": result.outcome}])
    exp_steps = expected["steps"]
    if len(exp_steps) != len(result.steps):
        return CaseVerdict(cid, "invalid", [{"reason": "step_count", "expected": len(exp_steps),
                                             "actual": len(result.steps)}])
    ctx, diff = _Ctx(), []
    _loan_ids(exp_steps, ctx.seen, literal_only=True)
    ctx.seen |= initial_loan_ids(script)
    for i, (e, a) in enumerate(zip(exp_steps, result.steps)):
        p = "steps[%d]" % i
        if a.kind != e["kind"]:
            diff.append({"path": p + ".kind", "expected": e["kind"], "actual": a.kind,
                         "exception": a.exception})
        elif e["kind"] == "return":
            _match(e["value"], a.value, p + ".value", ctx, diff)
        elif e["kind"] == "raise" and e["exception"] != a.exception:
            diff.append({"path": p + ".exception", "expected": e["exception"], "actual": a.exception})
        if a.kind == "return":
            _loan_ids(a.value, ctx.seen)
    return CaseVerdict(cid, "fail" if diff else "pass", diff)


def classify(p1: CaseVerdict, p2: CaseVerdict, purpose: str) -> str:
    if p1.verdict == "invalid" or p2.verdict == "invalid":
        return "undetermined"
    a, b = p1.verdict, p2.verdict
    if purpose == "F2P":
        if b == "fail":
            return "not_achieved"
        return "achieved" if a == "fail" else "already_satisfied"
    if purpose == "P2P":
        if a == "pass":
            return "kept" if b == "pass" else "new_regression"
        return "fixed_existing" if b == "pass" else "inherited_defect"
    raise ValueError("purpose must be F2P or P2P: %r" % purpose)
