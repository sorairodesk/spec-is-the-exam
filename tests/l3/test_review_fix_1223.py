"""12/23 の自動レビュー（#30・#37・#48・#49）の回帰テスト。直す前は落ちる。

学生コードは AST で読むだけで、実行しない。ネットワークと podman は使わない。
"""

from __future__ import annotations

import bz2
import io
import lzma
import time
import unittest
import zipfile
from unittest import mock

from n1.core import evidence
from n1.specgate import intake, service, trace_matrix
from n1.specgate.intake import IntakeError, from_entries, from_zip

LIB = ("library_submission.py", b"X = 1\n")


def scan(files: dict):
    return trace_matrix._scan_code(files)  # noqa: SLF001


def found(code, name):
    sym = code.symbols.get(name)
    return None if sym is None else sym.file


class ImportResolverTest(unittest.TestCase):
    def test_repeated_star_import_does_not_explode(self):
        """#30 P0：自分自身への `from a import *` を10行置いても止まらない。"""
        files = {"library_submission.py": "from a import borrow\n", "a.py": "from a import *\n" * 10}
        start = time.monotonic()
        code = scan(files)
        self.assertLess(time.monotonic() - start, 2.0)
        self.assertIsNone(found(code, "borrow"))

    def test_chain_of_star_imports_is_bounded(self):
        files = {"library_submission.py": "from m0 import *\n"}
        for i in range(30):
            files[f"m{i}.py"] = "".join(f"from m{j} import *\n" for j in range(i + 1, 31)) if i < 12 else "from m30 import *\n"
        files["m30.py"] = "def borrow(): pass\n"
        start = time.monotonic()
        code = scan(files)
        self.assertLess(time.monotonic() - start, 5.0)
        self.assertEqual(found(code, "borrow"), "m30.py")

    def test_step_budget_makes_result_unknown(self):
        files = {"library_submission.py": "from big import *\n",
                 "big.py": "".join(f"def f{i}(): pass\n" for i in range(trace_matrix._MAX_STEPS + 10))}  # noqa: SLF001
        code = scan(files)
        self.assertIsNotNone(code.uncertain)

    def test_globals_update_dict_exposes_only_listed_names(self):
        """#49：`globals().update({"borrow": m.borrow})` で return_book まで公開扱いにしない。"""
        files = {
            "library_submission.py": ("from libpkg.core import impl as m\n"
                                      'globals().update({"borrow": m.borrow})\n'),
            "libpkg/__init__.py": "", "libpkg/core/__init__.py": "",
            "libpkg/core/impl.py": "def borrow(): pass\ndef return_book(): pass\n",
        }
        code = scan(files)
        self.assertEqual(found(code, "borrow"), "libpkg/core/impl.py")
        self.assertIsNone(found(code, "return_book"))

    def test_alias_rebinding_follows_statement_order(self):
        """#49：後の `import b as m` が、先の update の対象を変えない。"""
        files = {
            "library_submission.py": "import a as m\nglobals().update(vars(m))\nimport b as m\n",
            "a.py": "def borrow(): pass\n", "b.py": "def other(): pass\n",
        }
        code = scan(files)
        self.assertEqual(found(code, "borrow"), "a.py")
        self.assertIsNone(found(code, "other"))

    def test_plain_import_module_update(self):
        """#49：`import impl` と `globals().update(vars(impl))`。"""
        files = {"library_submission.py": "import impl\nglobals().update(vars(impl))\n",
                 "impl.py": "def borrow(): pass\n"}
        self.assertEqual(found(scan(files), "borrow"), "impl.py")

    def test_update_from_package_that_reexports(self):
        """#49：転送元が再エクスポートする関数も公開される。"""
        files = {
            "library_submission.py": "from libpkg import core as m\nglobals().update(vars(m))\n",
            "libpkg/__init__.py": "", "libpkg/core/__init__.py": "from .impl import borrow\n",
            "libpkg/core/impl.py": "def borrow(): pass\ndef hidden(): pass\n",
        }
        code = scan(files)
        self.assertEqual(found(code, "borrow"), "libpkg/core/impl.py")
        self.assertIsNone(found(code, "hidden"))

    def test_dunder_all_is_respected_in_star_import(self):
        """#30：`__all__ = []` なら公開されない。再公開は見つかる。"""
        hidden = {"library_submission.py": "from x import *\n", "x.py": "__all__ = []\ndef borrow(): pass\n"}
        self.assertIsNone(found(scan(hidden), "borrow"))
        listed = {"library_submission.py": "from x import *\n", "x.py": "__all__ = ['borrow']\ndef borrow(): pass\ndef other(): pass\n"}
        code = scan(listed)
        self.assertEqual(found(code, "borrow"), "x.py")
        self.assertIsNone(found(code, "other"))
        reexport = {"library_submission.py": "from x import *\n", "x.py": "from impl import borrow\n",
                    "impl.py": "def borrow(): pass\n"}
        self.assertEqual(found(scan(reexport), "borrow"), "impl.py")

    def test_dynamic_all_is_unknown_not_linked(self):
        files = {"library_submission.py": "from x import *\n", "x.py": "__all__ = make()\ndef borrow(): pass\n"}
        code = scan(files)
        self.assertIsNone(found(code, "borrow"))
        self.assertIsNotNone(code.uncertain)

    def test_later_definition_wins_over_earlier_import(self):
        """#30：`from old import borrow` のあとの `def borrow` が根拠になる。"""
        files = {"library_submission.py": "from old import borrow\ndef borrow(): pass\n", "old.py": "def borrow(): pass\n"}
        self.assertEqual(found(scan(files), "borrow"), "library_submission.py")
        files = {"library_submission.py": "def borrow(): pass\nfrom old import borrow\n", "old.py": "def borrow(): pass\n"}
        self.assertEqual(found(scan(files), "borrow"), "old.py")

    def test_regular_package_wins_over_module(self):
        """#30 P2：ops.py と ops/__init__.py があるとき、通常パッケージが先。"""
        files = {"library_submission.py": "from ops import borrow\n",
                 "ops.py": "def borrow(): pass\n", "ops/__init__.py": "def borrow(): pass\n"}
        self.assertEqual(found(scan(files), "borrow"), "ops/__init__.py")

    def test_unresolvable_update_is_unknown(self):
        files = {"library_submission.py": "import impl\nglobals().update(build(impl))\n", "impl.py": "def borrow(): pass\n"}
        code = scan(files)
        self.assertIsNone(found(code, "borrow"))
        self.assertIsNotNone(code.uncertain)

    def test_filtered_comprehension(self):
        files = {"library_submission.py": ("import impl\n"
                                           "globals().update({k: v for k, v in vars(impl).items() if not k.startswith('_')})\n"),
                 "impl.py": "def borrow(): pass\ndef _hidden(): pass\n"}
        code = scan(files)
        self.assertEqual(found(code, "borrow"), "impl.py")
        self.assertIsNone(found(code, "_hidden"))


def zip_with(method: int, name: str = "library_submission.py", data: bytes = b"X = 1\n") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as zf:
        zf.writestr(name, data)
    return buf.getvalue()


class IntakeReviewTest(unittest.TestCase):
    def test_multiline_string_is_not_a_recipe(self):
        """#48：複数行の文字列の中の `setup:` `run:` を recipe にしない。"""
        sub = from_entries([LIB, ("justfile", b'message := """\nsetup:\nrun:\n"""\n')])
        self.assertEqual(sub["source"]["recipes"], {"setup": False, "run": False})
        sub = from_entries([LIB, ("justfile", b"x := '''\nsetup:\n'''\nrun:\n\techo\n")])
        self.assertEqual(sub["source"]["recipes"], {"setup": False, "run": True})

    def test_justfile_and_capital_justfile_are_rejected_in_any_order(self):
        """#48：両方あれば入力の順に関係なく拒否する。"""
        a, b = ("justfile", b"setup:\n"), ("Justfile", b"run:\n")
        for items in ([LIB, a, b], [LIB, b, a]):
            with self.assertRaises(IntakeError):
                from_entries(items)

    def test_hidden_only_top_folder_is_not_stripped(self):
        """#30 P2：`.git/library_submission.py` だけの提出を入口にしない。"""
        with self.assertRaises(IntakeError):
            from_entries([(".git/library_submission.py", b"X = 1\n")])
        self.assertIn("library_submission.py", from_entries([("repo/library_submission.py", b"X = 1\n")])["code_files"])

    def test_only_stored_and_deflate_zip(self):
        """#30：bzip2・lzma は拒否する。無圧縮と deflate は通す。"""
        for method in (zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA):
            with self.subTest(method=method), self.assertRaises(IntakeError) as ctx:
                from_zip(zip_with(method))
            self.assertIn("圧縮方式", ctx.exception.reason)
        for method in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            self.assertIn("library_submission.py", from_zip(zip_with(method))["code_files"])
        self.assertTrue(bz2 and lzma)

    def test_corrupt_deflate_data_is_intake_error(self):
        """#30：中央ディレクトリは正常で、圧縮データだけが壊れた ZIP は IntakeError。"""
        data = bytearray(zip_with(zipfile.ZIP_DEFLATED, data=b"X = 1\n" * 200))
        start = data.index(b"PK\x03\x04")
        name_len = int.from_bytes(data[start + 26:start + 28], "little")
        extra_len = int.from_bytes(data[start + 28:start + 30], "little")
        body = start + 30 + name_len + extra_len
        for i in range(body, body + 6):
            data[i] ^= 0xFF
        with self.assertRaises(IntakeError):
            from_zip(bytes(data))

    def test_drip_feed_response_hits_absolute_deadline(self):
        """#30：少量ずつ届く応答でも、合計の期限で止まる。"""

        class Resp:
            status = 200

            def getheaders(self):
                return []

            def read1(self, n):
                time.sleep(0.05)
                return b"x"

        class Conn:
            sock = None

            def __init__(self, host, timeout):
                pass

            def request(self, *a, **k):
                pass

            def getresponse(self):
                return Resp()

            def close(self):
                pass

        with mock.patch.object(intake.http.client, "HTTPSConnection", Conn):
            fetch = intake._default_fetch(time.monotonic() + 0.4, 10 ** 9)  # noqa: SLF001
            start = time.monotonic()
            with self.assertRaises(TimeoutError):
                fetch("https://api.github.com/repos/a/b/commits/main")
        self.assertLess(time.monotonic() - start, 2.0)


class StoredSourceTest(unittest.TestCase):
    def test_source_flag_overrides_claim(self):
        """#30：HTTP の自己申告は verified: false。本文の verified は使わない。"""
        claimed = service._source({"kind": "github", "commit_sha": "f" * 40, "verified": True}, verified=False)  # noqa: SLF001
        self.assertIs(claimed["verified"], False)
        self.assertIs(service._source({"kind": "zip"})["verified"], True)  # noqa: SLF001

    def test_reused_commit_source_wins(self):
        """#30：すでにある commit の source を応答に出す。"""
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            store = evidence.EvidenceStore(tmp + "/ev.git")
            old = {"kind": "zip", "sha256": "0" * 64, "verified": True}
            tree = store.put_tree(service._snapshot_tree({"a": 1}, {"x.py": "X = 1\n"}, {}, old))  # noqa: SLF001
            commit = store.make_commit(tree, None, "p1")
            new = {"kind": "zip", "sha256": "1" * 64, "verified": True}
            self.assertEqual(service._stored_source(store, commit), (old, False))  # noqa: SLF001
            self.assertNotEqual(new, old)

    def test_replay_source_comes_from_commit(self):
        """§9.15：再送の指定にかかわらず、commit に保存した source の有無を含めて復元する。"""
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            store = evidence.EvidenceStore(tmp + "/ev.git")
            stored = {"kind": "zip", "sha256": "0" * 64, "verified": True}
            claimed = {"kind": "github", "commit_sha": "f" * 40, "verified": False}
            with_src = store.make_commit(store.put_tree(
                service._snapshot_tree({"a": 1}, {"x.py": "X = 1\n"}, {}, stored)), None, "p1")  # noqa: SLF001
            without = store.make_commit(store.put_tree(
                service._snapshot_tree({"a": 1}, {"x.py": "X = 1\n"}, {}, None)), None, "p1")  # noqa: SLF001
            resp: dict = {}
            service._put_stored_source(resp, store, with_src, None)  # noqa: SLF001
            self.assertEqual(resp, {"source": stored})  # 初回だけ指定、再送では指定なし
            resp = {}
            service._put_stored_source(resp, store, without, claimed)  # noqa: SLF001
            self.assertEqual(resp, {"source": None})  # 初回は指定なし、再送で指定
            resp = {}
            service._put_stored_source(resp, store, without, None)  # noqa: SLF001
            self.assertEqual(resp, {})  # 1ファイルの提出の応答は変えない
            resp = {}
            service._put_stored_source(resp, store, "0" * 40, claimed)  # noqa: SLF001
            self.assertEqual(resp, {"source": None, "source_unreadable": True})


if __name__ == "__main__":
    unittest.main()
