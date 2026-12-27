"""PR #83 の自動レビューの回帰テスト（interfaces §9.20）。

学生コードは AST で読むだけで、実行しない。ネットワークと podman は使わない。
"""

from __future__ import annotations

import unittest

from test_review_fix3_1223 import Base, scan

HEAD = "from a import borrow\n"
TYPED = "from typing import TYPE_CHECKING as T\n" + HEAD
# T を途中で偽でない値にしてから元に戻す。途中で例外が出ると、T は真になりうる
T_MIDWAY = "from os import sep as T\nrisky()\nfrom typing import TYPE_CHECKING as T\n"


def indent(text: str, depth: int = 1) -> str:
    return "".join("    " * depth + line + "\n" for line in text.splitlines())


class TryOriginTest(Base):
    def test_origin_changed_midway(self):
        self.assert_unknown(TYPED + "try:\n" + indent(T_MIDWAY) + "except Exception:\n    pass\n"
                            "if T:\n    from b import borrow\n")


class LoopCarriedTest(Base):
    def test_change_reaches_break_in_the_next_iteration(self):
        for loop in ("for i in (0, 1):", "while ready():", "async for i in stream():"):
            with self.subTest(loop):
                self.assert_unknown(f"{HEAD}{loop}\n    if flag():\n        break\n    from b import borrow\n"
                                    "else:\n    from a import borrow\n")

    def test_nested_loops(self):
        self.assert_unknown(HEAD + "for i in (0, 1):\n    for j in (0,):\n        if i:\n            break\n"
                            "    else:\n        from b import borrow\n        continue\n    break\n"
                            "else:\n    from a import borrow\n")
        self.assert_unknown(HEAD + "for i in (0, 1):\n    while ready():\n        from b import borrow\n"
                            "        break\n    from a import borrow\n")

    def test_condition_true_only_in_the_second_iteration(self):
        for loop in ("for x in items():", "while ready():"):
            with self.subTest(loop):
                self.assert_unknown(f"{TYPED}{loop}\n    if T:\n        from b import borrow\n"
                                    "    from os import sep as T\n")

    def test_condition_two_steps_away(self):
        self.assert_unknown("from typing import TYPE_CHECKING as U\n" + TYPED + "for x in items():\n"
                            "    if T:\n        from b import borrow\n    if U:\n        from os import sep as T\n"
                            "    from os import sep as U\n")


class LoopFinallyTest(Base):
    def test_finally_break_swallows_the_exception(self):
        for jump in ("break", "continue"):
            with self.subTest(jump):
                self.assert_unknown(f"{HEAD}for i in (1,):\n    try:\n        from b import borrow\n"
                                    f"        risky()\n        from a import borrow\n    finally:\n        {jump}\n")

    def test_with_around_try_finally(self):
        self.assert_unknown(HEAD + "for i in (1,):\n    with ctx():\n        try:\n            from b import borrow\n"
                            "            risky()\n            from a import borrow\n        finally:\n"
                            "            continue\n")
        self.assert_unknown(HEAD + "for i in (1,):\n    try:\n        with ctx():\n            from b import borrow\n"
                            "            risky()\n            from a import borrow\n    finally:\n        break\n")

    def test_condition_in_finally_sees_the_midway_binding(self):
        self.assert_unknown(TYPED + "for i in (1,):\n    try:\n" + indent(T_MIDWAY, 2)
                            + "    finally:\n        if T:\n            from b import borrow\n        break\n")

    def test_condition_in_finally_before_an_outer_handler(self):
        self.assert_unknown(TYPED + "try:\n    try:\n" + indent(T_MIDWAY, 2)
                            + "    finally:\n        if T:\n            from b import borrow\n"
                            "except Exception:\n    pass\n")

    def test_reraising_handler_inside_another_try(self):
        self.assert_unknown(HEAD + "try:\n    try:\n        risky()\n    except Exception:\n"
                            "        from b import borrow\n        raise\nexcept Exception:\n    pass\n")


class LoopAllTest(unittest.TestCase):
    def assert_dynamic(self, body: str):
        module = "def borrow(): pass\ndef lend(): pass\n__all__ = ['borrow']\n" + body
        code = scan("from m import *\n", **{"m.py": module})
        self.assertNotIn("borrow", code.symbols)
        self.assertIsNotNone(code.uncertain)

    def test_dunder_all_changed_and_restored(self):
        self.assert_dynamic("for i in (1,):\n    try:\n        __all__ = ['lend']\n        risky()\n"
                            "        __all__ = ['borrow']\n    finally:\n        break\n")

    def test_dunder_all_changed_in_the_loop(self):
        self.assert_dynamic("while ready():\n    __all__.append('lend')\n    __all__ = ['borrow']\n")


class OrdinaryAnswerTest(Base):
    """不明にしすぎないこと。直す前のコードでも通る。"""

    def test_definition_after_a_loop_or_try_is_certain(self):
        loop = HEAD + "for x in items():\n    from b import borrow\n"
        self.assert_from(loop + "from a import borrow\n", "a.py")
        self.assert_from(loop + "def borrow(): pass\n", "library_submission.py")
        self.assert_from("try:\n    import fast\nexcept ImportError:\n    fast = None\ndef borrow(): pass\n",
                         "library_submission.py")

    def test_names_untouched_by_the_loop_are_kept(self):
        self.assert_from(TYPED + "total = 0\nfor x in items():\n    total = total + x\n"
                         "    if T:\n        from b import borrow\n", "a.py")

    def test_loop_else_without_break(self):
        self.assert_from("for x in items():\n    from b import borrow\nelse:\n    from a import borrow\n", "a.py")

    def test_try_finally_at_the_top_level(self):
        self.assert_from("try:\n    from a import borrow\nfinally:\n    cleanup()\n", "a.py")

    def test_loop_in_a_package_with_globals_update(self):
        code = scan("from pkg import core\nfor x in items():\n    pass\nglobals().update(vars(core))\n",
                    **{"pkg/__init__.py": "", "pkg/core.py": "def lend(): pass\n"})
        self.assertEqual(code.symbols["lend"].file, "pkg/core.py")
        self.assertIsNone(code.uncertain)


if __name__ == "__main__":
    unittest.main()
