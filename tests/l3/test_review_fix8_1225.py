"""PR #95 の自動レビューの回帰テスト（interfaces §9.23）。

学生コードは AST で読むだけで、実行しない。ネットワークと podman は使わない。
"""

from __future__ import annotations

import unittest

from test_review_fix3_1223 import Base, scan

A = "from a import borrow\n"
STAR_MODULE = "def borrow(): pass\n__all__ = ['borrow']\n"


class ExecLocalsTest(Base):
    def test_locals_may_be_the_module_namespace(self):
        """PR #95 の指摘1。"""
        for source in ('exec("borrow = 1", {}, globals())',
                       'eval("(borrow := 1)", {}, globals())',
                       'exec("borrow = 1", {}, locals=globals())',
                       'exec("borrow = 1", globals={}, locals=ns)',
                       'class C:\n    exec("borrow = 1", {}, globals())'):
            with self.subTest(source):
                self.assert_unknown(f"{A}{source}\n")

    def test_locals_that_cannot_be_the_module_namespace(self):
        for source in ("exec(source, {}, {})",
                       "exec(source, {}, None)",
                       "class C:\n    exec(source, {}, locals())"):
            with self.subTest(source):
                self.assert_from(f"{A}{source}\n", "a.py")


class GlobalExceptNameTest(Base):
    def test_class_body_except_name_declared_global(self):
        """PR #95 の指摘2。"""
        body = "    try:\n        raise ValueError\n    except ValueError as borrow:\n        pass\n"
        self.assert_unknown(f"{A}class C:\n    global borrow\n{body}")

    def test_class_body_except_name_is_local(self):
        self.assert_from(f"{A}class C:\n    try:\n        raise ValueError\n"
                         "    except ValueError as borrow:\n        pass\n", "a.py")


class ClassDunderAllTest(unittest.TestCase):
    def assert_star(self, tail: str, known: bool):
        code = scan("from m import *\n", **{"m.py": STAR_MODULE + tail})
        if known:
            self.assertIn("borrow", code.symbols, code.uncertain)
            self.assertIsNone(code.uncertain)
        else:
            self.assertNotIn("borrow", code.symbols)
            self.assertIsNotNone(code.uncertain)

    def test_class_local_assignment(self):
        """PR #95 の指摘3。"""
        for tail in ("class C:\n    __all__ = []\n",
                     "class C:\n    __all__: list = []\n",
                     "class C:\n    __all__, x = items()\n"):
            with self.subTest(tail):
                self.assert_star(tail, known=True)

    def test_module_list_is_still_lost(self):
        for tail in ("class C:\n    global __all__\n    __all__ = []\n",
                     "class C:\n    __all__.append(name())\n",
                     "class C:\n    __all__ += [name()]\n",
                     "class C:\n    __all__[:] = []\n",
                     "class C:\n    del __all__[0]\n"):
            with self.subTest(tail):
                self.assert_star(tail, known=False)


if __name__ == "__main__":
    unittest.main()
