"""層間の型（docs/plan/interfaces.md §4・§6・§7）。他層はここから import する。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal, Mapping

SPEC_SCHEMA = "n1.spec/v1"
CASE_SCHEMA = "n1.case/v1"
RUN_SCHEMA = "n1.run/v1"
MANIFEST_SCHEMA = "n1.manifest/v1"


# ---------------------------------------------------------------- 列挙

class AttemptState(str, Enum):
    DRAFT = "DRAFT"
    AUTHORING = "AUTHORING"
    FROZEN = "FROZEN"
    CHANGE_OPEN = "CHANGE_OPEN"
    REVISING = "REVISING"
    PREDICTING = "PREDICTING"
    ORAL_PENDING = "ORAL_PENDING"
    READY = "READY"
    FINAL = "FINAL"


class Phase(str, Enum):
    DRAFT0 = "DRAFT0"
    P1 = "P1"
    P2 = "P2"


class Role(str, Enum):
    STUDENT = "student"
    PROFESSOR = "professor"


class Card(str, Enum):
    C2 = "C2"
    C1 = "C1"
    C6 = "C6"
    C7 = "C7"


class Visibility(str, Enum):
    PUBLIC = "public"
    STAFF = "staff"


class RunStatus(str, Enum):
    OK = "ok"
    INFRA_ERROR = "infra_error"


class CaseOutcome(str, Enum):
    COMPLETED = "completed"
    CASE_TIMEOUT = "case_timeout"
    CASE_MEMORY = "case_memory"
    CASE_OUTPUT_LIMIT = "case_output_limit"
    MALFORMED = "malformed"
    MISSING = "missing"


# ---------------------------------------------------------------- §4 Run の結果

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


# runs 表の purpose・phase の値と、契約 Run の実行方式（interfaces §9.6）。schema.sql の CHECK と同じ集合。
RUN_PURPOSES = ("p1_contract", "p2_contract", "f2p", "p2p", "mutation")
RUN_PHASES = ("P1", "P2")
RUNNER_MODES = ("podman", "fake")


# ---------------------------------------------------------------- 証拠・版

@dataclass(frozen=True)
class EvidenceKey:
    course_id: str
    exam_version_id: str
    manifest_sha: str
    attempt_id: str
    p1_snapshot_id: str | None
    p2_snapshot_id: str | None
    change_release_id: str | None


@dataclass(frozen=True)
class SnapshotRef:
    attempt_id: str
    phase: Literal["DRAFT0", "P1", "P2"]
    snapshot_id: str
    spec_sha: str | None
    code_sha: str | None
    student_test_sha: str | None


@dataclass(frozen=True)
class ExamVersion:
    exam_version_id: str
    course_id: str
    manifest_schema: str
    manifest_sha256: str
    approved_by: str | None
    approved_at_utc: str | None
    selected_card: str
    manifest: Mapping[str, Any] = field(compare=False, default_factory=dict)


@dataclass(frozen=True)
class Attempt:
    attempt_id: str
    course_id: str
    exam_version_id: str
    student_id: str
    state: AttemptState
    revision: int
    deadline_utc: str | None


@dataclass(frozen=True)
class Problem:
    """manifest.verify が返す問題。"""

    code: str
    item_id: str | None
    message: str


# ---------------------------------------------------------------- エラー（HTTP 状態つき）

class N1Error(Exception):
    status = 500
    code = "internal"

    def __init__(self, message: str = ""):
        super().__init__(message or self.code)
        self.message = message or self.code


class Unauthenticated(N1Error):
    status = 401
    code = "unauthenticated"


class Forbidden(N1Error):
    status = 403
    code = "forbidden"


class NotFound(N1Error):
    status = 404
    code = "not_found"


class StateConflict(N1Error):
    status = 409
    code = "state_conflict"


class RevisionConflict(N1Error):
    status = 409
    code = "revision_conflict"


class IdempotencyConflict(N1Error):
    status = 409
    code = "idempotency_conflict"


class InvalidRequest(N1Error):
    status = 422
    code = "invalid_request"


__all__ = [n for n in dir() if not n.startswith("_") and n not in {"annotations", "dataclass", "field", "Enum", "Any", "Literal", "Mapping"}]
