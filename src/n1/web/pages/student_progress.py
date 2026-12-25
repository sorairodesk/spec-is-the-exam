"""学生の 8 段階のうち、本当に終わった段階を 1 か所で決める。

左の欄の緑のチェックと、スマホの上の線は、この結果だけを元にする（画面ごとの「今の番号より前」では決めない）。
終わっていない段階は、前の段階を進めていても緑にしない。
"""

from __future__ import annotations

from typing import Any, Iterable

from n1.web.format import STATE_ORDER


def _reached(state: str, first: str) -> bool:
    return state in STATE_ORDER and STATE_ORDER.index(state) >= STATE_ORDER.index(first)


def completed_stages(state: str, *, repo_checks_passed: bool = False, stack_saved: bool = False,
                     booked: bool = False) -> frozenset[int]:
    """終わった段階の番号の集合。

    1 コードの提出：凍結されている。2 動くか：必須の確認がすべて通った。3 技術の選定理由：保存済み。
    4 規則の変更：変更カードを提出して修正の段階に入った。5 再提出：予想の段階に入った。
    6 クイック確認：口頭試問の待ちに入った。7 予約：枠を押さえている。8 当日：試験が終わった。
    """
    done: set[int] = set()
    if _reached(state, "FROZEN"):
        done.add(1)
        if repo_checks_passed:
            done.add(2)
    if stack_saved:
        done.add(3)
    if _reached(state, "REVISING"):
        done.add(4)
    if _reached(state, "PREDICTING"):
        done.add(5)
    if _reached(state, "ORAL_PENDING"):
        done.add(6)
    if booked or _reached(state, "READY"):
        done.add(7)
    if state == "FINAL":
        done.add(8)
    return frozenset(done)


def done_marks(done: Iterable[int], total: int = 8) -> list[bool]:
    """段階 1..total ごとの「終わった」。左の欄とスマホの線はこの並びを使う。"""
    finished = set(done)
    return [i in finished for i in range(1, total + 1)]


def runs_passed(facts: Any) -> bool:
    """P1 の必須の確認がすべて通ったか（facts は submit_steps.runs_facts の結果。なければ False）。"""
    if not isinstance(facts, dict):
        return False
    from n1.web.pages.submit_steps import CHECKED, required_checks
    rows = required_checks(facts)
    return bool(rows) and all(r[1] == CHECKED for r in rows)
