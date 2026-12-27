"""パッケージに分けた提出でも、P1-TRACE が1ファイルの提出と同じ結果になること。"""

from __future__ import annotations

import unittest

from test_matrix import CODE_OK
from test_p1_trace import FULL_TRACE, TESTS_FULL, LEDGER, P1TraceRoutesBase, ledger_spec

IMPL = "libpkg/core/impl.py"
INIT_FILES = {"libpkg/__init__.py": "", "libpkg/core/__init__.py": ""}

OPS = ("init_library", "borrow", "return_book", "due_date", "active_loans")

ENTRIES = {
    "absolute_names": "from libpkg.core.impl import " + ", ".join(OPS) + "\n",
    "absolute_star": "from libpkg.core.impl import *\n",
    "relative_names": "from .libpkg.core.impl import " + ", ".join(OPS) + "\n",
    "package_reexport": "from libpkg import " + ", ".join(OPS) + "\n",
    "module_alias_update": (
        "from libpkg.core import impl as _impl\n"
        "globals().update({k: v for k, v in vars(_impl).items() if not k.startswith('__')})\n"
    ),
    "module_import_assign": (
        "from libpkg.core import impl\n"
        + "".join(f"{op} = impl.{op}\n" for op in OPS)
    ),
    "import_module_assign": (
        "import libpkg.core.impl as impl\n"
        + "".join(f"{op} = impl.{op}\n" for op in OPS)
    ),
}


def package_files(entry: str) -> dict:
    files = {"library_submission.py": entry, IMPL: CODE_OK, **INIT_FILES}
    if entry == ENTRIES["package_reexport"]:
        files["libpkg/__init__.py"] = "from .core.impl import " + ", ".join(OPS) + "\n"
    return files


class PackageTraceTest(P1TraceRoutesBase):
    def freeze_files(self, spec, code_files):
        self.draft()
        self.assertEqual(self.decide().status, 201)
        body = {"spec": spec, "code_files": code_files, "test_files": {"test_lib.py": TESTS_FULL}}
        r = self.student.post(f"/attempts/{self.aid}/freeze", json_body=body, headers=self.h("f1", 1))
        self.assertEqual(r.status, 200, r.text)

    def test_single_file_baseline(self):
        self.freeze_files(ledger_spec(), {"library_submission.py": CODE_OK})
        self.assertEqual(self.trace()["confirmed"], 9)

    def test_split_package_matches_single_file(self):
        self.assertEqual(len(FULL_TRACE), 9)
        for name, entry in ENTRIES.items():
            with self.subTest(entry=name):
                self.setUp()
                self.freeze_files(ledger_spec(), package_files(entry))
                out = self.trace()
                self.assertEqual((out["confirmed"], out["required"]), (9, 9),
                                 [i["status"] for i in out["items"]])


if __name__ == "__main__":
    unittest.main()
