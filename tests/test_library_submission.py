"""保存済みの生成物：P1 の学生テスト（再生データ）。

デモの合成 C2 の流れで使う。Claude API で生成したものではなく、教材担当（L0）が
仕様の trace の test_id に合わせて書いて固定した。ホストでは import / exec しない。
"""

import unittest
from datetime import date

import library_submission as lib
from library_contract import AlreadyLoaned, CopySpec, InvalidPeriod, LoanRecord


def _state(*copy_ids, borrowers=("U1",), initial_loans=()):
    copies = tuple(CopySpec(copy_id, None) for copy_id in copy_ids)
    return lib.init_library(copies, tuple(borrowers), initial_loans=tuple(initial_loans))


class LibraryP1Test(unittest.TestCase):
    def test_T_borrow_dup(self):
        """R1・A1：貸出中の本は AlreadyLoaned で拒否し、登録は1件のまま。"""
        state = _state("B01", borrowers=("U1", "U2"))
        lib.borrow(state, "B01", "U1", on=date(2026, 12, 1))
        with self.assertRaises(AlreadyLoaned):
            lib.borrow(state, "B01", "U2", on=date(2026, 12, 2))
        self.assertEqual(len(lib.active_loans(state)), 1)

    def test_T_due_new(self):
        """R3・A2：新規貸出の期限は貸出日＋14日。"""
        state = _state("B01")
        record = lib.borrow(state, "B01", "U1", on=date(2026, 12, 1))
        self.assertEqual(lib.due_date(state, record.loan_id), date(2026, 12, 15))

    def test_T_return_ontime(self):
        """R4・A3：期限当日の返却は延滞料0円。"""
        state = _state("B01")
        record = lib.borrow(state, "B01", "U1", on=date(2026, 12, 1))
        receipt = lib.return_book(state, record.loan_id, on=record.due_on)
        self.assertEqual(receipt.fee_yen, 0)

    def test_T_init_negative(self):
        """R3・A4：負の期間は InvalidPeriod。"""
        with self.assertRaises(InvalidPeriod):
            lib.init_library((CopySpec("B01", -1),), ("U1",))

    def test_T_active_order(self):
        """R5・A5：現用一覧は copy_id の昇順。"""
        state = _state("B01", "B02")
        lib.borrow(state, "B02", "U1", on=date(2026, 12, 1))
        lib.borrow(state, "B01", "U1", on=date(2026, 12, 2))
        self.assertEqual([r.copy_id for r in lib.active_loans(state)], ["B01", "B02"])

    def test_T_init_independent(self):
        """R2・A6：初期化ごとに独立した状態。"""
        first = _state("B01")
        second = _state("B01")
        lib.borrow(first, "B01", "U1", on=date(2026, 12, 1))
        self.assertEqual(len(lib.active_loans(second)), 0)


if __name__ == "__main__":
    unittest.main()
