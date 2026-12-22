"""生成ガード（M2）。状態が AUTHORING／REVISING 以外は 409、本人以外は 403。"""

from __future__ import annotations

from n1.contracts import Attempt, AttemptState, Forbidden, StateConflict

ALLOWED_STATES = (AttemptState.AUTHORING, AttemptState.REVISING)
_PHASE = {AttemptState.AUTHORING: "P1", AttemptState.REVISING: "P2"}


def check_allowed(att: Attempt, actor_id: str) -> None:
    """本人の Attempt で、生成を許す状態のときだけ通す。"""
    if att.student_id != actor_id:
        raise Forbidden("生成は Attempt の本人だけが使える")
    if att.state not in ALLOWED_STATES:
        raise StateConflict(f"この状態では生成できない（{att.state.value}）")


def phase_for_state(state: AttemptState) -> str:
    """生成を許す状態が属する段階（AUTHORING は P1、REVISING は P2）。"""
    try:
        return _PHASE[AttemptState(state)]
    except KeyError as exc:
        raise StateConflict(f"この状態では生成できない（{AttemptState(state).value}）") from exc
