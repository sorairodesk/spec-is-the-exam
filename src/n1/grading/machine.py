"""機械の枠（P1 契約・F2P・P2P）を runs・run_cases から読む（interfaces §9.6、設計 §6）。

    runs_machine_inputs(conn, attempt_id, *, resolver=None) -> dict

- P1 契約：P1 snapshot の purpose='p1_contract' の Run。点は L2 の run_score の scored（前提検証を除く 22 件）。
- F2P・P2P：P2 snapshot の purpose='f2p'・'p2p' の Run の scored。無ければ purpose='p2_contract' の Run の
  内訳（groups の F2P・P2P）。点は P2 の充足だけを数える（F2P の「元から成功」も充足に数え、P2P の P1 由来の
  欠陥を新規回帰として二重に減らさない）。
- 分母は L2 がマニフェストの索引から決めた件数。L5 でも索引（cases/index.json）の件数と照らす。
- Run が無い・status='infra_error'（準備保留）・採点対象のケースが欠けているか invalid（欠測）なら未判定。
  L2 の contract_scores はこの区別と保留の理由を返さないので、L5 は Run ごとに latest_run と run_score で読む。
- result_json.runner == "fake" の Run も採点に使うが、戻り値の runs に runner を残し、Grade に記録する。
- P1 対応（P1-TRACE）は runs から決まらないので、ここでは返さない（未接続の未判定になる）。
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
GROUPS = {"f2p": "F2P", "p2p": "P2P"}


def _load_run(conn: sqlite3.Connection, snapshot_id: str, purpose: str) -> run_service.RunRecord | None:
    """(snapshot, purpose) の Run。L2 の latest_run は snapshot の code_sha で絞り、ok を優先する。"""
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


def _score_of(run: run_service.RunRecord, purpose: str) -> tuple[int, int] | None:
    """L2 の run_score から (合格, 分母)。p2_contract の Run から f2p・p2p を読むときは内訳を使う。"""
    sc = run_service.run_score(run)
    if sc is None:
        return None
    if run.purpose == "p2_contract" and purpose in GROUPS:
        g = sc.groups.get(GROUPS[purpose])
        return None if not g else (g["pass"], g["total"])
    return sc.scored_pass, sc.scored_total


def _count(run: run_service.RunRecord | None, ids: list[str], label: str, purpose: str) -> tuple[dict, dict | None]:
    """(MachineInputs の1項目, Run の記録)。

    点は L2 の run_score（result_json.scoring）から読む。L2 は Run に無いケースを不合格に数えるが、
    L5 では採点対象のケースが欠けているか invalid なら欠測として未判定にする（0 点にしない）。
    分母は索引の件数と照らし、食い違えば未判定にする。
    """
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
    score = _score_of(run, purpose)
    if score is None:
        return {"pending": f"{label} の Run に採点の材料（scoring）がない"}, info
    passed, denominator = score
    if denominator != len(ids):
        return {"pending": f"{label} の Run の分母 {denominator} が索引の {len(ids)} と違う"}, info
    return {"passed": passed, "denominator": denominator, "run_id": run.run_id, "runner": run.runner}, info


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
        out["p1_contract"], info = _count(run, ids["p1_contract"], "P1 契約", "p1_contract")
        out["runs"]["p1_contract"] = info
        out["p1_run_id"] = info["run_id"] if info else None

    p2 = evidence.snapshot(conn, attempt_id, "P2")
    p2_ids: list[str] = []
    for purpose, label in (("f2p", "F2P"), ("p2p", "P2P")):
        if p2 is None:
            out[purpose] = {"pending": "P2 の snapshot がない"}
            continue
        run = _p2_run(conn, p2["snapshot_id"], purpose)
        out[purpose], info = _count(run, ids[purpose], label, purpose)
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
