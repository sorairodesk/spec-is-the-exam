"""P1 対応（P1-TRACE、設計 §6）の採点に使う値。

教員台帳（materials/ledger/teacher-ledger.json）の必須の R→AC の組ごとに、P1 で凍結した版（仕様・コード・テスト）
の中で、同じ ID の対応が実在するかを確かめる。確かめ方は M3 行列と同じ AST 突合で、学生コードは実行しない。

1組を「確認できた」（status=confirmed）とする条件：
- 凍結した仕様の trace に、その R と AC の行があり、M3 のセルが linked（R→AC→実装→テストがすべて解決する）。
- trace の実装シンボルが、台帳でその AC に結び付いた公開操作（library_submission.<操作名>）である。
- 対応するテストの本体が空でない（m8-rules.json の empty_test_rule。pass・docstring だけ・assert を1つも含まない
  テストは数えない）。assert 文か、名前が assert で始まる呼び出し（self.assertEqual など）を assert とみなす。

DB には書かない。同じ凍結版と台帳なら、何度呼んでも同じ結果を返す。
"""

from __future__ import annotations

import ast

from n1.contracts import NotFound
from n1.core.evidence import EvidenceStore

from .m3 import SPEC_PATH, default_ledger, find_snapshot, read_snapshot
from .spec import parse
from .trace_matrix import SUBMISSION_MODULE, _ledger_operations, matrix

PHASE = "P1"
CONFIRMED = "confirmed"
PENDING = "pending"


def required_pairs(ledger: dict) -> list[tuple[str, str, frozenset]]:
    """台帳の必須の (R, AC, 公開操作の呼び出し名の集合)。順序は台帳の要件順、その中の acs 順。"""
    calls = _ledger_operations(ledger)
    ac_ops = {}
    for a in ledger.get("acceptance_criteria", []):
        if isinstance(a, dict) and isinstance(a.get("id"), str):
            ac_ops[a["id"]] = (a.get("requirement"), frozenset(calls.get(op, op) for op in a.get("ops", []) or []))
    out = []
    for r in ledger.get("requirements", []):
        if not (isinstance(r, dict) and isinstance(r.get("id"), str)):
            continue
        for ac_id in r.get("acs", []) or []:
            owner, ops = ac_ops.get(ac_id, (r["id"], frozenset()))
            if owner == r["id"]:
                out.append((r["id"], ac_id, ops))
    return out


def _has_assert(node: ast.AST) -> bool:
    for n in ast.walk(node):
        if isinstance(n, ast.Assert):
            return True
        if isinstance(n, ast.Call):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
            if name.lower().startswith("assert"):
                return True
    return False


def is_empty_test(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    body = list(node.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]
    if all(isinstance(s, ast.Pass) or (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant)) for s in body):
        return True
    return not _has_assert(node)


def _test_node(test_files: dict, ev: dict):
    """M3 の根拠（file・name・start_line）が指すテスト関数の AST。見つからなければ None。"""
    text = test_files.get(ev.get("file"))
    if text is None:
        return None
    try:
        tree = ast.parse(text, filename=ev["file"])
    except (SyntaxError, ValueError):
        return None
    short = str(ev.get("name", "")).rsplit(".", 1)[-1]
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == short \
                and n.lineno == ev.get("start_line"):
            return n
    return None


def _judge(cell, ops: frozenset, test_files: dict) -> str:
    if cell.status != "linked":
        return cell.reason_code
    parts = (cell.symbol or "").split(".")
    if len(parts) != 2 or parts[0] != SUBMISSION_MODULE or parts[1] not in ops:
        return "symbol_not_operation"
    test_ev = next((e for e in cell.evidence if e.get("kind") == "test"), None)
    node = _test_node(test_files, test_ev) if test_ev else None
    if node is None:
        return "test_not_found"
    if is_empty_test(node):
        return "test_empty"
    return CONFIRMED


def _absent_reason(spec_data: dict, r_id: str, ac_id: str) -> str:
    reqs = {r.get("id") for r in spec_data.get("requirements", [])}
    if r_id not in reqs:
        return "requirement_absent"
    ac = next((a for a in spec_data.get("acceptance_criteria", []) if a.get("id") == ac_id), None)
    if ac is None:
        return "ac_absent"
    if r_id not in (ac.get("requirements") or []):
        return "ac_not_linked_to_requirement"
    return "trace_absent"


def p1_trace(conn, attempt_id: str, *, store: EvidenceStore | None = None, ledger: dict | None = None) -> dict:
    """P1-TRACE の値：{"confirmed", "required", "pending", "snapshot_id", "items"}。

    items は台帳の必須の組ごとに {"r_id", "ac_id", "symbol", "test_id", "status"}。status は confirmed か、
    確認できなかった理由のコード（trace_absent、symbol_not_found、test_empty など）。P1 が未凍結なら
    pending=True、confirmed=0、snapshot_id=None で、items の status は pending。
    attempt がなければ NotFound、凍結した版を証拠の Git から読めなければ NotFound を送出する。
    """
    ledger = ledger if ledger is not None else default_ledger()
    pairs = required_pairs(ledger)
    try:
        snap = find_snapshot(conn, attempt_id, PHASE)
    except NotFound:
        from n1.core import attempts
        attempts.get_attempt(conn, attempt_id)  # attempt そのものがなければ NotFound のまま送出する
        return {"confirmed": 0, "required": len(pairs), "pending": True, "snapshot_id": None,
                "items": [{"r_id": r, "ac_id": a, "symbol": None, "test_id": None, "status": PENDING}
                          for r, a, _ in pairs]}

    if store is None:
        from .service import evidence_store_for
        store = evidence_store_for(conn)
    spec_json, code, tests = read_snapshot(store, snap)
    spec = parse(spec_json)
    m = matrix(spec, code, tests, ledger, spec_file=SPEC_PATH)
    trace_cells = [c for c in m.cells if c.key.startswith("trace[")]

    items = []
    for r_id, ac_id, ops in pairs:
        cells = [c for c in trace_cells if c.requirement == r_id and c.ac == ac_id]
        chosen, status = None, None
        for c in cells:
            s = _judge(c, ops, tests)
            if chosen is None or s == CONFIRMED:
                chosen, status = c, s
            if s == CONFIRMED:
                break
        if chosen is None:
            status = _absent_reason(spec.data, r_id, ac_id)
        items.append({"r_id": r_id, "ac_id": ac_id,
                      "symbol": chosen.symbol if chosen else None,
                      "test_id": chosen.test_id if chosen else None,
                      "status": status})
    return {"confirmed": sum(1 for i in items if i["status"] == CONFIRMED), "required": len(pairs),
            "pending": False, "snapshot_id": snap.snapshot_id, "items": items}
