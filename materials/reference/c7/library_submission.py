"""C7 改訂版参照実装（P1 に延滞料を足したもの：猶予3日、1日100円、上限1,000円。初期化で受け取った貸出は対象外）。

注意: このファイルはホストで import / exec しない（テストもしない）。
正しさは materials/expected/ の期待値と materials/cases/ の台本で表し、
Day 2 以降に隔離 worker で検証する。

7責務: BookCopy, Borrower, Loan, LoanPolicy, FeePolicy, LoanRegister, LibraryService。
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, replace
from datetime import date, timedelta

from library_contract import (
    AlreadyLoaned,
    AlreadyReturned,
    CopySpec,
    InvalidDate,
    InvalidInput,
    InvalidPeriod,
    LibraryState,
    LoanRecord,
    ReturnReceipt,
    UnknownBorrower,
    UnknownCopy,
    UnknownLoan,
    ZeroPeriod,
)


@dataclass(frozen=True)
class BookCopy:
    copy_id: str
    period_days: int | None


@dataclass(frozen=True)
class Borrower:
    borrower_id: str


@dataclass(frozen=True)
class Loan:
    loan_id: str
    copy_id: str
    borrower_id: str
    borrowed_on: date
    due_on: date
    returned_on: date | None = None
    late_fee_applies: bool = True

    def as_record(self) -> LoanRecord:
        return LoanRecord(self.loan_id, self.copy_id, self.borrower_id, self.borrowed_on, self.due_on)


class LoanPolicy:
    STANDARD_DAYS = 14

    def period_for(self, copy: BookCopy) -> int:
        if copy.period_days is None:
            return self.STANDARD_DAYS
        return copy.period_days

    def check_period(self, days: int) -> None:
        return None

    def due_on(self, borrowed_on: date, days: int) -> date:
        try:
            return borrowed_on + timedelta(days=days)
        except OverflowError:
            raise InvalidDate("due date is out of range")


class FeePolicy:
    DAILY_YEN = 100
    GRACE_DAYS = 3
    MAX_YEN = 1000

    def fee_yen(self, loan: Loan, returned_on: date) -> int:
        if not loan.late_fee_applies:
            return 0
        charged = (returned_on - loan.due_on).days - self.GRACE_DAYS
        if charged > 0:
            return min(self.DAILY_YEN * charged, self.MAX_YEN)
        return 0


class LoanRegister:
    def __init__(self) -> None:
        self._loans: dict[str, Loan] = {}
        self._counter = itertools.count(1)

    def new_id(self) -> str:
        while True:
            candidate = "LN" + str(next(self._counter))
            if candidate not in self._loans:
                return candidate

    def add(self, loan: Loan) -> None:
        self._loans[loan.loan_id] = loan

    def get(self, loan_id: str) -> Loan | None:
        return self._loans.get(loan_id)

    def is_open(self, copy_id: str) -> bool:
        return any(l.copy_id == copy_id and l.returned_on is None for l in self._loans.values())

    def close(self, loan_id: str, returned_on: date) -> None:
        self._loans[loan_id] = replace(self._loans[loan_id], returned_on=returned_on)

    def active(self, borrower_id: str | None = None) -> tuple[LoanRecord, ...]:
        rows = [
            l for l in self._loans.values()
            if l.returned_on is None and (borrower_id is None or l.borrower_id == borrower_id)
        ]
        return tuple(l.as_record() for l in sorted(rows, key=lambda l: (l.copy_id, l.loan_id)))


class LibraryService(LibraryState):
    def __init__(self) -> None:
        self.copies: dict[str, BookCopy] = {}
        self.borrowers: dict[str, Borrower] = {}
        self.register = LoanRegister()
        self.loan_policy = LoanPolicy()
        self.fee_policy = FeePolicy()


def _check_state(state: object) -> None:
    if not isinstance(state, LibraryService):
        raise InvalidInput("state")


def _check_id(value: object) -> None:
    if not isinstance(value, str) or value == "":
        raise InvalidInput("id")


def _check_date(value: object) -> None:
    if type(value) is not date:
        raise InvalidDate("date")


def _check_period(value: object) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InvalidPeriod("period_days")


def init_library(copies, borrowers, *, initial_loans=()):
    if not isinstance(copies, tuple) or not isinstance(borrowers, tuple) or not isinstance(initial_loans, tuple):
        raise InvalidInput("tuple expected")
    for spec in copies:
        if not isinstance(spec, CopySpec):
            raise InvalidInput("CopySpec expected")
        _check_id(spec.copy_id)
    for spec in copies:
        _check_period(spec.period_days)
    for borrower_id in borrowers:
        _check_id(borrower_id)
    for rec in initial_loans:
        if not isinstance(rec, LoanRecord):
            raise InvalidInput("LoanRecord expected")
        _check_id(rec.loan_id)
        _check_id(rec.copy_id)
        _check_id(rec.borrower_id)
        _check_date(rec.borrowed_on)
        _check_date(rec.due_on)
    copy_ids = [s.copy_id for s in copies]
    if len(set(copy_ids)) != len(copy_ids) or len(set(borrowers)) != len(borrowers):
        raise InvalidInput("duplicate id")
    loan_ids = [r.loan_id for r in initial_loans]
    loaned_copies = [r.copy_id for r in initial_loans]
    if len(set(loan_ids)) != len(loan_ids) or len(set(loaned_copies)) != len(loaned_copies):
        raise InvalidInput("duplicate loan")
    for rec in initial_loans:
        if rec.copy_id not in copy_ids or rec.borrower_id not in borrowers:
            raise InvalidInput("unknown reference in initial loan")
    for rec in initial_loans:
        if rec.due_on < rec.borrowed_on:
            raise InvalidDate("due before borrowed")
    state = LibraryService()
    for spec in copies:
        state.copies[spec.copy_id] = BookCopy(spec.copy_id, spec.period_days)
    for borrower_id in borrowers:
        state.borrowers[borrower_id] = Borrower(borrower_id)
    # 初期化で受け取る貸出は変更前からの貸出なので、延滞料をかけない
    late_fee_applies = False
    for rec in initial_loans:
        state.register.add(Loan(rec.loan_id, rec.copy_id, rec.borrower_id, rec.borrowed_on, rec.due_on,
                                late_fee_applies=late_fee_applies))
    return state


def borrow(state, copy_id, borrower_id, *, on):
    _check_state(state)
    _check_id(copy_id)
    _check_id(borrower_id)
    _check_date(on)
    copy = state.copies.get(copy_id)
    if copy is None:
        raise UnknownCopy(copy_id)
    if borrower_id not in state.borrowers:
        raise UnknownBorrower(borrower_id)
    if state.register.is_open(copy_id):
        raise AlreadyLoaned(copy_id)
    days = state.loan_policy.period_for(copy)
    state.loan_policy.check_period(days)
    due_on = state.loan_policy.due_on(on, days)
    loan = Loan(state.register.new_id(), copy_id, borrower_id, on, due_on, late_fee_applies=True)
    state.register.add(loan)
    return loan.as_record()


def return_book(state, loan_id, *, on):
    _check_state(state)
    _check_id(loan_id)
    _check_date(on)
    loan = state.register.get(loan_id)
    if loan is None:
        raise UnknownLoan(loan_id)
    if loan.returned_on is not None:
        raise AlreadyReturned(loan_id)
    if on < loan.borrowed_on:
        raise InvalidDate("returned before borrowed")
    fee = state.fee_policy.fee_yen(loan, on)
    state.register.close(loan_id, on)
    return ReturnReceipt(loan_id, on, fee)


def due_date(state, loan_id):
    _check_state(state)
    _check_id(loan_id)
    loan = state.register.get(loan_id)
    if loan is None:
        raise UnknownLoan(loan_id)
    return loan.due_on


def active_loans(state, *, borrower_id=None):
    _check_state(state)
    if borrower_id is not None:
        _check_id(borrower_id)
        if borrower_id not in state.borrowers:
            raise UnknownBorrower(borrower_id)
    return state.register.active(borrower_id)
