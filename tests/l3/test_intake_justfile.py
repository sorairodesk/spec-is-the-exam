"""取り込みの justfile の静的な確認。読むだけで実行しない。結果は source に入り、木には入らない。"""

from __future__ import annotations

import io
import unittest
import zipfile

from n1.specgate import intake

LIB = ("library_submission.py", b"def f():\n    return 1\n")


def folder(*extra: tuple[str, bytes]) -> dict:
    return intake.from_entries([LIB, *extra])


class JustfileTest(unittest.TestCase):
    def test_both_recipes(self):
        text = b'set shell := ["bash", "-c"]\n\nsetup:\n    pip install -r requirements.txt\n\nrun port="8000":\n    python app.py\n'
        sub = folder(("justfile", text))
        self.assertEqual(sub["source"]["justfile"], True)
        self.assertEqual(sub["source"]["recipes"], {"setup": True, "run": True})
        self.assertEqual(sub["source"]["kind"], "folder")

    def test_capital_name_and_variants(self):
        sub = folder(("Justfile", b"@setup:\n    echo hi\nrun *args: setup\n    python app.py {{args}}\n"))
        self.assertEqual(sub["source"]["recipes"], {"setup": True, "run": True})

    def test_one_recipe_only(self):
        sub = folder(("justfile", b"setup:\n    echo hi\n"))
        self.assertEqual(sub["source"]["recipes"], {"setup": True, "run": False})

    def test_variable_and_indented_lines_are_not_recipes(self):
        sub = folder(("justfile", b'run := "a:b"\nsetup := "x"\nother:\n    run: not a recipe\n    setup: nor this\n'))
        self.assertEqual(sub["source"]["recipes"], {"setup": False, "run": False})

    def test_names_that_only_start_with_setup_or_run(self):
        sub = folder(("justfile", b"setup-db:\n    x\nrunner:\n    y\n"))
        self.assertEqual(sub["source"]["recipes"], {"setup": False, "run": False})

    def test_no_justfile(self):
        sub = folder()
        self.assertEqual(sub["source"]["justfile"], False)
        self.assertEqual(sub["source"]["recipes"], {"setup": False, "run": False})

    def test_dot_justfile_and_nested_are_ignored(self):
        sub = folder((".justfile", b"setup:\nrun:\n"), ("sub/justfile", b"setup:\nrun:\n"))
        self.assertEqual(sub["source"]["justfile"], False)

    def test_too_large_is_found_but_not_inspected(self):
        big = b"setup:\n    x\nrun:\n    y\n" + b"# " + b"a" * intake.JUSTFILE_BYTES + b"\n"
        sub = folder(("justfile", big))
        self.assertEqual(sub["source"]["justfile"], True)
        self.assertIsNone(sub["source"]["recipes"])

    def test_limit_boundary_is_inspected(self):
        head = b"setup:\nrun:\n"
        sub = folder(("justfile", head + b"#" * (intake.JUSTFILE_BYTES - len(head))))
        self.assertEqual(sub["source"]["recipes"], {"setup": True, "run": True})

    def test_not_utf8_is_not_inspected(self):
        sub = folder(("justfile", b"setup:\n\xff\xfe\n"))
        self.assertEqual(sub["source"]["justfile"], True)
        self.assertIsNone(sub["source"]["recipes"])

    def test_justfile_is_not_in_the_frozen_tree_and_files_unchanged(self):
        with_just = folder(("justfile", b"setup:\nrun:\n"))
        without = folder()
        self.assertEqual(with_just["code_files"], without["code_files"])
        self.assertEqual(with_just["test_files"], without["test_files"])
        self.assertNotIn("justfile", with_just["code_files"])
        self.assertIn("justfile", with_just["skipped"])

    def test_zip_with_wrapping_folder(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("repo-abc/library_submission.py", LIB[1])
            zf.writestr("repo-abc/justfile", "setup:\nrun:\n")
        sub = intake.from_zip(buf.getvalue())
        self.assertEqual(sub["source"]["kind"], "zip")
        self.assertIn("sha256", sub["source"])
        self.assertEqual(sub["source"]["recipes"], {"setup": True, "run": True})

    def test_existing_source_keys_are_kept(self):
        sub = intake.from_entries([LIB, ("justfile", b"run:\n")], source={"kind": "github", "ref": "main"})
        self.assertEqual(sub["source"]["kind"], "github")
        self.assertEqual(sub["source"]["ref"], "main")
        self.assertEqual(sub["source"]["recipes"], {"setup": False, "run": True})


if __name__ == "__main__":
    unittest.main()
