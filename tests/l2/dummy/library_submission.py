"""採点対象外のダミー（隔離 PoC 用の最小実装）。本物の教材ではない。"""
import datetime
import itertools
from dataclasses import dataclass

_ids = itertools.count(1)


class ZeroPeriod(Exception):
    pass


@dataclass(frozen=True)
class CopySpec:
    copy_id: str
    period_days: int | None = None


@dataclass(frozen=True)
class LoanRecord:
    loan_id: str
    copy_id: str
    borrower_id: str
    borrowed_on: datetime.date
    due_on: datetime.date


class LibraryState:
    def __init__(self, copies, borrowers, loans):
        self.copies = {c.copy_id: c for c in copies}
        self.borrowers = set(borrowers)
        self.loans = {l.loan_id: l for l in loans}


def init_library(copies, borrowers, initial_loans):
    for c in copies:
        if c.period_days == 0:
            raise ZeroPeriod(c.copy_id)
    return LibraryState(copies, borrowers, initial_loans)


def borrow(state, copy_id, borrower_id, on):
    period = state.copies[copy_id].period_days or 21
    loan = LoanRecord("LN%d" % next(_ids), copy_id, borrower_id, on, on + datetime.timedelta(days=period))
    state.loans[loan.loan_id] = loan
    return loan


def due_date(state, loan_id):
    return state.loans[loan_id].due_on
