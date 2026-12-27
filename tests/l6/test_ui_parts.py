"""担当ごとの文言ファイル（strings_<接頭辞>.py）と CSS（static/parts/<名前>.css）の取り込み。"""

from __future__ import annotations

import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from n1.api.router import Request
from n1.web import layout, strings, views
from n1.web.strings import EN, StringsPartError, merge_part
from l6_helpers import UiTest


def part(**entries: str) -> types.SimpleNamespace:
    return types.SimpleNamespace(EN=dict(entries))


class StringsPartTest(unittest.TestCase):
    def test_keys_with_prefix_are_added(self):
        target = {"home_x": "x"}
        merge_part(target, part(student_title="T", student_other="O"), "strings_student")
        self.assertEqual(target["student_title"], "T")
        self.assertEqual(target["home_x"], "x")

    def test_duplicate_key_stops(self):
        target = {"student_title": "old"}
        with self.assertRaises(StringsPartError):
            merge_part(target, part(student_title="new"), "strings_student")
        self.assertEqual(target["student_title"], "old")

    def test_key_with_other_prefix_stops(self):
        with self.assertRaises(StringsPartError):
            merge_part({}, part(prof_title="T"), "strings_student")

    def test_prefix_needs_the_underscore(self):
        with self.assertRaises(StringsPartError):
            merge_part({}, part(studentx="T"), "strings_student")

    def test_missing_or_bad_en_stops(self):
        with self.assertRaises(StringsPartError):
            merge_part({}, types.SimpleNamespace(), "strings_student")
        with self.assertRaises(StringsPartError):
            merge_part({}, part(student_a=1), "strings_student")  # type: ignore[arg-type]

    def test_load_parts_reads_modules_in_name_order_and_stops_on_collision(self):
        import sys

        a = part(aaa_one="1")
        b = part(bbb_one="2")
        c = part(aaa_one="clash")
        fake = [types.SimpleNamespace(name=n) for n in ("strings_bbb", "strings_aaa", "strings", "other")]
        with mock.patch("pkgutil.iter_modules", return_value=fake), \
                mock.patch.dict(sys.modules, {"n1.web.strings_aaa": a, "n1.web.strings_bbb": b}):
            target: dict[str, str] = {}
            self.assertEqual(strings.load_parts(target), ["strings_aaa", "strings_bbb"])
            self.assertEqual(target, {"aaa_one": "1", "bbb_one": "2"})
        with mock.patch("pkgutil.iter_modules", return_value=fake), \
                mock.patch.dict(sys.modules, {"n1.web.strings_aaa": a, "n1.web.strings_bbb": c}):
            with self.assertRaises(StringsPartError):
                strings.load_parts({})

    def test_current_parts_load_cleanly(self):
        self.assertIsInstance(strings.LOADED_PARTS, list)
        for name in strings.LOADED_PARTS:
            prefix = name[len("strings_"):] + "_"
            self.assertTrue(any(k.startswith(prefix) for k in EN), name)


class PartCssTest(UiTest):
    def with_parts(self, files: dict[str, str]):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "parts").mkdir()
        for name, text in files.items():
            (root / "parts" / name).write_text(text, encoding="utf-8")
        for module in (layout, views):
            patcher = mock.patch.object(module, "STATIC", root)
            patcher.start()
            self.addCleanup(patcher.stop)
        return root

    def test_no_parts_folder_gives_no_links(self):
        root = self.with_parts({})
        (root / "parts").rmdir()
        self.assertEqual(layout.part_css_names(), [])

    def test_links_follow_name_order_after_app_css(self):
        self.with_parts({"b.css": "b{}", "a.css": "a{}", "note.txt": "x", "bad name.css": "x"})
        page = layout.layout("T", views.Raw("<p>x</p>"))
        a, b = page.index("/ui/static/parts/a.css"), page.index("/ui/static/parts/b.css")
        self.assertLess(page.index("/ui/static/app.css"), a)
        self.assertLess(a, b)
        self.assertNotIn("note.txt", page)
        self.assertNotIn("bad name", page)

    def test_part_css_is_served_and_others_are_404(self):
        self.with_parts({"a.css": "a{color:red}"})
        client = self.login("student")
        r = client.get("/ui/static/parts/a.css")
        self.assertEqual(r.status, 200)
        self.assertIn("a{color:red}", r.text)
        self.assertTrue(any(k.lower() == "content-type" and "text/css" in v for k, v in r.headers))
        self.assertEqual(client.get("/ui/static/parts/missing.css").status, 404)
        self.assertEqual(client.get("/ui/static/parts/a.txt").status, 404)
        self.assertEqual(client.get("/ui/static/parts/..%2Ftokens.css").status, 404)

    def test_symlink_and_directory_named_css_are_not_listed_or_served(self):
        root = self.with_parts({"ok.css": "ok{}"})
        outside = root / "outside-secret.txt"
        outside.write_text("SECRET-OUTSIDE", encoding="utf-8")
        (root / "parts" / "link.css").symlink_to(outside)
        (root / "parts" / "dir.css").mkdir()
        self.assertEqual(layout.part_css_names(), ["ok"])
        client = self.login("student")
        r = client.get("/ui/static/parts/link.css")
        self.assertEqual(r.status, 404)
        self.assertNotIn("SECRET-OUTSIDE", r.text)
        self.assertEqual(client.get("/ui/static/parts/dir.css").status, 404)
        self.assertEqual(client.get("/ui/static/parts/ok.css").status, 200)
        self.assertNotIn("dir.css", client.get("/ui/").text)

    def test_parts_folder_that_is_itself_a_symlink_is_refused(self):
        root = self.with_parts({})
        (root / "parts").rmdir()
        outside = root.parent / (root.name + "-outside")
        outside.mkdir()
        self.addCleanup(lambda: [p.unlink() for p in outside.iterdir()] and None or outside.rmdir())
        (outside / "example.css").write_text("SECRET-OUTSIDE{}", encoding="utf-8")
        (root / "parts").symlink_to(outside, target_is_directory=True)
        self.assertEqual(layout.part_css_names(), [])
        self.assertFalse(layout.is_servable(root / "parts" / "example.css"))
        r = self.login("student").get("/ui/static/parts/example.css")
        self.assertEqual(r.status, 404)
        self.assertNotIn("SECRET-OUTSIDE", r.text)

    def test_existing_pages_have_no_part_links_when_folder_is_absent(self):
        page = self.login("student").get("/ui/").text
        self.assertIn("/ui/static/app.css", page)


if __name__ == "__main__":
    unittest.main()
