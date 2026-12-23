"""PR #78 の自動レビューの回帰テスト（interfaces §9.19）。

学生コードは AST で読むだけで、実行しない。ネットワークと podman は使わない。
"""

from __future__ import annotations

import unittest

from test_review_fix3_1223 import Base, scan


class TypeCheckingOriginTest(Base):
    HEAD = "from a import borrow\n"

    def assert_unknown_under(self, imports: str, condition: str):
        self.assert_unknown(f"{imports}{self.HEAD}if {condition}:\n    from b import borrow\n")

    def assert_false_under(self, imports: str, condition: str):
        self.assert_from(f"{imports}{self.HEAD}if {condition}:\n    from b import borrow\n", "a.py")

    def test_same_name_from_elsewhere_is_not_decided(self):
        self.assert_unknown_under("from settings import TYPE_CHECKING\n", "TYPE_CHECKING")
        self.assert_unknown_under("from typing import cast as TYPE_CHECKING\n", "TYPE_CHECKING")
        self.assert_unknown_under("import os as typing\n", "typing.TYPE_CHECKING")
        self.assert_unknown_under("import settings\n", "settings.TYPE_CHECKING")
        self.assert_unknown_under("", "TYPE_CHECKING")

    def test_origin_is_lost_when_the_two_sides_differ(self):
        imports = ("import os\nif os.sep:\n    from typing import TYPE_CHECKING\n"
                   "else:\n    from settings import TYPE_CHECKING\n")
        self.assert_unknown_under(imports, "TYPE_CHECKING")

    def test_typing_under_another_name_is_false(self):
        self.assert_false_under("from typing import TYPE_CHECKING as TC\n", "TC")
        self.assert_false_under("import typing as t\n", "t.TYPE_CHECKING")
        self.assert_false_under("from typing import *\n", "TYPE_CHECKING")


class TryMidwayTest(Base):
    def test_rebound_and_restored_in_the_body(self):
        self.assert_unknown("from a import borrow\ntry:\n    from b import borrow\n    risky()\n"
                            "    from a import borrow\nexcept Exception:\n    pass\n")

    def test_defined_and_deleted_in_the_body(self):
        self.assert_unknown("try:\n    def borrow(): pass\n    risky()\n    del borrow\nexcept Exception:\n    pass\n")

    def test_midway_binding_in_a_nested_branch(self):
        self.assert_unknown("from a import borrow\ntry:\n    if ready():\n        from b import borrow\n"
                            "        risky()\n        from a import borrow\nexcept Exception:\n    pass\n")

    def test_same_binding_throughout_is_kept(self):
        self.assert_from("from a import borrow\ntry:\n    from a import borrow\n    risky()\n"
                         "except Exception:\n    pass\n", "a.py")


class ExceptNameTest(Base):
    def test_name_is_deleted_at_the_end_of_the_handler(self):
        self.assert_unknown("def borrow(): pass\ntry:\n    risky()\nexcept Exception as borrow:\n    pass\n")
        self.assert_unknown("def borrow(): pass\ntry:\n    risky()\nexcept Exception as borrow:\n    def borrow(): pass\n")

    def test_name_is_bound_inside_the_handler(self):
        self.assert_unknown("from a import borrow\ntry:\n    risky()\nexcept Exception as borrow:\n"
                            "    globals()['lend'] = borrow\n", "lend")

    def test_new_name_does_not_appear(self):
        code = scan("try:\n    risky()\nexcept Exception as err:\n    pass\n")
        self.assertNotIn("err", code.symbols)
        self.assertNotIn("err", code.unknown_names)


class LoopJumpTest(Base):
    def assert_absent(self, source: str, name: str = "borrow"):
        code = scan(source)
        self.assertNotIn(name, code.symbols)
        self.assertNotIn(name, code.unknown_names)

    def test_statements_after_break_or_continue_are_not_evaluated(self):
        for jump in ("break", "continue"):
            with self.subTest(jump):
                self.assert_absent(f"for x in items():\n    {jump}\n    def borrow(): pass\n")
                self.assert_from(f"from a import borrow\nwhile ready():\n    {jump}\n    from b import borrow\n", "a.py")
                self.assert_from(f"from a import borrow\nfor x in items():\n    if True:\n        {jump}\n"
                                 "    from b import borrow\n", "a.py")

    def test_both_sides_jump(self):
        self.assert_absent("for x in items():\n    if ready():\n        break\n    else:\n        continue\n"
                           "    def borrow(): pass\n")

    def test_jump_keeps_the_bindings_made_before_it(self):
        for jump in ("break", "continue"):
            with self.subTest(jump):
                self.assert_unknown(f"from a import borrow\nfor x in items():\n    if ready():\n"
                                    f"        from b import borrow\n        {jump}\n    from a import borrow\n")

    def test_finally_runs_on_the_way_out(self):
        self.assert_unknown("from a import borrow\nfor x in items():\n    try:\n        break\n"
                            "    finally:\n        from b import borrow\n")

    def test_break_in_handler_bypasses_else(self):
        self.assert_unknown("for x in items():\n    try:\n        risky()\n    except Exception:\n        break\n"
                            "else:\n    from a import borrow\n")

    def test_break_in_inner_loop_does_not_leave_the_outer_loop(self):
        self.assert_from("for x in items():\n    for y in items():\n        break\nelse:\n    from a import borrow\n",
                         "a.py")


class AllComparisonBoundTest(unittest.TestCase):
    def test_comparing_dunder_all_counts_toward_the_scan_limit(self):
        names = ", ".join(f"'n{i}'" for i in range(200))
        code = scan(f"__all__ = [{names}]\n" + "if flag:\n    pass\n" * 1000)
        self.assertIsNotNone(code.uncertain)


if __name__ == "__main__":
    unittest.main()
