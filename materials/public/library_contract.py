"""固定教材 API の契約モジュール（設計 v1.2.1 §2.1）。

採点側が読取り専用で提供する公開資産。学生モジュールはルートの
``library_submission.py`` で、ここから同じ型・例外を import する。

提供するもの:
  * 型: CopySpec / LoanRecord / ReturnReceipt（frozen dataclass）、LibraryState（不透明な基底）
  * 例外階層: LibraryError を基底とする
  * 契約 ID: 操作 ID・例外名・P1 契約テスト ID・初期化の前提検証 ID

固定シグネチャ（設計 §2.1。実装は学生モジュール側）:
  init_library(copies: tuple[CopySpec, ...], borrowers: tuple[str, ...], *,
               initial_loans: tuple[LoanRecord, ...] = ()) -> LibraryState
  borrow(state, copy_id: str, borrower_id: str, *, on: date) -> LoanRecord
  return_book(state, loan_id: str, *, on: date) -> ReturnReceipt
  due_date(state, loan_id: str) -> date
  active_loans(state, *, borrower_id: str | None = None) -> tuple[LoanRecord, ...]

検査の順序（設計 §2.1）: 入力型（日付・期間の型を含む）
  -> 参照 ID（貸出は copy -> borrower）-> 重複・再返却 -> 状態と日付の条件。
どの失敗も状態を変えない。採点は例外の型だけを比較し、メッセージは比較しない。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

CONTRACT_VERSION = "library-contract/2"


# ---------------------------------------------------------------- 型

@dataclass(frozen=True)
class CopySpec:
    """蔵書1冊の設定。period_days が None なら教材標準の期間。明示値は非負整数（bool 不可）。"""

    copy_id: str
    period_days: int | None


@dataclass(frozen=True)
class LoanRecord:
    """貸出 1 件。due_on は貸出時に確定した期限（貸出日 + 期間の暦日）。"""

    loan_id: str
    copy_id: str
    borrower_id: str
    borrowed_on: date
    due_on: date


@dataclass(frozen=True)
class ReturnReceipt:
    """返却の結果。fee_yen は延滞料の整数円。"""

    loan_id: str
    returned_on: date
    fee_yen: int


class LibraryState:
    """学生モジュールの不透明な状態型の基底（フィールドを持たない）。

    fixture と採点側は状態の内部を読まず、公開 API だけを使う。
    学生モジュールはこれを継承してもしなくてもよい（採点は isinstance を要求しない）。
    """

    __slots__ = ()


# ---------------------------------------------------------------- 例外階層

class LibraryError(Exception):
    """契約の例外の基底。"""


class InvalidInput(LibraryError):
    """型・不正 ID・初期化の不整合。"""


class InvalidDate(InvalidInput):
    """日付の型・範囲・前後関係の誤り（貸出日より前の返却、期限が貸出日より前、
    日付加算が date の範囲を外れる場合を含む）。"""


class InvalidPeriod(InvalidInput):
    """期間の誤り（負数・非整数・bool）。"""


class UnknownCopy(LibraryError):
    pass


class UnknownBorrower(LibraryError):
    pass


class UnknownLoan(LibraryError):
    pass


class AlreadyLoaned(LibraryError):
    pass


class AlreadyReturned(LibraryError):
    pass


class ZeroPeriod(LibraryError):
    pass


EXCEPTION_NAMES = (
    "LibraryError",
    "InvalidInput",
    "InvalidDate",
    "InvalidPeriod",
    "UnknownCopy",
    "UnknownBorrower",
    "UnknownLoan",
    "AlreadyLoaned",
    "AlreadyReturned",
    "ZeroPeriod",
)

# ---------------------------------------------------------------- 契約 ID

OPERATIONS = ("init_library", "borrow", "return_book", "due_date", "active_loans")

OPERATION_IDS = {
    "init_library": "OP-init",
    "borrow": "OP-borrow",
    "return_book": "OP-return",
    "due_date": "OP-due",
    "active_loans": "OP-active",
}

# P1 契約テスト ID（公開4操作。materials/cases/p1_contract/<ID>.case.json と 1 対 1）。
# 「P1 契約 10」の分母は、この 22 件の合格割合（学生テストで分母を変えない。設計 §6）。
CONTRACT_TEST_IDS = {
    "borrow": (
        "P1-BRW-01", "P1-BRW-02", "P1-BRW-03", "P1-BRW-04",
        "P1-BRW-05", "P1-BRW-06", "P1-BRW-07", "P1-BRW-08",
    ),
    "return_book": (
        "P1-RET-01", "P1-RET-02", "P1-RET-03", "P1-RET-04",
        "P1-RET-05", "P1-RET-06", "P1-RET-07",
    ),
    "due_date": ("P1-DUE-01", "P1-DUE-02", "P1-DUE-03"),
    "active_loans": ("P1-ACT-01", "P1-ACT-02", "P1-ACT-03", "P1-ACT-04"),
}

# 初期化の前提検証 ID（設計 §2.1 の表で init_library は「採点用、4操作に含めない」）。
# 結果は診断として表示するが、「P1 契約 10」の分子にも分母にも入れない。
PRECONDITION_TEST_IDS = {
    "init_library": (
        "P1-INIT-01", "P1-INIT-02", "P1-INIT-03", "P1-INIT-04",
        "P1-INIT-05", "P1-INIT-06", "P1-INIT-07", "P1-INIT-08",
    ),
}

__all__ = [
    "CONTRACT_VERSION", "CopySpec", "LoanRecord", "ReturnReceipt", "LibraryState",
    "LibraryError", "InvalidInput", "InvalidDate", "InvalidPeriod", "UnknownCopy",
    "UnknownBorrower", "UnknownLoan", "AlreadyLoaned", "AlreadyReturned", "ZeroPeriod",
    "EXCEPTION_NAMES", "OPERATIONS", "OPERATION_IDS", "CONTRACT_TEST_IDS", "PRECONDITION_TEST_IDS",
]
