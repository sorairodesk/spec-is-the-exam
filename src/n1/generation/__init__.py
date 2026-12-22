"""L3 生成（interfaces.md §7、設計 §3.2 M2）。

既定の提供者は ReplayProvider で、保存済みの生成物を返すだけにする。外部の LLM は呼ばない。
生成の許可は AUTHORING／REVISING だけ（ガードはサーバー側の check_allowed）。
生成に渡す入力は学生の仕様（spec_json）だけで、期待値・鍵・カードは渡さない。
"""

from .guard import (
    ALLOWED_STATES,
    PREDICTION_NOT_FIXED,
    check_allowed,
    check_allowed_in,
    phase_for_state,
    require_part2_open,
)
from .provider import (
    DEFAULT_REPLAY_DIR,
    REPLAY_DIR_ENV,
    REPLAY_SCHEMA,
    GenerationArtifact,
    GenerationProvider,
    GenerationUnavailable,
    ReplayProvider,
    default_provider,
    resolve_replay_dir,
)

__all__ = [
    "ALLOWED_STATES", "PREDICTION_NOT_FIXED", "check_allowed", "check_allowed_in", "phase_for_state",
    "require_part2_open",
    "DEFAULT_REPLAY_DIR", "REPLAY_DIR_ENV", "REPLAY_SCHEMA", "GenerationArtifact", "GenerationProvider",
    "GenerationUnavailable", "ReplayProvider", "default_provider", "resolve_replay_dir",
]
