"""D3 の欄の、F2P・P2P の結果名ごとの件数（interfaces §9.17）。教授の画面の部品だけを確かめる。"""

from __future__ import annotations

import unittest

from n1.web.pages.prof_readings import compare_rows


class CompareRowsTest(unittest.TestCase):
    def test_counts_per_outcome_and_zero_rows_are_omitted(self):
        rows = dict(compare_rows({"f2p": {"achieved": 1, "already_satisfied": 2, "not_achieved": 0},
                                  "p2p": {"kept": 4, "new_regression": 1}}))
        self.assertEqual(rows, {"F2P: Achieved": "1", "F2P: Already satisfied": "2",
                                "P2P: Kept": "4", "P2P: New regression": "1"})

    def test_one_side_not_comparable_shows_na_for_that_side(self):
        rows = compare_rows({"f2p": {"achieved": 1}, "p2p": None})
        self.assertEqual(rows, [("F2P: Achieved", "1"), ("P2P", "N/A")])
        rows = compare_rows({"p2p": {"kept": 2}})
        self.assertEqual(rows, [("F2P", "N/A"), ("P2P: Kept", "2")])

    def test_not_comparable_is_na(self):
        for value in (None, {}, {"f2p": None}):
            self.assertEqual(compare_rows(value), [("P1 vs P2 results", "N/A")])


if __name__ == "__main__":
    unittest.main()
