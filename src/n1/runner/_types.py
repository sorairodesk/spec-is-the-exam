"""interfaces.md §4 と同じ形の一時的な dataclass。

Day 2 に L1 の `n1.contracts` ができたら、このファイルを消して import を置き換える。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass(frozen=True)
class StepObservation:
    index: int
    kind: Literal["state", "return", "raise"]
    value: Any | None
    exception: str | None


@dataclass(frozen=True)
class CaseResult:
    case_id: str
    request_nonce: str
    outcome: Literal["completed", "case_timeout", "case_memory", "case_output_limit", "malformed", "missing"]
    steps: tuple[StepObservation, ...]
    stdout_ref: str | None
    stderr_ref: str | None
    wall_ms: int


@dataclass(frozen=True)
class RunResult:
    run_id: str
    schema: str
    status: Literal["ok", "infra_error"]
    infra_reason: str | None
    image_digest: str
    limits_id: str
    cases: tuple[CaseResult, ...]
    started_at_utc: str
    ended_at_utc: str
    supervisor_log_ref: str


@dataclass(frozen=True)
class RunMeta:
    run_id: str
    exam_version_id: str | None = None
    attempt_id: str | None = None
    snapshot_id: str | None = None


@dataclass(frozen=True)
class CaseVerdict:
    case_id: str
    verdict: Literal["pass", "fail", "invalid"]
    diff: list = field(default_factory=list)
