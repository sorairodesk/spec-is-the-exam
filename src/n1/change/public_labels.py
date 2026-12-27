"""影響予測の選択肢に添える公開用の文（設計 §5 の採点単位は公開 R/AC ID）。

番号だけでは台帳での意味が学生に分からないので、中立な文を全部の番号に付ける。
文は変更カードによらず同じで、鍵（変更・維持の集合）を一切読まない。
番号と台帳の title が、文を書いたときのものと両方一致する番号にだけ文を返す。
別の台帳が違う意味で同じ番号を使っても、その文は出ない。
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

# 番号: (文を書いたときの台帳の title, 学生に見せる文)。title は照合にだけ使い、返さない。
_LABELS = {
    "R1": ("貸出登録", "Checking out a copy"),
    "R2": ("初期状態", "Starting state"),
    "R3": ("貸出期間", "Loan period"),
    "R4": ("返却", "Returning a copy"),
    "R5": ("照会", "Looking up loans"),
    "A1": ("貸出中の本の重複貸出を AlreadyLoaned で拒否する",
           "A copy that is already on loan cannot be borrowed again (AlreadyLoaned)"),
    "A2": ("期限は貸出日に期間の日数を足した日。標準期間は版で変わる",
           "The due date is the checkout date plus the loan period in days"),
    "A3": ("期限を超えた日数に応じた延滞料を返す。期限当日以前は0円",
           "A late return has a late fee; on or before the due date the fee is 0"),
    "A4": ("期間の誤り。負数は InvalidPeriod、0日は版により貸出可または ZeroPeriod",
           "Loan period values: what happens with a negative or zero number of days"),
    "A5": ("貸出中一覧は copy_id の昇順", "The list of active loans is in copy_id order"),
    "A6": ("未知の蔵書・利用者は UnknownCopy・UnknownBorrower",
           "Unknown copies and borrowers are rejected (UnknownCopy, UnknownBorrower)"),
    "A7": ("再返却は AlreadyReturned、貸出日より前の返却は InvalidDate",
           "Returning twice, or before the checkout date, is rejected (AlreadyReturned, InvalidDate)"),
    "A8": ("期限照会は貸出時に確定した期限を返す",
           "Looking up a due date gives the date fixed at checkout"),
    "A9": ("初期化ごとに独立した状態を作り、初期貸出を反映する",
           "Each initialization makes its own separate state, including any starting loans"),
}


def public_labels(ledger: Mapping[str, Any], ids: Iterable[str]) -> dict[str, str]:
    """{番号: 公開用の文}。番号か台帳の title が合わない番号は含めない。"""
    titles = {item.get("id"): item.get("title")
              for group in ("requirements", "acceptance_criteria")
              for item in ledger.get(group, ())}
    return {cid: _LABELS[cid][1] for cid in ids
            if cid in _LABELS and titles.get(cid) == _LABELS[cid][0]}
