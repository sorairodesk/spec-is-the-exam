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
- P1 対応（P1-TRACE）は L3 の `n1.specgate.p1_trace(conn, attempt_id)` を呼んだときに読み込む（lazy import）。
  点は confirmed / required × 10。関数が無ければ項目を入れない（「未接続」の未判定）。pending・required=0・
  値の不正・P1 snapshot との食い違いは未判定にする。
- Run の ID：p1_run_id は P1 契約の Run。p2_run_id は F2P と P2P が同じ Run（p2_contract）から来たときだけ
  置き、別々の Run なら None にする（L2 の contract_scores と同じ決め方）。個別の ID は f2p_run_id・
  p2p_run_id に置き、Grade の components にも残す。
"""

from __future__ import annotations

import importlib
import sqlite3
from typing import Any, Mapping

from n1.change.materials import Resolver, default_resolver, load_json
from n1.contracts import NotFound, StateConflict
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


def d3_value(maintenance: Mapping[str, Any] | None) -> dict | None:
    """D3 維持：固定 P2P のうち P1 で合格した数（kept＋new_regression）が分母、P2 でも合格した数（kept）が分子。

    maintenance は grade の state["machine"]["maintenance"]（上の maintenance の結果）。P2P の診断がない・
    判定できないケースがある・分母が 0 なら None（N/A）。採点の結果には使わない。
    """
    p2p = (maintenance or {}).get("p2p")
    if not isinstance(p2p, Mapping) or p2p.get("undetermined"):
        return None
    kept, regressed = int(p2p.get("kept", 0)), int(p2p.get("new_regression", 0))
    if kept + regressed <= 0:
        return None
    return {"numerator": kept, "denominator": kept + regressed}


def p1_trace_provider():
    """L3 の P1 追跡の関数。無ければ None（未接続）。"""
    try:
        mod = importlib.import_module("n1.specgate")
        fn = getattr(mod, "p1_trace")
    except (ImportError, AttributeError):
        return None
    return fn if callable(fn) else None


def _is_count(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def p1_trace_input(conn: sqlite3.Connection, attempt_id: str, p1_snapshot_id: str | None) -> dict | None:
    """P1-TRACE の項目。関数が無ければ None（項目を入れず「未接続」）。"""
    fn = p1_trace_provider()
    if fn is None:
        return None
    try:
        res = fn(conn, attempt_id)
    except (StateConflict, NotFound, RuntimeError) as exc:
        # 凍結した版や証拠の Git を読めないときも、成績の計算全体は落とさず P1-TRACE だけ未判定にする
        return {"pending": f"P1 追跡を判定できない（{exc}）"}
    if not isinstance(res, Mapping):
        return {"pending": "P1 追跡の戻り値が不正"}
    if res.get("pending"):
        return {"pending": "P1 追跡が未判定"}
    confirmed, required = res.get("confirmed"), res.get("required")
    if not _is_count(required) or not _is_count(confirmed):
        return {"pending": "P1 追跡の confirmed・required が整数でない"}
    if required <= 0:
        return {"pending": "P1 追跡の required が 0（未判定）"}
    if not 0 <= confirmed <= required:
        return {"pending": f"P1 追跡の confirmed {confirmed} が 0〜{required} の外"}
    snap = res.get("snapshot_id")
    if snap is not None and snap != p1_snapshot_id:
        return {"pending": "P1 追跡の snapshot が P1 snapshot と違う"}
    return {"passed": confirmed, "denominator": required, "snapshot_id": snap}


def runs_machine_inputs(conn: sqlite3.Connection, attempt_id: str, *, resolver: Resolver | None = None) -> dict:
    """MachineInputs の既定。形は grade._machine_sub の説明のとおり。"""
    att = attempts.get_attempt(conn, attempt_id)
    ev = get_exam_version(conn, att.exam_version_id)
    out: dict[str, Any] = {"runs": {}, "fake_runner": False}
    p1 = evidence.snapshot(conn, attempt_id, "P1")
    trace = p1_trace_input(conn, attempt_id, p1["snapshot_id"] if p1 else None)
    if trace is not None:
        out["p1_trace"] = trace
    try:
        index = load_json(ev.manifest, INDEX_ITEM, resolver or default_resolver())
        ids = suite_ids(index, ev.selected_card)
    except (StateConflict, ValueError) as exc:
        reason = f"ケース索引を読めない（{exc}）"
        return {**out, "p1_contract": {"pending": reason}, "f2p": {"pending": reason}, "p2p": {"pending": reason}}

    if p1 is None:
        out["p1_contract"] = {"pending": "P1 の snapshot がない"}
    else:
        run = _load_run(conn, p1["snapshot_id"], "p1_contract")
        out["p1_contract"], info = _count(run, ids["p1_contract"], "P1 契約", "p1_contract")
        out["runs"]["p1_contract"] = info
        out["p1_run_id"] = info["run_id"] if info else None

    p2 = evidence.snapshot(conn, attempt_id, "P2")
    for purpose, label in (("f2p", "F2P"), ("p2p", "P2P")):
        out[f"{purpose}_run_id"] = None
        if p2 is None:
            out[purpose] = {"pending": "P2 の snapshot がない"}
            continue
        run = _p2_run(conn, p2["snapshot_id"], purpose)
        out[purpose], info = _count(run, ids[purpose], label, purpose)
        out["runs"][purpose] = info
        if info:
            out[f"{purpose}_run_id"] = info["run_id"]
        if p1 is not None:
            p1_run = _load_run(conn, p1["snapshot_id"], purpose) or _load_run(conn, p1["snapshot_id"], "p2_contract")
            diag = maintenance(p1_run, run, ids[purpose], purpose.upper())
            if diag is not None:
                out.setdefault("maintenance", {})[purpose] = diag
    # 1つの列に2つの Run は入らない。F2P と P2P が同じ Run のときだけ置く（個別は f2p_run_id・p2p_run_id）
    same = out["f2p_run_id"] is not None and out["f2p_run_id"] == out["p2p_run_id"]
    out["p2_run_id"] = out["f2p_run_id"] if same else None
    out["fake_runner"] = any(i and i.get("runner") == FAKE_RUNNER for i in out["runs"].values())
    return out
