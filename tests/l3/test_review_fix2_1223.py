"""12/23 午後の自動レビュー（#62）の回帰テスト。直す前は落ちる（interfaces §9.15）。

学生コードは AST で読むだけで、実行しない。ネットワークと podman は使わない。
"""

from __future__ import annotations

import time
import unittest

from n1.specgate import intake, trace_matrix

IMPL = "libpkg/core/impl.py"
PKG = {"libpkg/__init__.py": "", "libpkg/core/__init__.py": ""}
MODIMPL = "def borrow(): pass\ndef return_book(): pass\n"


def scan(files: dict):
    return trace_matrix._scan_code(files)  # noqa: SLF001


def found(code, name):
    sym = code.symbols.get(name)
    return None if sym is None else sym.file


def update_files(cond: str) -> dict:
    return {
        "library_submission.py": ("from libpkg.core import impl\n"
                                  f"globals().update({{k: v for k, v in vars(impl).items() if {cond}}})\n"),
        **PKG, IMPL: MODIMPL,
    }


class BranchTest(unittest.TestCase):
    def test_false_constant_branch_is_not_taken(self):
        files = {"library_submission.py": "from a import borrow\nif False:\n    from b import borrow\n",
                 "a.py": "def borrow(): pass\n", "b.py": "def borrow(): pass\n"}
        self.assertEqual(found(scan(files), "borrow"), "a.py")

    def test_true_constant_branch_skips_else(self):
        files = {"library_submission.py": "if 1:\n    from a import borrow\nelse:\n    from b import borrow\n",
                 "a.py": "def borrow(): pass\n", "b.py": "def borrow(): pass\n"}
        self.assertEqual(found(scan(files), "borrow"), "a.py")

    def test_undecidable_branch_with_different_bindings_is_unknown(self):
        files = {"library_submission.py": ("import os\nfrom a import borrow\nif os.environ:\n    from b import borrow\n"),
                 "a.py": "def borrow(): pass\n", "b.py": "def borrow(): pass\n"}
        code = scan(files)
        self.assertIsNone(found(code, "borrow"))
        self.assertIn("borrow", code.unknown_names)

    def test_undecidable_branch_with_same_binding_is_kept(self):
        files = {"library_submission.py": ("import os\nif os.environ:\n    from a import borrow\nelse:\n    from a import borrow\n"),
                 "a.py": "def borrow(): pass\n"}
        self.assertEqual(found(scan(files), "borrow"), "a.py")

    def test_definition_in_one_branch_only_is_unknown(self):
        """実行時に存在しないかもしれないので、確定した公開の定義にしない（PR #65 の指摘）。"""
        files = {"library_submission.py": "import os\nif os.environ:\n    def borrow(): pass\n"}
        code = scan(files)
        self.assertIsNone(found(code, "borrow"))
        self.assertIn("borrow", code.unknown_names)


class UnresolvedUpdateTest(unittest.TestCase):
    def test_unresolved_update_makes_earlier_bindings_unknown(self):
        files = {"library_submission.py": "from a import borrow\nglobals().update(build())\n",
                 "a.py": "def borrow(): pass\n"}
        code = scan(files)
        self.assertIsNone(found(code, "borrow"))
        self.assertIn("borrow", code.unknown_names)

    def test_explicit_rebinding_after_update_is_definite(self):
        files = {"library_submission.py": "from a import borrow\nglobals().update(build())\nfrom a import borrow\n",
                 "a.py": "def borrow(): pass\n"}
        self.assertEqual(found(scan(files), "borrow"), "a.py")

    def test_unresolved_globals_subscript_assignment_taints(self):
        files = {"library_submission.py": "from a import borrow\nglobals()[make()] = 1\n",
                 "a.py": "def borrow(): pass\n"}
        self.assertIn("borrow", scan(files).unknown_names)

    def test_resolved_package_form_is_unchanged(self):
        code = scan(update_files("not k.startswith('_')"))
        self.assertEqual(found(code, "borrow"), IMPL)
        self.assertEqual(found(code, "return_book"), IMPL)


class CompareTest(unittest.TestCase):
    def test_equality_with_list_is_always_false(self):
        code = scan(update_files('k == ["borrow"]'))
        self.assertIsNone(found(code, "borrow"))
        self.assertNotIn("borrow", code.unknown_names)

    def test_in_string_is_substring_test(self):
        code = scan(update_files('k in "borrow,return_book"'))
        self.assertEqual(found(code, "borrow"), IMPL)
        self.assertEqual(found(code, "return_book"), IMPL)

    def test_equality_with_string_and_membership_in_list(self):
        self.assertEqual(found(scan(update_files('k == "borrow"')), "borrow"), IMPL)
        self.assertIsNone(found(scan(update_files('k == "borrow"')), "return_book"))
        self.assertEqual(found(scan(update_files('k in ["borrow"]')), "borrow"), IMPL)
        self.assertIsNone(found(scan(update_files('k not in ["borrow"]')), "borrow"))

    def test_constant_condition_in_comprehension(self):
        self.assertIsNone(found(scan(update_files("False")), "borrow"))
        self.assertEqual(found(scan(update_files("True")), "borrow"), IMPL)


class WorkBoundTest(unittest.TestCase):
    def test_comprehension_condition_cost_is_counted(self):
        """5000 個の名前 × 10000 個の定数リスト。条件の評価量も上限に数え、不明にして早く終わる。"""
        names = "".join(f"def n{i}(): pass\n" for i in range(5000))
        items = ", ".join(f'"x{i}"' for i in range(9000))
        files = {
            "library_submission.py": ("from libpkg.core import impl\n"
                                      "globals().update({k: v for k, v in vars(impl).items() "
                                      f"if k in [{items}]}})\n"),
            **PKG, IMPL: names,
        }
        start = time.monotonic()
        code = scan(files)
        self.assertLess(time.monotonic() - start, 2.0)
        self.assertIsNotNone(code.uncertain)

    def test_long_string_condition_cost_is_counted(self):
        names = "".join(f"def n{i}(): pass\n" for i in range(5000))
        big = "a" * 200000
        files = {
            "library_submission.py": ("from libpkg.core import impl\n"
                                      "globals().update({k: v for k, v in vars(impl).items() "
                                      f'if k in "{big}"}})\n'),
            **PKG, IMPL: names,
        }
        start = time.monotonic()
        code = scan(files)
        self.assertLess(time.monotonic() - start, 2.0)
        self.assertIsNotNone(code.uncertain)


class JustfileCommentTest(unittest.TestCase):
    def recipes(self, text: str) -> dict:
        return intake.inspect_justfile([(["justfile"], text.encode())])["recipes"]

    def test_backtick_in_comments_does_not_hide_recipe(self):
        text = "# note `\nsetup:\n\techo a\n# note `\nrun:\n\techo b\n"
        self.assertEqual(self.recipes(text), {"setup": True, "run": True})

    def test_recipe_inside_multiline_string_is_still_ignored(self):
        text = 'x := """\nsetup:\nrun:\n"""\n'
        self.assertEqual(self.recipes(text), {"setup": False, "run": False})

    def test_hash_inside_string_does_not_start_a_comment(self):
        text = 'x := """ # \n"""\nsetup:\n\techo a\n'
        self.assertEqual(self.recipes(text), {"setup": True, "run": False})


if __name__ == "__main__":
    unittest.main()
