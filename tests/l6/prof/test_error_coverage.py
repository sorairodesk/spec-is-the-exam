"""ほかの層が利用者に出しうる例外の文を、ソースから集めて、英語の画面に日本語が残らないことを確かめる。"""

from __future__ import annotations

import ast
import importlib
import pathlib
import re
import unittest

import n1
from n1.contracts import N1Error
from n1.web.ja_en import error_text, m9_reason_text

JAPANESE = re.compile("[　-ヿ㐀-鿿＀-￯]")
PACKAGES = ("grading", "change", "specgate", "booking")
ROOT = pathlib.Path(n1.__file__).parent


def _render(node):
    """文字列の式を、差し込み値を 7 に置き換えた文にする。文字列でなければ None。"""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "7" for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _render(node.left), _render(node.right)
        if left is None and right is None:
            return None
        return (left or "7") + (right or "7")
    return None


def _messages():
    """(場所, 文)。N1Error の下位クラスの raise と、まとめて出す problems への追加を集める。"""
    for package in PACKAGES:
        for path in sorted((ROOT / package).glob("*.py")):
            module = importlib.import_module(f"n1.{package}.{path.stem}" if path.stem != "__init__" else f"n1.{package}")
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.Call) or not node.args:
                    continue
                func = node.func
                if isinstance(func, ast.Name):
                    cls = getattr(module, func.id, None)
                    if not (isinstance(cls, type) and issubclass(cls, N1Error)):
                        continue
                elif not (isinstance(func, ast.Attribute) and func.attr == "append"
                          and isinstance(func.value, ast.Name) and func.value.id == "problems"):
                    continue
                text = _render(node.args[0])
                if text is not None and JAPANESE.search(text):
                    yield f"{package}/{path.name}:{node.lineno}", text


class ErrorCoverageTest(unittest.TestCase):
    def test_every_raised_message_is_shown_in_english(self):
        messages = list(_messages())
        self.assertGreater(len(messages), 150, "集め方が壊れていないこと")
        left = [f"{where} {raw!r} -> {error_text(raw)!r}" for where, raw in messages
                if JAPANESE.search(error_text(raw))]
        self.assertEqual(left, [], "\n".join(left))

    def test_joined_problems_and_appended_reasons_become_english(self):
        raws = (
            "判断ログを確定できない: reason が空／reason に要件 ID（R1 など）の参照が要る／"
            "reason が仕様にない要件を参照している: R8、R9／rejected_alternative は捨てた具体案を書く（「なし」は不可）",
            "口頭の対象が決まらない: 変更カードが公開されていない",
            "配点の保存数が一致しない（現在 1）",
            "公開後（FROZEN 以降の attempt がある）は配点を変えられない",
            "GitHub からコミットを取得できない（HTTP 500）",
        )
        for raw in raws:
            with self.subTest(raw=raw):
                shown = error_text(raw)
                self.assertIsNone(JAPANESE.search(shown), shown)
                self.assertNotIn("FROZEN", shown)

    def test_part_change_reason_inside_brackets_is_english(self):
        for reason in ("P1 か P2 の配点が 0", "部別得点が未確定", "理由なし"):
            shown = m9_reason_text(f"M8 の②を算出できない（{reason}）")
            self.assertIsNone(JAPANESE.search(shown), shown)

    def test_state_names_and_abbreviations_are_not_shown(self):
        shown = [error_text(raw) for raw in (
            "ORAL_PENDING から READY へは遷移できない", "READY では教授の枠を採点しない",
            "M9 の分類（①フラグか②抽選の母集団）に入っていない",
            "READY のあとに成績が変わった。refresh_ready で M8 を取り直してから確定する",
            "P2 の凍結は REVISING でだけできる（今は FROZEN）")]
        shown += [m9_reason_text(raw) for raw in ("M8 ①・② が要確認", "採点待ち（ORAL_PENDING）")]
        for text in shown:
            self.assertNotRegex(text, r"READY|ORAL_PENDING|FROZEN|REVISING|refresh_ready|M8|M9|①|②")


if __name__ == "__main__":
    unittest.main()
