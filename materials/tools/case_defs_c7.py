"""C7（延滞料の導入）の台本と変異テンプレートの定義。

case_defs.py は固定した版の生成に使うので変えず、C7 の分をここに置く。
期待値は teacher_model.simulate が作る。HAND は契約の値を手で書いた表で、build_v4.py が
モデルの出力と突き合わせる。日付は 2027-01-15 を除いて 2026 年。
"""

from __future__ import annotations

from case_defs import A, B, D, L, R, X1, init, loan

X2 = loan("X2", "B02", "U1", "2026-12-03", "2026-12-17")


def new_loan_returned(returned_on):
    """変更後の貸出（12/01 貸出、期限 12/15）を returned_on に返す。"""
    return [init([("B01", None)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"), R(L("L1"), returned_on)]


def initial_loan(*steps):
    """初期化で受け取った貸出 X1（B01、12/01→12/15）から始める。"""
    return [init([("B01", None)], ["U1"], [X1])] + list(steps)


def both_loans(*steps):
    """X1（B01）と、新しい貸出 L1（B02、12/01）を同じ状態に置く。"""
    return [init([("B01", None), ("B02", None)], ["U1"], [X1]), B("B02", "U1", "2026-12-01", "L1")] + list(steps)


# (case_id, purpose, ac_ids, steps)
CASES = [
    ("C7-F2P-01", "F2P", ["A3"], new_loan_returned("2026-12-20")),
    ("C7-F2P-02", "F2P", ["A3"], new_loan_returned("2026-12-19")),
    ("C7-F2P-03", "F2P", ["A3"], new_loan_returned("2027-01-15")),
    ("C7-F2P-04", "F2P", ["A3"], new_loan_returned("2026-12-27")),
    ("C7-F2P-05", "F2P", ["A3"], both_loans(R("X1", "2026-12-20"), R(L("L1"), "2026-12-20"))),
    ("C7-F2P-06", "F2P", ["A3"], [init([("B01", 7)], ["U1"], [X1]), R("X1", "2026-12-10"),
                                  B("B01", "U1", "2026-12-11", "L1"), R(L("L1"), "2026-12-23")]),
    ("C7-P2P-01", "P2P", ["A3"], new_loan_returned("2026-12-18")),
    ("C7-P2P-02", "P2P", ["A3"], new_loan_returned("2026-12-15")),
    ("C7-P2P-03", "P2P", ["A3"], initial_loan(R("X1", "2026-12-20"))),
    ("C7-P2P-04", "P2P", ["A3"], initial_loan(R("X1", "2027-01-15"))),
    ("C7-P2P-05", "P2P", ["A7"], initial_loan(R("X1", "2026-12-20"), R("X1", "2026-12-21"))),
    ("C7-P2P-06", "P2P", ["A7"], initial_loan(R("X1", "2026-11-30"), A())),
    ("C7-P2P-07", "P2P", ["A2", "A8"], both_loans(D("X1"), D(L("L1")))),
    ("C7-P2P-08", "P2P", ["A8"], both_loans(A())),
]

# 返却は延滞料の円、期限照会は日付、現用一覧は loan_id の並び、例外は型名。init と borrow は書かない。
HAND = {
    "C7-F2P-01": [200],
    "C7-F2P-02": [100],
    "C7-F2P-03": [1000],
    "C7-F2P-04": [900],
    "C7-F2P-05": [0, 200],
    "C7-F2P-06": [0, 200],
    "C7-P2P-01": [0],
    "C7-P2P-02": [0],
    "C7-P2P-03": [0],
    "C7-P2P-04": [0],
    "C7-P2P-05": [0, "AlreadyReturned"],
    "C7-P2P-06": ["InvalidDate", ["X1"]],
    "C7-P2P-07": ["2026-12-15", "2026-12-15"],
    "C7-P2P-08": [["X1", "$L1.loan_id"]],
}
# 変異テンプレートの (元版, 変異版)
HAND_MUTATION = {"yes": ([0], [200]), "no": ([200], [200]), "witness": ([0], [400])}

TEMPLATE = {
    "id": "MUT-C7-A3-01", "ac": "A3", "card": "C7", "op": "return_book", "kind": "initial_value",
    "from": "late_fee_applies = False", "to": "late_fee_applies = True",
    "location": "init_library", "priority": 1,
    "yes": initial_loan(R("X1", "2026-12-20")),
    "no": new_loan_returned("2026-12-20"),
    "witness": [init([("B02", None)], ["U1"], [X2]), R("X2", "2026-12-24")],
    # 返却は台本の最後の手順。YES と NO で手順の数が違うので、末尾から数える
    "q2": {"kind": "field", "step": -1, "field": "fee_yen"},
    "q3": {"condition_id": "COND-C7-A3-01", "yes": ["O10"], "no": ["O10"]},
    "slot_order": ["YES", "NO"],
    "q4": {"yes": {"mechanism": "初期化で受け取った貸出を延滞料の対象にする値へ変わった。",
                   "effect": "変更前に借りた本を12/20に返すと0円のはずが200円になる。"},
           "no": {"invariance": "変更後の貸出は borrow が対象かどうかを決めるので、初期化の値を使わない。",
                  "contrast": "変更前からの貸出を12/20に返すと、元は0円、変異は200円で差が出る。"}},
}

Q3_NEW_OPTION = {"id": "O10", "op": "return_book", "text": "返却：貸出が延滞料の対象かどうか"}
