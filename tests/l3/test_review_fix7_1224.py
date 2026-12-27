"""PR #90 の自動レビューの回帰テスト（interfaces §9.22）。

学生コードは AST で読むだけで、実行しない。ネットワークと podman は使わない。
"""

from __future__ import annotations

import unittest

from test_review_fix3_1223 import Base, scan

A = "from a import borrow\n"
BOTH = "from b import borrow as other\n" + A
STAR_MODULE = "def borrow(): pass\n__all__ = ['borrow']\n"


class ExceptTypeBindingTest(Base):
    def test_earlier_clause_that_did_not_match(self):
        """PR #90 の指摘1。"""
        self.assert_unknown(A + "try:\n    raise ValueError\nexcept (borrow := TypeError):\n    pass\n"
                            "except ValueError:\n    pass\n")

    def test_earlier_clause_rebinds_but_later_clause_does_not_see_it(self):
        self.assert_unknown(A + "try:\n    risky()\nexcept (borrow := TypeError):\n    from a import borrow\n"
                            "except ValueError:\n    pass\n")

    def test_earlier_clause_that_reraises(self):
        self.assert_unknown(A + "try:\n    risky()\nexcept (borrow := TypeError):\n    raise\n"
                            "except ValueError:\n    pass\n")

    def test_no_clause_matches_and_finally_swallows(self):
        self.assert_unknown(A + "for i in (1,):\n    try:\n        raise ValueError\n"
                            "    except (borrow := TypeError):\n        from a import borrow\n"
                            "    finally:\n        break\n")

    def test_body_without_exception_is_not_the_only_path(self):
        self.assert_from(A + "try:\n    pass\nexcept (borrow := TypeError):\n    pass\n" + A, "a.py")


class ComprehensionTargetTest(Base):
    def test_globals_subscript_target(self):
        """PR #90 の指摘2。"""
        self.assert_unknown(A + "[None for globals()['borrow'] in (1,)]\n")
        self.assert_unknown(A + "x = {0 for x, globals()['borrow'] in items()}\n")

    def test_walrus_in_the_target_expression(self):
        self.assert_unknown(A + "[None for x[(borrow := 0)] in (1,)]\n")

    def test_local_names_do_not_bind(self):
        for source in ("[None for borrow in (1,)]", "[None for x, (borrow, *y) in items()]",
                       "[None for x.borrow in (1,)]", "[None for x[borrow] in (1,)]"):
            with self.subTest(source):
                self.assert_from(f"{A}{source}\n", "a.py")


class UndeterminedKeyTest(Base):
    def assert_star_is_unknown(self, tail: str):
        code = scan("from m import *\n", **{"m.py": STAR_MODULE + tail})
        self.assertNotIn("borrow", code.symbols, tail)
        self.assertIsNotNone(code.uncertain, tail)

    def test_dunder_all_is_lost(self):
        """PR #90 の指摘3。"""
        for tail in ("globals()[key()] = []\n",
                     "globals()[key()], x = items()\n",
                     "for globals()[key()] in items():\n    pass\n",
                     "for i in (1,):\n    globals()[key()] = []\n",
                     "try:\n    globals()[key()] = []\nexcept Exception:\n    pass\n",
                     "with ctx():\n    globals()[key()] = []\n",
                     "globals().update(build())\n"):
            with self.subTest(tail):
                self.assert_star_is_unknown(tail)

    def test_unknown_key_may_add_names_to_dunder_all(self):
        for write in ("globals()[key()] = ['borrow']", "globals()[key()], x = items()",
                      "for globals()[key()] in items():\n    pass"):
            with self.subTest(write):
                code = scan(A + "from m import *\n", **{"m.py": f"__all__ = []\n{write}\n"})
                self.assertIn("borrow", code.unknown_names)

    def test_constant_dunder_all_key_and_in_place_changes(self):
        for tail in ("globals()['__all__'] = []\n",
                     "globals()['__all__'], x = items()\n",
                     "del __all__\n",
                     "del __all__[0]\n",
                     "__all__[:] = []\n",
                     "x = __all__.remove('borrow')\n",
                     "vars()['__all__'] = []\n"):
            with self.subTest(tail):
                code = scan("from m import *\n", **{"m.py": STAR_MODULE + tail})
                self.assertNotIn("borrow", code.symbols)
                self.assertIsNotNone(code.uncertain)

    def test_star_import_of_unknown_names_clobbers_the_importer(self):
        code = scan(A + "from m import *\n", **{"m.py": "globals()[key()] = 1\n"})
        self.assertIn("borrow", code.unknown_names)

    def test_dunder_all_assigned_again_is_certain(self):
        code = scan("from m import *\n",
                    **{"m.py": "globals()[key()] = 1\ndef borrow(): pass\n__all__ = ['borrow']\n"})
        self.assertIn("borrow", code.symbols)


class NamespaceWriteTest(Base):
    def test_named_writes(self):
        for source in ("vars()['borrow'] = other",
                       "locals()['borrow'] = other",
                       "vars().update({'borrow': other})",
                       "del vars()['borrow']",
                       "del globals()['borrow']",
                       "globals().pop('borrow')",
                       "x = globals().pop('borrow', None)",
                       "globals().setdefault('borrow', other)",
                       "globals().__setitem__('borrow', other)",
                       "globals().__delitem__('borrow')",
                       "dict.__setitem__(globals(), 'borrow', other)",
                       "setattr(sys.modules[__name__], 'borrow', other)",
                       "delattr(sys.modules[__name__], 'borrow')",
                       "sys.modules[__name__].borrow = other",
                       "sys.modules[__name__].__dict__['borrow'] = other",
                       "vars(sys.modules[__name__])['borrow'] = other"):
            with self.subTest(source):
                self.assert_unknown(f"{BOTH}{source}\n")
                self.assert_from(f"{BOTH}{source}\n{A}", "a.py")

    def test_undetermined_writes(self):
        for source in ("globals().pop(key())",
                       "globals().popitem()",
                       "globals().clear()",
                       "x = globals().update(build())",
                       "locals().update(build())",
                       "setattr(sys.modules[__name__], key(), other)",
                       "sys.modules[__name__].__dict__.update(build())",
                       "exec('pass')",
                       "exec(source, globals())",
                       "x = eval(source)"):
            with self.subTest(source):
                self.assert_unknown(f"{BOTH}{source}\n")

    def test_writes_inside_expressions(self):
        write = "globals().pop('borrow')"
        for source in (f"if {write}:\n    pass",
                       f"while {write}:\n    break",
                       f"for x in {write}:\n    pass",
                       f"with {write}:\n    pass",
                       f"@{write}\ndef f():\n    pass",
                       f"def f(x={write}):\n    pass",
                       f"class C({write}):\n    pass",
                       f"try:\n    risky()\nexcept {write}:\n    pass",
                       f"match {write}:\n    case 1:\n        pass",
                       f"x = [{write} for i in items()]",
                       f"x = list(map(lambda i: {write}, items()))",
                       f"class C:\n    {write}",
                       "class C:\n    global borrow\n    borrow = 1",
                       "class C:\n    class D:\n        globals()['borrow'] = 1"):
            with self.subTest(source):
                self.assert_unknown(f"{BOTH}{source}\n")

    def test_not_module_writes(self):
        for source in ("x = globals().get('borrow')",
                       "x = globals()['borrow']",
                       "exec(source, {})",
                       "setattr(x, 'borrow', 1)",
                       "x.update(globals())",
                       "class C:\n    vars()['borrow'] = 1",
                       "class C:\n    borrow = 1\n    locals().pop('borrow')",
                       "def f():\n    globals()['borrow'] = 1"):
            with self.subTest(source):
                self.assert_from(f"{A}{source}\n", "a.py")


if __name__ == "__main__":
    unittest.main()
