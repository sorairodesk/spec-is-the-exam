"""教授の画面に出る M9 の理由と 409 の文を、L5 の実際の文言で確かめる（日本語が残らない・内部名を出さない）。"""

from __future__ import annotations

import re
import unittest

from n1.web.ja_en import error_text, m9_reason_text

JAPANESE = re.compile("[　-ヿ㐀-鿿＀-￯]")

M9_REASONS = (
    "要確認なし",
    "M8 ① が要確認",
    "M8 ①・② が要確認",
    "採点待ち（ORAL_PENDING）",
    "M8 の記録がない",
    "M8 の②を算出できない（理由なし）",
    "締切より後に READY になった（次のバッチ）",
)
ERRORS = (
    "READY へ進む採点が足りない: 口頭 q1 が未記録、p2_revision.spec_revision が未採点",
    "READY へ進む採点が足りない: p1_judgment.stack_rationale が未判定（教授の判定がない）",
    "確定できない（未判定・欠測）: p2_revision.spec_revision が未採点、p2_turn_decision が未採点",
    "M9 の分類（①フラグか②抽選の母集団）に入っていない",
    "READY のあとに成績が変わった。refresh_ready で M8 を取り直してから確定する",
    "再計算が済んでいない改訂がある。再計算してから確定する: am_1、am_2",
    "ORAL_PENDING から READY へは遷移できない",
    "FINAL から FINAL へは遷移できない",
    "FINAL の後は採点を変えない",
    "READY では教授の枠を採点しない",
    "revision が一致しない（現在 4）",
    "確定できるのはコースの教授だけ",
)


class ErrorEnglishTest(unittest.TestCase):
    def test_m9_reasons_become_english(self):
        for raw in M9_REASONS:
            with self.subTest(raw=raw):
                self.assertIsNone(JAPANESE.search(m9_reason_text(raw)), m9_reason_text(raw))

    def test_conflict_messages_become_english(self):
        for raw in ERRORS:
            with self.subTest(raw=raw):
                shown = error_text(raw)
                self.assertIsNone(JAPANESE.search(shown), shown)
                self.assertNotIn("p2_revision.spec_revision", shown)
                self.assertNotIn("p1_judgment.", shown)

    def test_m9_panel_shows_english_reason(self):
        from n1.web.pages.prof_m9 import m9_classification

        for raw in M9_REASONS:
            with self.subTest(raw=raw):
                html = str(m9_classification({"category": "sample_pool", "reason": raw, "selected": True}))
                self.assertIsNone(JAPANESE.search(html), html)

    def test_error_note_and_error_page_show_english(self):
        from n1.api.router import Request
        from n1.api.ui import _common as common
        from n1.api.ui._detail import error_note
        from n1.contracts import StateConflict

        for raw in ERRORS:
            with self.subTest(raw=raw):
                exc = StateConflict(raw)
                self.assertIsNone(JAPANESE.search(str(error_note(exc))), str(error_note(exc)))

                def handler(req, exc=exc):
                    raise exc

                response = common.page(handler)(None)
                body = response.body.decode("utf-8") if isinstance(response.body, bytes) else str(response.body)
                self.assertEqual(response.status, 409)
                self.assertIsNone(JAPANESE.search(body), body)
                self.assertNotIn("p2_revision.spec_revision", body)

    def test_unknown_message_is_kept(self):
        self.assertEqual(error_text("未知の文"), "未知の文")
        self.assertEqual(m9_reason_text("未知の理由"), "未知の理由")

    def test_unknown_sentence_is_not_rewritten(self):
        for raw in (
            "test_日本語_p2_turn_decision.py contains a NUL character",
            "Cannot read lib/設計/p2_revision.spec_revision.py",
            "未知: p2_revision.spec_revision",
        ):
            with self.subTest(raw):
                self.assertEqual(error_text(raw), raw)


class ErrorValueTest(unittest.TestCase):
    def test_input_values_are_shown_as_they_are(self):
        for path in ("../a、点がない", "../コミット／点がない", "../ファイルが1つもない"):
            with self.subTest(path):
                self.assertEqual(error_text(f"パスに .. は使えない: {path}"), f'".." is not allowed in a path: {path}')

    def test_nested_exception_message_is_translated_but_its_path_is_not(self):
        self.assertEqual(error_text("ファイルのパスが不正: パスに .. は使えない: ../点がない"),
                         'Invalid file path: ".." is not allowed in a path: ../点がない')

    def test_deeply_nested_input_does_not_recurse_without_limit(self):
        shown = error_text("パスに .. は使えない: " + "ファイルのパスが不正: " * 5000 + "x")
        self.assertTrue(shown.startswith('".." is not allowed in a path: '))
        shown = error_text("ファイルのパスが不正: " * 5000 + "x")
        self.assertTrue(shown.startswith("Invalid file path: "))

    def test_empty_code_files_message_from_l3_is_english(self):
        from n1.contracts import InvalidRequest
        from n1.specgate.service import _text_files

        for value, allow_empty, expected in (
            ({}, False, "code_files must be a non-empty object from path to text"),
            ([], True, "code_files must be an object from path to text"),
        ):
            with self.subTest(expected):
                with self.assertRaises(InvalidRequest) as caught:
                    _text_files(value, "code_files", allow_empty=allow_empty)
                self.assertEqual(error_text(str(caught.exception)), expected)

    def test_stored_artifact_messages_from_l3_are_english(self):
        self.assertEqual(
            error_text("保存済みの生成物を使う指定と、code_files・test_files・source は同時に渡せない"),
            "code_files, test_files and source cannot be sent together with the request to use the stored artifact")
        self.assertEqual(error_text("code_files と test_files が必要（提出するファイルがない）"),
                         "code_files and test_files are required (there are no files to submit)")

    def test_paths_that_look_like_names_are_shown_as_they_are(self):
        for path in ("P1", "P2", "READY", "FINAL", "コミット", "p2_turn_decision", "a/p2_revision.spec_revision.py"):
            cases = {
                f"同じパスが2回ある: {path}": f"The same path appears twice: {path}",
                f"{path} はこの版にない": f"{path} is not in this version",
                f"{path} に NUL がある（テキストのファイルではない）": f"{path} is not a text file (it contains a NUL character)",
                f"{path} が大きすぎる（1ファイル 64 KiB まで）": f"{path} is too large (up to 64 KiB per file)",
                f"ZIP のエントリを読めない: {path}": f"A file in the ZIP cannot be read: {path}",
                f"ファイルのパスが不正: 同じパスが2回ある: {path}": f"Invalid file path: The same path appears twice: {path}",
            }
            for raw, expected in cases.items():
                with self.subTest(raw):
                    self.assertEqual(error_text(raw), expected)

    def test_english_message_keeps_the_file_name(self):
        raw = "test_p2_turn_decision.py contains a NUL character"
        self.assertEqual(error_text(raw), raw)

    def test_state_phase_and_name_slots_stay_translated(self):
        self.assertNotIn("FINAL", error_text("P2 を凍結できる状態ではない（FINAL）"))
        self.assertNotIn("READY", error_text("P1 を凍結できる状態ではない（READY）"))
        self.assertIn("Part 1", error_text("P1 の凍結した版がない"))
        self.assertNotIn("p2_turn_decision", error_text("p2_turn_decision は 0 か 1"))
        self.assertNotIn("p2_turn_decision", error_text("未判定の枠があるので確定点を書き換えない: p2_turn_decision"))

    def test_fixed_nouns_stay_translated(self):
        self.assertEqual(error_text("GitHub からコミットを取得できない（HTTP 500）"),
                         "Could not get the commit from GitHub (HTTP 500)")


if __name__ == "__main__":
    unittest.main()
