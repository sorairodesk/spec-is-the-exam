"""学生の 8 段階の導線（L6）。段階ごとの URL と、どの状態から開けるか、状態に合う入口を 1 か所で決める。

状態の判定はここ（サーバー側）で行う。各段階の画面が開く条件を変えないよう、画面側の既存の条件より広げない。
"""

from __future__ import annotations

from n1.api.render import escape as e
from n1.web.format import STATE_ORDER
from n1.web.strings import t

# 段階の番号 → URL の末尾（/ui/attempts/{attempt_id}/<末尾>）
STAGE_PATHS = {1: "submit", 2: "runs", 3: "stack", 4: "change", 5: "again", 6: "quick", 7: "booking", 8: "day"}

# 段階の番号 → その段階を開ける最初の状態
OPEN_FROM = {1: "DRAFT", 2: "FROZEN", 3: "DRAFT", 4: "CHANGE_OPEN", 5: "FROZEN", 6: "PREDICTING",
             7: "ORAL_PENDING", 8: "ORAL_PENDING"}

# 状態 → 学生が次に進む段階（DRAFT は詳細画面で仕様を書く段階なので、入口を置かない）
ENTRY_STAGE = {"AUTHORING": 1, "FROZEN": 2, "CHANGE_OPEN": 4, "REVISING": 5, "PREDICTING": 6,
               "ORAL_PENDING": 7, "READY": 8, "FINAL": 8}


def stage_url(attempt_id: str, stage: int) -> str:
    return f"/ui/attempts/{attempt_id}/{STAGE_PATHS[stage]}"


def stage_name(stage: int) -> str:
    return t(f"stage_name_{stage}")


def stage_open(state: str, stage: int) -> bool:
    """この状態の Attempt で、その段階を開けるか。"""
    if state not in STATE_ORDER:
        return False
    return STATE_ORDER.index(state) >= STATE_ORDER.index(OPEN_FROM[stage])


def stage_links(attempt_id: str, state: str) -> dict[int, str]:
    """開ける段階だけの {番号: URL}。開けない段階は含めない。"""
    return {n: stage_url(attempt_id, n) for n in STAGE_PATHS if stage_open(state, n)}


def entry_stage(state: str) -> int | None:
    return ENTRY_STAGE.get(state)


def next_button(attempt_id: str, state: str, current: int, *, label_key: str = "student_next_stage",
                to_stage: int | None = None) -> str:
    """終わった段階の「次の段階へ」のボタン。次の段階を開けるときだけ出す（URL は今ある段階の URL）。

    to_stage を渡すと、current + 1 ではなくその段階へ進める（2 段階目の次は 4 段階目、など）。
    """
    nxt = to_stage if to_stage is not None else current + 1
    if nxt not in STAGE_PATHS or not stage_open(state, nxt):
        return ""
    return (f'<a class="btn btn-advance" href="{e(stage_url(attempt_id, nxt))}">'
            f'{e(t(label_key, name=stage_name(nxt)))}</a>')


def done_strip(chips: str, button_html: str = "", waiting: str = "") -> str:
    """段階の「済んだこと」の札と、次の段階のボタンの 1 行。ボタンが出せないときは待つ理由を 1 文で出す。"""
    tail = button_html or (f'<span class="hint">{e(waiting)}</span>' if waiting else "")
    return f'<p class="stage-next stage-done">{chips}{tail}</p>'


def lead(text: str) -> str:
    """h1 の下の 1 文。何の画面で、次に何をするかを書く。"""
    return f'<p class="stage-lead">{e(text)}</p>'
