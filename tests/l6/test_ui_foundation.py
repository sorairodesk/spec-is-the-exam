"""画面の土台（U0）のテスト：文言の鍵、CSS 変数、段階の線、画面の自動登録。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from n1.web import layout
from n1.web.strings import CATALOGS, DEFAULT_LANG, EN, t

WEB = Path(layout.__file__).resolve().parent
API_UI = WEB.parent / "api" / "ui"
STATIC = WEB / "static"

T_CALL = re.compile(r"""(?<![\w.])t\(\s*["']([a-z0-9_]+)["']""")


def source_files():
    for folder in (WEB, API_UI):
        for path in sorted(folder.rglob("*.py")):
            if path.name != "strings.py":
                yield path


class StringsTest(unittest.TestCase):
    def test_default_language_is_english(self):
        self.assertEqual(DEFAULT_LANG, "en")
        self.assertIn("en", CATALOGS)

    def test_every_key_used_in_sources_resolves(self):
        used: dict[str, str] = {}
        for path in source_files():
            for key in T_CALL.findall(path.read_text(encoding="utf-8")):
                used.setdefault(key, path.name)
        self.assertGreater(len(used), 50)
        missing = {key: name for key, name in used.items() if key not in EN}
        self.assertEqual(missing, {})

    def test_every_catalog_entry_is_a_string(self):
        for key, value in EN.items():
            self.assertIsInstance(value, str, key)

    def test_missing_key_raises(self):
        with self.assertRaises(KeyError):
            t("no_such_key_for_test")

    def test_format_arguments_are_applied_only_when_given(self):
        # 独立した期待文字列と比べる（分子と分母の入れ替えを検出する）
        self.assertEqual(t("gate_format_rate", num=3, den=4),
                         "Format completeness (input to the format check, not a score): 3 / 4")
        self.assertEqual(t("gate_format_rate", num=4, den=3),
                         "Format completeness (input to the format check, not a score): 4 / 3")


class CssTest(unittest.TestCase):
    def blocks(self):
        css = (STATIC / "tokens.css").read_text(encoding="utf-8")
        light_part, dark_part = css.split("@media (prefers-color-scheme: dark)", 1)
        return light_part, dark_part

    def names(self, text):
        return set(re.findall(r"(--[a-z0-9-]+)\s*:", text))

    def test_core_variables_exist_in_light_and_dark(self):
        light, dark = self.blocks()
        required = {"--surface-control", "--surface-hover", "--accent"}
        for label, text in (("light", light), ("dark", dark)):
            missing = required - self.names(text)
            self.assertEqual(missing, set(), label)

    def test_dark_overrides_only_defined_variables(self):
        light, dark = self.blocks()
        self.assertEqual(self.names(dark) - self.names(light), set())

    def test_components_use_variables_for_color(self):
        css = (STATIC / "app.css").read_text(encoding="utf-8")
        self.assertIn("var(--", css)
        self.assertNotIn("http://", css)
        self.assertNotIn("https://", css)


class LayoutTest(unittest.TestCase):
    def test_stage_bar_has_eight_steps(self):
        from n1.api.render import Raw

        page = layout.layout("Title", Raw("<p>x</p>"), stage=3)
        bar = re.search(r'<ol class="stage-bar".*?</ol>', page, re.S)
        self.assertIsNotNone(bar)
        self.assertEqual(len(re.findall(r"<li\b", bar.group(0))), 8)

    def test_no_stage_bar_without_stage(self):
        from n1.api.render import Raw

        page = layout.layout("Title", Raw("<p>x</p>"))
        self.assertNotIn('class="stage-bar"', page)


class RegistrationTest(unittest.TestCase):
    def test_ui_modules_are_discovered_and_helpers_are_not(self):
        from n1.api import routes_ui

        self.assertGreaterEqual(len(routes_ui.REGISTERED), 10)
        for name in routes_ui.REGISTERED:
            self.assertFalse(name.rsplit(".", 1)[-1].startswith("_"), name)
        self.assertGreaterEqual(len(routes_ui.router.routes), 26)


if __name__ == "__main__":
    unittest.main()
