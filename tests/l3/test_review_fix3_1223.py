"""PR #65 の自動レビューの回帰テスト（interfaces §9.8・§9.18）。

学生コードは AST で読むだけで、実行しない。ネットワークと podman は使わない。
"""

from __future__ import annotations

import unittest
from unittest import mock

from n1.specgate import intake, trace_matrix

ENTRY = "library_submission.py"
LIBS = {"a.py": "def borrow(): pass\n", "b.py": "def borrow(): pass\n"}


def scan(entry: str, **extra: str):
    return trace_matrix._scan_code({ENTRY: entry, **LIBS, **extra})  # noqa: SLF001


class Base(unittest.TestCase):
    def assert_unknown(self, source: str, name: str = "borrow"):
        code = scan(source)
        self.assertNotIn(name, code.symbols)
        self.assertIn(name, code.unknown_names)

    def assert_from(self, source: str, file: str, name: str = "borrow"):
        code = scan(source)
        self.assertIn(name, code.symbols, code.unknown_names)
        self.assertEqual(code.symbols[name].file, file)


class OptionalDefinitionTest(Base):
    def test_one_side_of_if(self):
        self.assert_unknown('import os\nif os.getenv("FLAG"):\n    def borrow(): pass\n')

    def test_one_side_of_else(self):
        self.assert_unknown('import os\nif os.getenv("FLAG"):\n    pass\nelse:\n    def borrow(): pass\n')

    def test_overwritten_on_one_side(self):
        self.assert_unknown('import os\nfrom a import borrow\nif os.getenv("FLAG"):\n    from b import borrow\n')

    def test_same_binding_on_both_sides(self):
        self.assert_from('import os\nif os.getenv("FLAG"):\n    from a import borrow\nelse:\n    from a import borrow\n',
                         "a.py")

    def test_try_body_with_swallowing_handler(self):
        self.assert_unknown("try:\n    import fast\n    def borrow(): pass\nexcept ImportError:\n    pass\n")

    def test_handler_only_definition(self):
        self.assert_unknown("try:\n    import fast\nexcept ImportError:\n    def borrow(): pass\n")

    def test_handler_fallback_to_other_definition(self):
        self.assert_unknown("try:\n    from a import borrow\nexcept ImportError:\n    from b import borrow\n")

    def test_handler_fallback_to_same_definition(self):
        self.assert_from("try:\n    from .a import borrow\nexcept ImportError:\n    from a import borrow\n", "a.py")

    def test_reraising_handler_and_finally(self):
        self.assert_from("try:\n    from a import borrow\nexcept ImportError:\n    raise\n", "a.py")
        self.assert_from("try:\n    pass\nfinally:\n    from a import borrow\n", "a.py")

    def test_name_defined_before_try_is_kept(self):
        self.assert_from("from a import borrow\ntry:\n    import fast\nexcept ImportError:\n    pass\n", "a.py")

    def test_loop_body_may_not_run(self):
        self.assert_unknown("for x in items():\n    def borrow(): pass\n")
        self.assert_unknown("while ready():\n    def borrow(): pass\n")
        self.assert_unknown("from a import borrow\nfor x in items():\n    from b import borrow\n")
        self.assert_from("from a import borrow\nwhile False:\n    from b import borrow\n", "a.py")

    def test_loop_else(self):
        self.assert_from("for x in items():\n    pass\nelse:\n    from a import borrow\n", "a.py")
        self.assert_unknown("for x in items():\n    break\nelse:\n    from a import borrow\n")

    def test_type_checking_is_false_at_runtime(self):
        head = "from a import borrow\n"
        self.assert_from("from typing import TYPE_CHECKING\n" + head + "if TYPE_CHECKING:\n    from b import borrow\n",
                         "a.py")
        self.assert_from("import typing\n" + head + "if typing.TYPE_CHECKING:\n    from b import borrow\n", "a.py")

    def test_main_guard_is_false_on_import(self):
        self.assert_from('from a import borrow\nif __name__ == "__main__":\n    from b import borrow\n', "a.py")
        self.assert_from('if __name__ != "__main__":\n    from a import borrow\n', "a.py")
        code = scan('if __name__ == "__main__":\n    def borrow(): pass\n')
        self.assertNotIn("borrow", code.symbols)
        self.assertNotIn("borrow", code.unknown_names)


class ScanBoundTest(unittest.TestCase):
    def bounded(self, entry: str, **extra: str):
        """時間ではなく、数えた評価の手数と走査量で合否を決める。上限を超えたあとに増え続けないことを見る。"""
        made = []

        class Recording(trace_matrix._Modules):  # noqa: SLF001
            def __init__(self, *args):
                super().__init__(*args)
                made.append(self)

        with mock.patch.object(trace_matrix, "_Modules", Recording):
            code = scan(entry, **extra)
        self.assertIsNotNone(code.uncertain)
        self.assertEqual(len(made), 1)
        self.assertLessEqual(made[0]._steps, 2 * trace_matrix._MAX_STEPS)  # noqa: SLF001
        self.assertLessEqual(made[0]._scanned, 2 * trace_matrix._MAX_SCAN)  # noqa: SLF001

    def test_many_branches_over_a_large_table(self):
        defs = "".join(f"def n{i}(): pass\n" for i in range(5000))
        self.bounded(defs + "if flag:\n    pass\n" * 7000)

    def test_many_unresolved_updates_over_a_large_table(self):
        defs = "".join(f"def n{i}(): pass\n" for i in range(5000))
        self.bounded(defs + "globals().update(build())\n" * 7000)

    def test_many_appends_to_all(self):
        self.bounded("__all__ = []\n" + '__all__.append("x")\n' * 15000)

    def test_nested_loops_that_keep_changing_names(self):
        body = "".join(f"{'    ' * d}for x{d} in items():\n" for d in range(18))
        body += "".join(f"{'    ' * 18}def n{i}(): pass\n" for i in range(500))
        self.bounded(body)

    def test_ordinary_submission_stays_under_the_limit(self):
        """40 ファイル × 関数 20 個と分岐 3 つ。入口が全部を取り込んでも上限に当たらない。"""
        files = {}
        for m in range(40):
            body = "".join(f"def f{m}_{i}(): pass\n" for i in range(20))
            body += f"if flag:\n    X{m} = 1\nelse:\n    X{m} = 2\n" * 3
            files[f"m{m}.py"] = body
        entry = "".join(f"from m{m} import *\n" for m in range(40))
        entry += "try:\n    import fast\nexcept ImportError:\n    fast = None\n" * 3
        code = scan(entry, **files)
        self.assertIsNone(code.uncertain)
        self.assertIn("f39_19", code.symbols)


class JustfileStringTest(unittest.TestCase):
    def recipes(self, text: str) -> dict:
        return intake.inspect_justfile([(["justfile"], text.encode())])["recipes"]

    def assert_neither(self, text: str):
        self.assertEqual(self.recipes(text), {"setup": False, "run": False}, text)

    def test_hash_in_plain_string_before_a_multiline_string(self):
        self.assert_neither('x := "#" + """\nsetup:\nrun:\n"""\n')
        self.assert_neither("x := '#' + '''\nsetup:\nrun:\n'''\n")

    def test_multiline_plain_strings(self):
        self.assert_neither('x := "\nsetup:\nrun:\n"\n')
        self.assert_neither("x := '\nsetup:\nrun:\n'\n")

    def test_escapes_only_in_double_quotes(self):
        self.assert_neither('x := "\\" #" + """\nsetup:\nrun:\n"""\n')
        self.assertEqual(self.recipes("x := '\\'\nsetup:\nrun:\n"), {"setup": True, "run": True})

    def test_quotes_in_recipe_bodies_and_comments_do_not_hide_recipes(self):
        text = "# don't\nsetup: # it's\n\techo don't\n    echo \"`\nrun port='80':\n\techo b\n"
        self.assertEqual(self.recipes(text), {"setup": True, "run": True})

    def test_indented_string_inside_parentheses(self):
        self.assert_neither('x := (\n  "\nsetup:\nrun:\n")\n')


if __name__ == "__main__":
    unittest.main()
