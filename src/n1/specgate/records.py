"""ゲートの記録（gate_runs）を書く effect を作る。P1 凍結（L3）と P2 の提出（L4）で共用する。"""

from __future__ import annotations

from n1.core import canonical
from n1.core.db import new_id

from . import assets as assets_mod
from .gate import run_gate
from .spec import SpecDoc


def gate_for_snapshot(spec: SpecDoc, *, phase: str, assets: assets_mod.Assets | None = None) -> dict:
    """資産の現在の版で F01–F14 を判定する。"""
    a = assets or assets_mod.default()
    return run_gate(spec, phase=phase, ruleset_version=a.ruleset_version,
                    dictionary_version=a.dictionary_version, assets=a)


def gate_run_effect(attempt_id: str, snapshot_id: str, result: dict) -> tuple[str, tuple, str]:
    """(SQL, パラメータ, gate_run_id)。attempts.transition の effects に入れて同じ取引で書く。"""
    gate_run_id = new_id("g_")
    rate = result.get("format_rate")
    sql = (
        "INSERT INTO gate_runs(gate_run_id, attempt_id, snapshot_id, ruleset_version, dictionary_version,"
        " result_json, format_rate_num, format_rate_den) VALUES (?,?,?,?,?,?,?,?)"
    )
    params = (
        gate_run_id, attempt_id, snapshot_id, result["ruleset_version"], result["dictionary_version"],
        canonical.dumps(result).decode("utf-8"),
        rate["num"] if rate else None, rate["den"] if rate else None,
    )
    return sql, params, gate_run_id
