"""生成ガード（M2）。状態が AUTHORING／REVISING 以外は 409、本人以外は 403。"""

from __future__ import annotations

import sys

from n1.contracts import Attempt, AttemptState, Forbidden, StateConflict

ALLOWED_STATES = (AttemptState.AUTHORING, AttemptState.REVISING)
_PHASE = {AttemptState.AUTHORING: "P1", AttemptState.REVISING: "P2"}


def check_allowed(att: Attempt, actor_id: str) -> None:
    """本人の Attempt で、生成を許す状態のときだけ通す。"""
    if att.student_id != actor_id:
        raise Forbidden("生成は Attempt の本人だけが使える")
    if att.state not in ALLOWED_STATES:
        raise StateConflict(f"この状態では生成できない（{att.state.value}）")


PREDICTION_NOT_FIXED = "影響予測が確定するまで Part 2 は開けない"


def _l4_require_prediction_fixed():
    """L4 の n1.change.require_prediction_fixed（interfaces §9.4）。

    n1.change がまだない（L4 が未統合）ときは None。モジュールの中の import 失敗は隠さない。
    """
    try:
        import n1.change  # noqa: F401
        # `import n1.change as m` は親パッケージの属性を先に見るので、sys.modules の登録を正とする。
        module = sys.modules["n1.change"]
    except ModuleNotFoundError as exc:
        if exc.name in ("n1.change", "n1"):
            return None
        raise
    func = getattr(module, "require_prediction_fixed", None)
    return func if callable(func) else None


def require_part2_open(conn, att: Attempt) -> None:
    """REVISING（Part 2）の生成・改訂の前に、影響予測が確定していることを L4 で確かめる。

    AUTHORING（Part 1）では何もしない。L4 がまだ使えないときは、予測が確定していないのと同じ 409。
    """
    if AttemptState(att.state) != AttemptState.REVISING:
        return
    func = _l4_require_prediction_fixed()
    if func is None:
        raise StateConflict(PREDICTION_NOT_FIXED + "（L4 の n1.change が未接続）")
    func(conn, att.attempt_id)


def check_allowed_in(conn, att: Attempt, actor_id: str) -> None:
    """check_allowed に、Part 2 の予測確定の確認（require_part2_open）を足したもの。"""
    check_allowed(att, actor_id)
    require_part2_open(conn, att)


def phase_for_state(state: AttemptState) -> str:
    """生成を許す状態が属する段階（AUTHORING は P1、REVISING は P2）。"""
    try:
        return _PHASE[AttemptState(state)]
    except KeyError as exc:
        raise StateConflict(f"この状態では生成できない（{AttemptState(state).value}）") from exc
