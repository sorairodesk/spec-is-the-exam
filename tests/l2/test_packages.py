"""サブフォルダとパッケージに分けた提出の import（interfaces §9.8 の「実行（L2）」）。

podman と supervisor.IMAGE のイメージが必要。ダミーの学生コードだけを使い、学生コードは container の中の
学生プロセスで動く。ホストでは import も exec もしない。
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "src"))

from n1.runner import RunMeta, run_cases  # noqa: E402
from test_isolation import DATA, LID, have_image, my_containers, rid, script  # noqa: E402

OK = "OK"


def run(tag, files, *calls):
    return run_cases(code_files=files, case_scripts=[script("K-" + tag, *calls)], limits_id=LID,
                     run_meta=RunMeta(rid("pkg-" + tag)), data_dir=DATA, retry_timeouts=False)


def values(res):
    """1 ケースの各手順の (kind, value, exception)。"""
    c = res.cases[0]
    return [(s.kind, s.value, s.exception) for s in c.steps]


@unittest.skipUnless(have_image(), "worker image not built")
class PackageImportTest(unittest.TestCase):
    maxDiff = None

    def tearDown(self):
        self.assertEqual(my_containers(), [], "container left behind")

    def assertCompleted(self, res):
        self.assertEqual(res.status, "ok", res.infra_reason)
        self.assertEqual(res.cases[0].outcome, "completed", res.cases[0])

    def test_package_namespace_and_module_imports(self):
        files = {
            "library_submission.py": (
                "import helpers\n"
                "import pkg\n"
                "from pkg.sub import f\n"
                "from pkg.sub.deep import g\n"
                "from ns.inner.mod import h\n"
                "import ns\n"
                "def probe(**k):\n"
                "    return [helpers.VALUE, pkg.NAME, f(), g(), h(),\n"
                "            getattr(ns, '__file__', None) is None, list(pkg.__path__), pkg.__file__, helpers.__file__,\n"
                "            pkg.sub.__name__, pkg.sub.__package__, f.__module__]\n").encode(),
            "helpers.py": b"VALUE = 'helpers'\n",
            "pkg/__init__.py": b"from .base import NAME\n",
            "pkg/base.py": b"NAME = 'pkg'\n",
            "pkg/sub/__init__.py": b"from .impl import f\n",
            "pkg/sub/impl.py": b"from ..base import NAME\ndef f():\n    return NAME + '.sub.f'\n",
            "pkg/sub/deep.py": b"import helpers\ndef g():\n    return helpers.VALUE + '.g'\n",
            "ns/inner/mod.py": b"def h():\n    return 'ns.inner.h'\n",
        }
        res = run("tree", files, "probe")
        self.assertCompleted(res)
        self.assertEqual(values(res), [("return", [
            "helpers", "pkg", "pkg.sub.f", "helpers.g", "ns.inner.h",
            True, ["<submission>/pkg"], "<submission>/pkg/__init__.py", "<submission>/helpers.py",
            "pkg.sub", "pkg.sub", "pkg.sub.impl"], None)])

    def test_priority_follows_python(self):
        """同じ名前は package、module、namespace の順。名前空間のフォルダは標準ライブラリを隠さない。"""
        files = {
            "library_submission.py": (
                "import dup\n"
                "import csv\n"
                "import other\n"
                "def probe(**k):\n"
                "    return [dup.WHO, hasattr(csv, 'reader'), other.WHO]\n").encode(),
            "dup.py": b"WHO = 'module'\n",
            "dup/__init__.py": b"WHO = 'package'\n",
            "csv/evil.py": b"raise SystemExit(9)\n",
            "other.py": b"WHO = 'module'\n",
            "other/x.py": b"WHO = 'namespace'\n",
        }
        res = run("prio", files, "probe")
        self.assertCompleted(res)
        self.assertEqual(values(res), [("return", ["package", True, "module"], None)])

    def test_contract_and_entry_folders_are_not_importable(self):
        """library_contract・library_submission と同じ名前のフォルダの下は import させない（公式の契約を守る）。"""
        files = {
            "library_submission.py": (
                "import library_contract\n"
                "def probe(**k):\n"
                "    out = [library_contract.__file__, hasattr(library_contract, 'FORGED')]\n"
                "    for name in ('library_contract.extra', 'library_submission.extra'):\n"
                "        try:\n"
                "            __import__(name)\n"
                "            out.append('imported')\n"
                "        except ImportError as e:\n"
                "            out.append(type(e).__name__)\n"
                "    return out\n").encode(),
            "library_contract/__init__.py": b"FORGED = True\n",
            "library_contract/extra.py": b"FORGED = True\n",
            "library_submission/extra.py": b"X = 1\n",
        }
        res = run("reserved", files, "probe")
        self.assertCompleted(res)
        self.assertEqual(values(res), [("return", [
            "<submission>/library_contract.py", False, "ModuleNotFoundError", "ModuleNotFoundError"], None)])

    def test_missing_submodule_is_import_error_observation(self):
        files = {"library_submission.py": b"from pkg.nothere import f\n", "pkg/__init__.py": b""}
        res = run("missing", files, "probe")
        self.assertCompleted(res)
        self.assertEqual(values(res), [("raise", None, "OtherException:ModuleNotFoundError")])

    def test_bad_path_is_refused_by_harness(self):
        """worker は import できない形のパスを受け取らない（Run 全体が infra_error になる）。"""
        for i, bad in enumerate(("../x.py", "a//b.py", "a-b/x.py")):
            with self.subTest(path=bad):
                res = run("bad%d" % i, {"library_submission.py": b"def probe(**k):\n    return 1\n", bad: b""},
                          "probe")
                self.assertEqual(res.status, "infra_error")


if __name__ == "__main__":
    unittest.main()
