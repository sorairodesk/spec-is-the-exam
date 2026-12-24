"""PR #86 の自動レビューの回帰テスト（interfaces §9.20・§9.21）。

学生コードは AST で読むだけで、実行しない。ネットワークと podman は使わない。
"""

from __future__ import annotations

import unittest

from test_review_fix3_1223 import Base, scan

A = "from a import borrow\n"
BOTH = "from b import borrow as other\n" + A


class WithAsTest(Base):
    def test_with_as_in_a_loop(self):
        """PR #86 の反例1。"""
        self.assert_unknown(BOTH + "for i in (1,):\n    with nullcontext(other) as borrow:\n        pass\n")

    def test_with_as_at_the_top_level(self):
        self.assert_unknown(BOTH + "with nullcontext(other) as borrow:\n    pass\n")

    def test_async_with(self):
        self.assert_unknown(BOTH + "async with ctx(other) as borrow:\n    pass\n")
        self.assert_unknown(A + "async with ctx():\n    from b import borrow\n")

    def test_with_as_tuple(self):
        self.assert_unknown(BOTH + "with ctx() as (x, *borrow):\n    pass\n")


class SwallowingWithTest(Base):
    def test_binding_in_the_body_is_unknown_after_with(self):
        for body in ("from b import borrow", "risky()\n    from b import borrow", "del borrow",
                     "from b import borrow\n    risky()\n    from a import borrow"):
            with self.subTest(body):
                self.assert_unknown(f"{A}with suppress(Exception):\n    {body}\n")

    def test_dunder_all(self):
        module = "def borrow(): pass\n__all__ = ['borrow']\nwith suppress(Exception):\n    __all__ = []\n"
        code = scan("from m import *\n", **{"m.py": module})
        self.assertNotIn("borrow", code.symbols)
        self.assertIsNotNone(code.uncertain)

    def test_handler_that_reraises_inside_with(self):
        self.assert_unknown(A + "with suppress(Exception):\n    try:\n        risky()\n    except Exception:\n"
                            "        from b import borrow\n        raise\n")


class UntrackedBindingTest(Base):
    def test_statements(self):
        for source in (
            "borrow, x = other, 1",
            "[x, borrow] = 1, other",
            "x, *borrow = items()",
            "x = (y, (borrow, z)) = items()",
            "(borrow := other)",
            "x = (borrow := other)",
            "print((borrow := other))",
            "x = [(borrow := i) for i in items()]",
            "if (borrow := other):\n    pass",
            "while (borrow := other):\n    break",
            "for x in (borrow := other):\n    pass",
            "def f(x=(borrow := other)):\n    pass",
            "class C((borrow := object)):\n    pass",
            "assert (borrow := other)",
            "for borrow in items():\n    pass",
            "for x, borrow in items():\n    pass",
            "borrow += 1",
            "del (x, borrow)",
            "match other:\n    case borrow:\n        pass",
            "match other:\n    case [x, *borrow]:\n        pass",
            "match other:\n    case {'k': 1, **borrow}:\n        pass",
            "match other:\n    case (1 | 2) as borrow:\n        pass",
            "match other:\n    case _ if (borrow := other):\n        pass",
            "match other:\n    case 1:\n        from b import borrow",
            "globals()['borrow'], x = items()",
            "globals()['borrow'] += 1",
        ):
            with self.subTest(source):
                self.assert_unknown(f"{BOTH}{source}\n")

    def test_inside_a_loop_and_a_try(self):
        for source in ("borrow, x = items()", "(borrow := other)", "borrow += 1",
                       "match other:\n    case borrow:\n        pass"):
            body = "".join(f"        {line}\n" for line in source.splitlines())
            with self.subTest(source):
                self.assert_unknown(f"{BOTH}for i in (1,):\n    if i:\n{body}")
                self.assert_unknown(f"{BOTH}try:\n    if i:\n{body}    risky()\n    from a import borrow\n"
                                    "except Exception:\n    pass\n")

    def test_break_inside_match(self):
        self.assert_unknown("from b import borrow\nfor i in items():\n    match i:\n        case 1:\n"
                            "            break\nelse:\n    from a import borrow\n")

    def test_dunder_all_unpacked(self):
        module = "def borrow(): pass\n__all__ = ['borrow']\n__all__, x = items()\n"
        code = scan("from m import *\n", **{"m.py": module})
        self.assertNotIn("borrow", code.symbols)
        self.assertIsNotNone(code.uncertain)

    def test_rebinding_afterwards_is_certain(self):
        for source in ("borrow, x = items()", "(borrow := 1)", "borrow += 1",
                       "with ctx() as borrow:\n    pass", "match x:\n    case borrow:\n        pass"):
            with self.subTest(source):
                self.assert_from(f"{BOTH}{source}\n{A}", "a.py")

    def test_local_scopes_do_not_bind(self):
        for source in ("x = [borrow for borrow in items()]", "x = lambda: (borrow := 1)",
                       "def f():\n    borrow = 1", "class C:\n    borrow = 1", "x.borrow = 1",
                       "x[borrow] = 1", "with ctx() as x.borrow:\n    pass"):
            with self.subTest(source):
                self.assert_from(f"{A}{source}\n", "a.py")


class FinallyCancelsJumpTest(Base):
    ELSE = "else:\n    from a import borrow\n"

    def loop(self, body: str) -> str:
        return "from b import borrow\nfor i in (1,):\n" + body + self.ELSE

    def test_continue_cancels_break(self):
        """PR #86 の反例2。"""
        self.assert_from(self.loop("    try:\n        break\n    finally:\n        continue\n"), "a.py")

    def test_continue_cancels_break_in_handler_and_orelse(self):
        self.assert_from(self.loop("    try:\n        risky()\n    except Exception:\n        break\n"
                                   "    else:\n        break\n    finally:\n        continue\n"), "a.py")

    def test_continue_cancels_break_on_one_side(self):
        self.assert_from(self.loop("    try:\n        if flag():\n            break\n"
                                   "    finally:\n        continue\n"), "a.py")

    def test_both_sides_of_finally_jump(self):
        self.assert_from(self.loop("    try:\n        break\n    finally:\n        if flag():\n"
                                   "            continue\n        else:\n            continue\n"), "a.py")

    def test_finally_that_may_not_jump_keeps_break(self):
        self.assert_unknown(self.loop("    try:\n        break\n    finally:\n        if flag():\n"
                                      "            continue\n"))

    def test_break_outside_the_try_is_kept(self):
        self.assert_unknown(self.loop("    if flag():\n        break\n    try:\n        break\n"
                                      "    finally:\n        continue\n"))

    def test_finally_break_still_breaks(self):
        self.assert_unknown(self.loop("    try:\n        pass\n    finally:\n        break\n"))


if __name__ == "__main__":
    unittest.main()
