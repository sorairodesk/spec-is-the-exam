"""採点対象外のダミー契約（隔離試験用）。本物は L0 の materials/library_contract.py。"""
import datetime
from dataclasses import dataclass


@dataclass(frozen=True)
class CopySpec:
    copy_id: str
    period_days: int | None


@dataclass(frozen=True)
class LoanRecord:
    loan_id: str
    copy_id: str
    borrower_id: str
    borrowed_on: datetime.date
    due_on: datetime.date


class LibraryState:
    __slots__ = ()


class LibraryError(Exception):
    pass


class ZeroPeriod(LibraryError):
    pass
