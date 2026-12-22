"""機械の枠（P1 契約・F2P・P2P）を runs・run_cases から読む（interfaces §9.6、設計 §6）。

    runs_machine_inputs(conn, attempt_id, *, resolver=None) -> dict

- P1 契約：P1 snapshot の purpose='p1_contract' の Run。分子は採点対象ケース（索引の
  p1_contract_scored_ids、前提検証を除く 22 件）のうち verdict='pass' の数。
- F2P・P2P：P2 snapshot の purpose='f2p'・'p2p' の Run。無ければ purpose='p2_contract' の Run の該当ケース。
  分子は P2 で verdict='pass' の数（F2P の「元から成功」も充足に数える。P2P の P1 由来の欠陥を
  新規回帰として二重に減らさない＝P2 の充足だけを数える）。
- 分母は Run ではなくマニフェストの索引（cases/index.json）の該当スイートの採点対象ケース数で決める。
- Run が無い・status='infra_error'（準備保留）・採点対象のケースが欠けているか invalid（欠測）なら未判定。
- result_json.runner == "fake" の Run も採点に使うが、戻り値の runs に runner を残し、Grade に記録する。
- P1 対応（P1-TRACE）は runs から決まらないので、ここでは返さない（未接続の未判定になる）。

Run の読み出しは L2 の `n1.runner.service.latest_run`（ok を優先し、無ければ最新）を使う。L2 が採点用の
読み出し関数を足したら `_load_run` だけを置き換える。
"""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping

from n1.change.materials import Resolver, default_resolver, load_json
from n1.contracts import StateConflict
from n1.core import attempts
from n1.core.manifest import get_exam_version
from n1.grading import evidence
from n1.runner import service as run_service
from n1.runner.compare import CaseVerdict, classify

INDEX_ITEM = "cases/index.json"
FAKE_RUNNER = "fake"


def _load_run(conn: sqlite3.Connection, snapshot_id: str, purpose: str) -> run_service.RunRecord | None:
    """接続点：L2 の採点用の読み出し関数が入ったらここを差し替える。"""
    return run_service.latest_run(conn, snapshot_id, purpose)


def suite_ids(index: Mapping[str, Any], card: str) -> dict[str, list[str]]:
    """採点対象のケース ID（分母）。p1_contract は前提検証を除く。"""
    scored = list(index.get("p1_contract_scored_ids") or [])
    declared = index.get("p1_contract_denominator")
    if declared is not None and declared != len(scored):
        raise ValueError("索引の p1_contract_denominator と採点対象 ID の数が一致しない")
    entries = (index.get("suites") or {}).get(card.lower()) or []
    return {
        "p1_contract": scored,
        "f2p": [e["case_id"] for e in entries if e.get("purpose") == "F2P"],
        "p2p": [e["case_id"] for e in entries if e.get("purpose") == "P2P"],
    }


def _run_info(run: run_service.RunRecord) -> dict:
    return {"run_id": run.run_id, "purpose": run.purpose, "status": run.status, "runner": run.runner,
            "snapshot_id": run.snapshot_id}


def _count(run: run_service.RunRecord | None, ids: list[str], label: str) -> tuple[dict, dict | None]:
    """(MachineInputs の1項目, Run の記録)。"""
    if run is None:
        return {"pending": f"{label} の Run がない"}, None
    info = _run_info(run)
    if run.status == "infra_error":
        reason = run.infra_reason or "infra_error"
        return {"pending": f"{label} の Run が障害で保留（{reason}）"}, info
    if run.status != "ok":
        return {"pending": f"{label} の Run の状態が {run.status}"}, info
    verdicts = {c.case_id: c.verdict for c in run.cases}
    missing = [cid for cid in ids if verdicts.get(cid) not in ("pass", "fail")]
    if missing:
        return {"pending": f"{label} のケースが欠測（{len(missing)} 件）"}, info
    passed = sum(1 for cid in ids if verdicts[cid] == "pass")
    return {"passed": passed, "denominator": len(ids), "run_id": run.run_id, "runner": run.runner}, info


def _p2_run(conn, p2_snapshot_id: str, purpose: str) -> run_service.RunRecord | None:
    """f2p・p2p の Run。無ければ（ok でなくても）p2_contract の Run。"""
    run = _load_run(conn, p2_snapshot_id, purpose)
    if run is not None and run.status == "ok":
        return run
    whole = _load_run(conn, p2_snapshot_id, "p2_contract")
    if whole is not None and (whole.status == "ok" or run is None):
        return whole
    return run


def maintenance(p1_run, p2_run, ids: list[str], purpose: str) -> dict | None:
    """D3 などの診断：P1・P2 の同じケースの結果名（compare.classify）。両方 ok のときだけ。"""
    if p1_run is None or p2_run is None or p1_run.status != "ok" or p2_run.status != "ok":
        return None
    v1 = {c.case_id: c.verdict for c in p1_run.cases}
    v2 = {c.case_id: c.verdict for c in p2_run.cases}
    out: dict[str, int] = {}
    for cid in ids:
        if cid not in v1 or cid not in v2 or v1[cid] is None or v2[cid] is None:
            name = "undetermined"
        else:
            name = classify(CaseVerdict(cid, v1[cid], []), CaseVerdict(cid, v2[cid], []), purpose)
        out[name] = out.get(name, 0) + 1
    return out


def runs_machine_inputs(conn: sqlite3.Connection, attempt_id: str, *, resolver: Resolver | None = None) -> dict:
    """MachineInputs の既定。形は grade._machine_sub の説明のとおり。"""
    att = attempts.get_attempt(conn, attempt_id)
    ev = get_exam_version(conn, att.exam_version_id)
    out: dict[str, Any] = {"runs": {}, "fake_runner": False}
    try:
        index = load_json(ev.manifest, INDEX_ITEM, resolver or default_resolver())
        ids = suite_ids(index, ev.selected_card)
    except (StateConflict, ValueError) as exc:
        reason = f"ケース索引を読めない（{exc}）"
        return {**out, "p1_contract": {"pending": reason}, "f2p": {"pending": reason}, "p2p": {"pending": reason}}

    p1 = evidence.snapshot(conn, attempt_id, "P1")
    if p1 is None:
        out["p1_contract"] = {"pending": "P1 の snapshot がない"}
    else:
        run = _load_run(conn, p1["snapshot_id"], "p1_contract")
        out["p1_contract"], info = _count(run, ids["p1_contract"], "P1 契約")
        out["runs"]["p1_contract"] = info
        out["p1_run_id"] = info["run_id"] if info else None

    p2 = evidence.snapshot(conn, attempt_id, "P2")
    p2_ids: list[str] = []
    for purpose, label in (("f2p", "F2P"), ("p2p", "P2P")):
        if p2 is None:
            out[purpose] = {"pending": "P2 の snapshot がない"}
            continue
        run = _p2_run(conn, p2["snapshot_id"], purpose)
        out[purpose], info = _count(run, ids[purpose], label)
        out["runs"][purpose] = info
        if info:
            p2_ids.append(info["run_id"])
        if p1 is not None:
            p1_run = _load_run(conn, p1["snapshot_id"], purpose) or _load_run(conn, p1["snapshot_id"], "p2_contract")
            diag = maintenance(p1_run, run, ids[purpose], purpose.upper())
            if diag is not None:
                out.setdefault("maintenance", {})[purpose] = diag
    out["p2_run_id"] = p2_ids[0] if p2_ids else None
    out["fake_runner"] = any(i and i.get("runner") == FAKE_RUNNER for i in out["runs"].values())
    return out
