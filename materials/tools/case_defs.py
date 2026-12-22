"""台本の定義（P1 契約30件、カード別 F2P/P2P、変異テンプレート6本の YES/NO/witness）。

台本は steps だけを持ち、期待値は teacher_model.simulate が作る。日付はすべて 2026 年。
"""

from __future__ import annotations

from teacher_model import C1, C2, C6, P1, Model


def init(copies, borrowers, loans=None, bind="S"):
    args = {"copies": [{"copy_id": c, "period_days": p} for c, p in copies], "borrowers": list(borrowers),
            "initial_loans": loans or []}
    return {"call": "init_library", "args": args, "bind": bind}


def loan(loan_id, copy_id, borrower_id, borrowed_on, due_on):
    return {"loan_id": loan_id, "copy_id": copy_id, "borrower_id": borrower_id, "borrowed_on": borrowed_on, "due_on": due_on}


def B(copy, user, on, bind=None, state="$S"):
    s = {"call": "borrow", "args": {"state": state, "copy_id": copy, "borrower_id": user, "on": on}}
    if bind:
        s["bind"] = bind
    return s


def R(loan_ref, on, state="$S", bind=None):
    s = {"call": "return_book", "args": {"state": state, "loan_id": loan_ref, "on": on}}
    if bind:
        s["bind"] = bind
    return s


def D(loan_ref, state="$S"):
    return {"call": "due_date", "args": {"state": state, "loan_id": loan_ref}}


def A(user=None, state="$S"):
    args = {"state": state}
    if user is not None:
        args["borrower_id"] = user
    return {"call": "active_loans", "args": args}


def L(bind):
    return "$%s.loan_id" % bind


X1 = loan("X1", "B01", "U1", "2026-12-01", "2026-12-15")

# ------------------------------------------------------------------ P1 契約（30件）。
# 標準日数・延滞単価・0日に依存しない（P1・C2・C1・C6 の参照すべてで同じ期待値になる）。
P1_CONTRACT = [
    ("P1-INIT-01", ["R2"], ["A9"], [init([], []), A()]),
    ("P1-INIT-02", ["R2"], ["A9"], [init([("B01", 7), ("B02", None)], ["U1", "U2"]), A()]),
    ("P1-INIT-03", ["R2"], ["A9"], [init([("B01", 7)], ["U1"], [X1]), A(), D("X1")]),
    ("P1-INIT-04", ["R2"], ["A9"], [init([("B01", 7)], ["U1"], bind="S1"), init([("B01", 7)], ["U1"], bind="S2"),
                                    B("B01", "U1", "2026-12-01", "L1", "$S1"), A(state="$S2"), A(state="$S1")]),
    ("P1-INIT-05", ["R2"], ["A9"], [init([("B01", 7), ("B01", 7)], ["U1"])]),
    ("P1-INIT-06", ["R2"], ["A9"], [init([("B01", 7)], ["U1"], [loan("X1", "B01", "U9", "2026-12-01", "2026-12-15")])]),
    ("P1-INIT-07", ["R2"], ["A9"], [init([("B01", 7)], ["U1"], [loan("X1", "B01", "U1", "2026-12-15", "2026-12-01")])]),
    ("P1-INIT-08", ["R3"], ["A4"], [init([("B01", -1)], ["U1"])]),

    ("P1-BRW-01", ["R1", "R3"], ["A2"], [init([("B01", 7)], ["U1"]), B("B01", "U1", "2026-12-01", "L1")]),
    ("P1-BRW-02", ["R1"], ["A1"], [init([("B01", 7), ("B02", 7)], ["U1", "U2"]), B("B01", "U1", "2026-12-01", "L1"),
                                   B("B02", "U2", "2026-12-01", "L2"), A()]),
    ("P1-BRW-03", ["R1"], ["A1"], [init([("B01", 7)], ["U1", "U2"]), B("B01", "U1", "2026-12-01", "L1"),
                                   B("B01", "U2", "2026-12-02", "L2"), A()]),
    ("P1-BRW-04", ["R1"], ["A6"], [init([("B01", 7)], ["U1"]), B("B99", "U1", "2026-12-01", "L1")]),
    ("P1-BRW-05", ["R1"], ["A6"], [init([("B01", 7)], ["U1"]), B("B01", "U9", "2026-12-01", "L1")]),
    ("P1-BRW-06", ["R1"], ["A6"], [init([("B01", 7)], ["U1"]), B("B99", "U9", "2026-12-01", "L1")]),
    ("P1-BRW-07", ["R1"], ["A6"], [init([("B01", 7)], ["U1"]),
                                   {"call": "borrow", "args": {"state": "$S", "copy_id": "B01", "borrower_id": "U1", "on": {"$raw": "2026-12-01"}}, "bind": "L1"},
                                   A()]),
    ("P1-BRW-08", ["R1", "R3"], ["A2"], [init([("B01", 7)], ["U1"]), B("B01", "U1", "9999-12-31", "L1"), A()]),

    ("P1-RET-01", ["R4"], ["A3"], [init([("B01", 7)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"), R(L("L1"), "2026-12-08")]),
    ("P1-RET-02", ["R4"], ["A3"], [init([("B01", 7)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"), R(L("L1"), "2026-12-05")]),
    ("P1-RET-03", ["R4", "R1"], ["A3", "A1"], [init([("B01", 7)], ["U1", "U2"]), B("B01", "U1", "2026-12-01", "L1"),
                                              R(L("L1"), "2026-12-03"), A(), B("B01", "U2", "2026-12-04", "L2"), A()]),
    ("P1-RET-04", ["R4"], ["A7"], [init([("B01", 7)], ["U1"]), R("NOPE", "2026-12-01")]),
    ("P1-RET-05", ["R4"], ["A7"], [init([("B01", 7)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"),
                                   R(L("L1"), "2026-12-02"), R(L("L1"), "2026-12-03")]),
    ("P1-RET-06", ["R4"], ["A7"], [init([("B01", 7)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"),
                                   R(L("L1"), "2026-11-30"), A()]),
    ("P1-RET-07", ["R4"], ["A7"], [init([("B01", 7)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"), R(L("L1"), "2026-12-01")]),

    ("P1-DUE-01", ["R5"], ["A8"], [init([("B01", 7)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"), D(L("L1"))]),
    ("P1-DUE-02", ["R5"], ["A8"], [init([("B01", 7)], ["U1"]), D("NOPE")]),
    ("P1-DUE-03", ["R5"], ["A8"], [init([("B01", 7)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"),
                                   R(L("L1"), "2026-12-03"), D(L("L1"))]),

    ("P1-ACT-01", ["R5"], ["A5"], [init([("B01", 7), ("B02", 7)], ["U1"]), B("B02", "U1", "2026-12-01", "L1"),
                                   B("B01", "U1", "2026-12-02", "L2"), A()]),
    ("P1-ACT-02", ["R5"], ["A5"], [init([("B01", 7), ("B02", 7)], ["U1", "U2"]), B("B01", "U1", "2026-12-01", "L1"),
                                   B("B02", "U2", "2026-12-01", "L2"), A("U2")]),
    ("P1-ACT-03", ["R5"], ["A5"], [init([("B01", 7)], ["U1"]), A("U9")]),
    ("P1-ACT-04", ["R5"], ["A5"], [init([("B01", 7)], ["U1", "U2"]), B("B01", "U1", "2026-12-01", "L1"),
                                   R(L("L1"), "2026-12-02"), A("U1"), A("U2")]),
]

# ------------------------------------------------------------------ カード別（purpose, ac, steps）
SUITES = {
    "c2": ("C2", C2, [
        ("C2-F2P-01", "F2P", ["A2"], [init([("B01", None)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"), D(L("L1"))]),
        ("C2-F2P-02", "F2P", ["A2"], [init([("B01", None)], ["U1"]), B("B01", "U1", "2026-12-10", "L1"), D(L("L1"))]),
        ("C2-F2P-03", "F2P", ["A2"], [init([("B01", None)], ["U1"]), B("B01", "U1", "2026-12-10", "L1"),
                                      R(L("L1"), "2026-12-10"), D(L("L1"))]),
        ("C2-P2P-01", "P2P", ["A8", "A9"], [init([("B01", None)], ["U1"], [X1]), D("X1"), A()]),
        ("C2-P2P-02", "P2P", ["A2"], [init([("B01", 7)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"), D(L("L1"))]),
        ("C2-P2P-03", "P2P", ["A1"], [init([("B01", 7)], ["U1", "U2"]), B("B01", "U1", "2026-12-01", "L1"),
                                      B("B01", "U2", "2026-12-02", "L2")]),
        ("C2-P2P-04", "P2P", ["A2"], [init([("B01", 14)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"), D(L("L1"))]),
        ("C2-P2P-05", "P2P", ["A3"], [init([("B01", None)], ["U1"], [X1]), R("X1", "2026-12-25")]),
    ]),
    "c1": ("C1", C1, [
        ("C1-F2P-01", "F2P", ["A3"], [init([("B01", 7)], ["U1"], [X1]), R("X1", "2026-12-17")]),
        ("C1-F2P-02", "F2P", ["A3"], [init([("B01", 7)], ["U1"], [X1]), R("X1", "2026-12-16")]),
        ("C1-F2P-03", "F2P", ["A3"], [init([("B01", 7)], ["U1"], [X1]), R("X1", "2026-12-25")]),
        ("C1-P2P-01", "P2P", ["A3"], [init([("B01", 7)], ["U1"], [X1]), R("X1", "2026-12-15")]),
        ("C1-P2P-02", "P2P", ["A3"], [init([("B01", 7)], ["U1"], [X1]), R("X1", "2026-12-10")]),
        ("C1-P2P-03", "P2P", ["A7"], [init([("B01", 7)], ["U1"], [X1]), R("X1", "2026-12-10"), R("X1", "2026-12-11")]),
        ("C1-P2P-04", "P2P", ["A2", "A8"], [init([("B01", 7)], ["U1"], [X1]), R("X1", "2026-12-14"), D("X1")]),
        ("C1-P2P-05", "P2P", ["A7"], [init([("B01", 7)], ["U1"], [X1]), R("X1", "2026-11-30"), A()]),
    ]),
    "c6": ("C6", C6, [
        ("C6-F2P-01", "F2P", ["A4"], [init([("B01", 0)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"), A()]),
        ("C6-F2P-02", "F2P", ["A4"], [init([("B01", 0), ("B02", 7)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"),
                                      B("B02", "U1", "2026-12-01", "L2"), A()]),
        ("C6-P2P-01", "P2P", ["A4"], [init([("B01", 1)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"), D(L("L1"))]),
        ("C6-P2P-02", "P2P", ["A4"], [init([("B01", -1)], ["U1"])]),
        ("C6-P2P-03", "P2P", ["A2"], [init([("B01", None)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"), D(L("L1"))]),
        ("C6-P2P-04", "P2P", ["A1"], [init([("B01", 0)], ["U1", "U2"], [X1]), B("B01", "U2", "2026-12-02", "L2")]),
        ("C6-P2P-05", "P2P", ["A2"], [init([("B01", 7)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"), D(L("L1"))]),
    ]),
}

# ------------------------------------------------------------------ 変異テンプレート
# mutator: ベースのモデル -> 変異後のモデル。bases: 原版として検証するモデル名（共通テンプレートは全部）。
TEMPLATES = [
    {
        "id": "MUT-C2-A2-01", "ac": "A2", "card": "C2", "op": "borrow", "kind": "initial_value",
        "from": "STANDARD_DAYS = 21", "to": "STANDARD_DAYS = 14",
        "mutator": lambda m: Model(14, m.daily, m.zero, m.mut), "bases": ["C2"], "ref_base": "C2", "priority": 1,
        "yes": [init([("B01", None)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"), D(L("L1"))],
        "no": [init([("B01", 7)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"), D(L("L1"))],
        "witness": [init([("B01", None)], ["U1"]), B("B01", "U1", "2026-12-10", "L1"), D(L("L1"))],
        "q2": {"kind": "value", "step": 2},
        "q3": {"condition_id": "COND-C2-A2-01", "yes": ["O1"], "no": ["O2"]},
        "q4": {"yes": {"mechanism": "標準日数の定数が21から14に変わった。", "effect": "標準期間の本の期限が貸出日+14日になり、12/01の貸出は12/15になる。"},
               "no": {"invariance": "この本は期間を7日と明示しており、標準日数の定数を使わない。", "contrast": "期間を明示しない本を12/01に貸すと、元は12/22、変異は12/15で差が出る。"}},
    },
    {
        "id": "MUT-C1-A3-01", "ac": "A3", "card": "C1", "op": "return_book", "kind": "boundary",
        "from": "if overdue > 0:", "to": "if overdue > 1:",
        "mutator": lambda m: m.with_mut("fee_gt1"), "bases": ["C1"], "ref_base": "C1", "priority": 1,
        "yes": [init([("B01", 14)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"), R(L("L1"), "2026-12-16")],
        "no": [init([("B01", 14)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"), R(L("L1"), "2026-12-15")],
        "witness": [init([("B01", 14)], ["U1"]), B("B01", "U1", "2026-12-03", "L1"), R(L("L1"), "2026-12-18")],
        "q2": {"kind": "field", "step": 2, "field": "fee_yen"},
        "q3": {"condition_id": "COND-C1-A3-01", "yes": ["O5"], "no": ["O5"]},
        "q4": {"yes": {"mechanism": "有料になる条件が超過日数>0から>1に変わった。", "effect": "1日だけ遅れた返却（12/15期限、12/16返却）が無料になり、元の100円が0円になる。"},
               "no": {"invariance": "期限当日の返却は超過日数が0で、>0 でも >1 でも有料の分岐に入らない。", "contrast": "12/16に返却すると元は100円、変異は0円で差が出る。"}},
    },
    {
        "id": "MUT-C6-A4-01", "ac": "A4", "card": "C6", "op": "borrow", "kind": "exception",
        "from": "raise ZeroPeriod(\"period must not be zero\")", "to": "pass",
        "mutator": lambda m: m.with_mut("no_zero"), "bases": ["C6"], "ref_base": "C6", "priority": 1,
        "yes": [init([("B01", 0)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"), A()],
        "no": [init([("B01", 1)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"), A()],
        "witness": [init([("B01", 7), ("B02", 0)], ["U1"]), B("B02", "U1", "2026-12-01", "L1"), A()],
        "q2": {"kind": "outcome_count", "outcome_step": 1, "count_step": 2},
        "q3": {"condition_id": "COND-C6-A4-01", "yes": ["O4"], "no": ["O4"]},
        "q4": {"yes": {"mechanism": "0日の検査で ZeroPeriod を送出する処理が何もしない処理に変わった。", "effect": "期間0日の本の貸出が拒否されず、成功して登録が1件になる。"},
               "no": {"invariance": "期間が1日なので0日の検査に当たらず、送出の有無に関わらず貸出は成功する。", "contrast": "期間0日の本を貸すと、元は ZeroPeriod・登録0件、変異は成功・登録1件で差が出る。"}},
    },
    {
        "id": "MUT-SH-A5-01", "ac": "A5", "card": None, "op": "active_loans", "kind": "order",
        "from": "key=lambda l: (l.copy_id, l.loan_id))", "to": "key=lambda l: (l.copy_id, l.loan_id), reverse=True)",
        "mutator": lambda m: m.with_mut("desc"), "bases": ["P1", "C2", "C1", "C6"], "ref_base": "C2", "priority": 2,
        "yes": [init([("B01", 7), ("B02", 7)], ["U1"]), B("B02", "U1", "2026-12-01", "L1"), B("B01", "U1", "2026-12-02", "L2"), A()],
        "no": [init([("B01", 7)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"), A()],
        "witness": [init([("B01", 7), ("B02", 7), ("B03", 7)], ["U1"]), B("B03", "U1", "2026-12-01", "L1"),
                    B("B01", "U1", "2026-12-02", "L2"), B("B02", "U1", "2026-12-03", "L3"), A()],
        "q2": {"kind": "copy_ids", "step": -1},
        "q3": {"condition_id": "COND-SH-A5-01", "yes": ["O7"], "no": ["O7", "O8"]},
        "q4": {"yes": {"mechanism": "並べ替えの向きが昇順から降順に変わった。", "effect": "B02、B01の順に登録しても、一覧は B02、B01 になり、元の B01、B02 と逆になる。"},
               "no": {"invariance": "貸出中が1件だけなので、昇順でも降順でも並びが同じになる。", "contrast": "2件以上を貸し出すと、元は copy_id の昇順、変異は降順で差が出る。"}},
    },
    {
        "id": "MUT-SH-A1-01", "ac": "A1", "card": None, "op": "borrow", "kind": "exception",
        "from": "    if state.register.is_open(copy_id):\n        raise AlreadyLoaned(copy_id)\n",
        "to": "    if state.register.is_open(copy_id):\n        pass\n",
        "mutator": lambda m: m.with_mut("skip_dup"), "bases": ["P1", "C2", "C1", "C6"], "ref_base": "C2", "priority": 2,
        "yes": [init([("B01", 7)], ["U1", "U2"]), B("B01", "U1", "2026-12-01", "L1"), B("B01", "U2", "2026-12-02", "L2"), A()],
        "no": [init([("B01", 7), ("B02", 7)], ["U1", "U2"]), B("B01", "U1", "2026-12-01", "L1"), B("B02", "U2", "2026-12-02", "L2")],
        "witness": [init([("B03", 7)], ["U1", "U2"]), B("B03", "U1", "2026-12-01", "L1"), B("B03", "U2", "2026-12-02", "L2")],
        "q2": {"kind": "outcome", "step": 2},
        "q3": {"condition_id": "COND-SH-A1-01", "yes": ["O3"], "no": ["O3"]},
        "q4": {"yes": {"mechanism": "貸出中かどうかの検査で AlreadyLoaned を送出する処理が何もしない処理に変わった。", "effect": "貸出中の本を別の利用者が借りられてしまい、2件目の貸出が成功する。"},
               "no": {"invariance": "2件目の貸出は別の本なので、重複の検査に当たらない。", "contrast": "同じ本をもう一度貸すと、元は AlreadyLoaned、変異は成功で差が出る。"}},
    },
    {
        "id": "MUT-SH-A7-01", "ac": "A7", "card": None, "op": "return_book", "kind": "boundary",
        "from": "if on < loan.borrowed_on:", "to": "if on <= loan.borrowed_on:",
        "mutator": lambda m: m.with_mut("ret_le"), "bases": ["P1", "C2", "C1", "C6"], "ref_base": "C2", "priority": 3,
        "yes": [init([("B01", 7)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"), R(L("L1"), "2026-12-01"), A()],
        "no": [init([("B01", 7)], ["U1"]), B("B01", "U1", "2026-12-01", "L1"), R(L("L1"), "2026-12-02"), A()],
        "witness": [init([("B05", 7)], ["U1"]), B("B05", "U1", "2026-12-05", "L1"), R(L("L1"), "2026-12-05"), A()],
        "q2": {"kind": "outcome", "step": 2},
        "q3": {"condition_id": "COND-SH-A7-01", "yes": ["O6"], "no": ["O6"]},
        "q4": {"yes": {"mechanism": "貸出日より前かの比較が < から <= に変わった。", "effect": "貸出日当日の返却が InvalidDate で拒否され、貸出は返却されないまま残る。"},
               "no": {"invariance": "返却日が貸出日の翌日で、< でも <= でも貸出日より前と判定されない。", "contrast": "貸出日と同じ日に返却すると、元は成功、変異は InvalidDate で差が出る。"}},
    },
]

Q3_POOL = [
    {"id": "O1", "op": "borrow", "text": "貸出：期間を明示しないときの標準日数"},
    {"id": "O2", "op": "borrow", "text": "貸出：蔵書に明示した期間の使用"},
    {"id": "O3", "op": "borrow", "text": "貸出：貸出中の本の重複の検査"},
    {"id": "O4", "op": "borrow", "text": "貸出：期間0日の検査"},
    {"id": "O5", "op": "return_book", "text": "返却：延滞料が発生する条件"},
    {"id": "O6", "op": "return_book", "text": "返却：貸出日より前の返却の検査"},
    {"id": "O7", "op": "active_loans", "text": "現用一覧：copy_id による並べ替え"},
    {"id": "O8", "op": "active_loans", "text": "現用一覧：利用者による絞り込み"},
]

MODELS = {"P1": P1, "C2": C2, "C1": C1, "C6": C6}
