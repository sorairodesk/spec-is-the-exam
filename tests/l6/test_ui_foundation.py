"""画面の土台（U0）のテスト：文言の鍵、CSS 変数、段階の線、画面の自動登録。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from n1.web import components, layout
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
        dark_part, light_part = css.split(':root[data-theme="light"]', 1)
        return light_part, dark_part

    def names(self, text):
        return set(re.findall(r"(--[a-z0-9-]+)\s*:", text))

    def test_core_variables_exist_in_light_and_dark(self):
        light, dark = self.blocks()
        required = {"--surface-control", "--surface-hover", "--accent"}
        for label, text in (("light", light), ("dark", dark)):
            missing = required - self.names(text)
            self.assertEqual(missing, set(), label)

    def test_light_overrides_only_defined_variables(self):
        light, dark = self.blocks()
        self.assertEqual(self.names(light) - self.names(dark), set())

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


class CodeFileTest(unittest.TestCase):
    SOURCE = "\n".join(f"line {i} <b>" for i in range(1, 21)) + "\n"

    def html(self, marks, comments):
        return str(components.code_file("code/a<b>.py", self.SOURCE, marks, comments, anchor="c1"))

    def test_comment_sits_right_under_its_line(self):
        html = self.html({10: "bad"}, {10: ["<p>COMMENT</p>"]})
        self.assertRegex(html, r'mark-bad" id="c1-L10">.*?</div><p>COMMENT</p><div class="code-line" id="c1-L11"')

    def test_far_lines_are_folded_and_no_line_is_lost(self):
        html = self.html({10: "ok"}, {})
        self.assertEqual(re.findall(r'id="c1-L(\d+)"', html), [str(i) for i in range(1, 21)])
        self.assertEqual(re.findall(r"Show (\d+) more lines", html), ["6", "7"])

    def test_source_and_path_are_escaped_and_missing_lines_are_ignored(self):
        html = self.html({99: "ok"}, {99: ["<p>LOST</p>"]})
        self.assertNotIn("<b>", html)
        self.assertNotIn("LOST", html)


class SideNavTest(unittest.TestCase):
    def nav(self, role, path, stage=None, links=None):
        from types import SimpleNamespace

        return str(layout.side_nav(SimpleNamespace(role=role), path, stage, links))

    def test_professor_current_page(self):
        for path, label in (("/ui/", "Exams"), ("/ui/points/x", "Students"), ("/ui/roster/a", "Students"), ("/ui/schedule", "Schedule")):
            current = re.findall(r'aria-current="page"><span>([^<]+)<', self.nav("professor", path))
            self.assertEqual(current, [label], path)

    def test_closed_steps_are_not_links(self):
        nav = self.nav("student", "/ui/attempts/a/runs", 2, {1: "/one", 2: "/two"})
        self.assertEqual(re.findall(r'href="(/(?:one|two))"', nav), ["/one", "/two"])
        self.assertEqual(nav.count("locked"), 6)

    def test_no_navigation_before_login(self):
        self.assertEqual(str(layout.side_nav(None, "/ui/", None, None)), "")


class RegistrationTest(unittest.TestCase):
    def test_ui_modules_are_discovered_and_helpers_are_not(self):
        from n1.api import routes_ui

        self.assertGreaterEqual(len(routes_ui.REGISTERED), 10)
        for name in routes_ui.REGISTERED:
            self.assertFalse(name.rsplit(".", 1)[-1].startswith("_"), name)
        self.assertGreaterEqual(len(routes_ui.router.routes), 26)


if __name__ == "__main__":
    unittest.main()
