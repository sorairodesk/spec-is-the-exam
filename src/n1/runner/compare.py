"""期待値との照合と F2P/P2P の分類。監督側だけで行う（期待値は worker に渡さない）。"""
from __future__ import annotations

from ._types import CaseResult, CaseVerdict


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


def compare(expected: dict, result: CaseResult) -> CaseVerdict:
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
    for i, (e, a) in enumerate(zip(exp_steps, result.steps)):
        p = "steps[%d]" % i
        if a.kind != e["kind"]:
            diff.append({"path": p + ".kind", "expected": e["kind"], "actual": a.kind,
                         "exception": a.exception})
        elif e["kind"] == "return":
            _match(e["value"], a.value, p + ".value", ctx, diff)
        elif e["kind"] == "raise" and e["exception"] != a.exception:
            diff.append({"path": p + ".exception", "expected": e["exception"], "actual": a.exception})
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
