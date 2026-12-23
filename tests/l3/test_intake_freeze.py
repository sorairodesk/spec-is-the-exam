"""複数ファイルの提出（interfaces §9.8）。対応表が import を定義のあるファイルまでたどることと、
取り込んだ提出を P1・P2 の凍結に渡して、凍結版の置き場所と submission_source.json を確かめる。

契約実行は fake（Config.runner_mode の既定）か差し替え。実 podman で複数ファイルを動かすのは、
L2 がサブフォルダの import に対応してから。学生コードは AST で読むだけで、ホストで import・実行しない。
"""

from __future__ import annotations

import io
import json
import unittest
import zipfile

from l3helpers import dev_spec
from n1.core import canonical
from n1.specgate import intake, matrix, parse, service
from test_freeze_p2 import P2_CODE, P2Flow
from test_matrix import CODE_OK, LEDGER, TESTS_OK, by_key, spec1, statuses
from test_service import ServiceTestBase

SHA = "89abcdef0123456789abcdef0123456789abcdef"

# CODE_OK（1ファイル）と同じ関数を、サブフォルダとパッケージに分けた提出
LIB = '''\
from library_contract import LibraryState, UnknownLoan
from ops.loans import borrow, due_date
from bootstrap import init_library as init_library
from pkg import return_book
from pkg.query import *
'''
SPLIT_CODE = {
    "library_submission.py": LIB,
    "ops/__init__.py": "",
    "ops/loans.py": '''\
from library_contract import UnknownLoan


def borrow(state, copy_id, borrower_id, *, on):
    return state


def due_date(state, loan_id):
    raise UnknownLoan(loan_id)
''',
    "legacy/loans.py": "def borrow(state):\n    return None\n",  # 同じ名前の別の定義（import で ops に決まる）
    "bootstrap.py": "def init_library(copies, borrowers, *, initial_loans=()):\n    return None\n",
    "pkg/__init__.py": "from .impl import return_book\n",
    "pkg/impl.py": '''\
def compute_fee(days):
    return max(days, 0) * 10


def return_book(state, loan_id, *, on):
    return compute_fee(0)
''',
    "pkg/query.py": "def active_loans(state, *, borrower_id=None):\n    return ()\n",
}
SPLIT_TESTS = {
    "tests/unit/test_borrow.py": "def test_T_borrow_dup():\n    assert True\n\n\ndef T_due_new():\n    assert 1\n",
    "tests/test_lib.py": TESTS_OK.split("\n\n\ndef test_T_borrow_dup")[0] + "\n" + TESTS_OK.split("pass\n\n\n", 2)[2],
}


def project_zip(prefix: str = "proj/") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path, text in {**SPLIT_CODE, **SPLIT_TESTS, "README.md": "# x\n"}.items():
            zf.writestr(prefix + path, text)
    return buf.getvalue()


def github_fetch(data: bytes):
    routes = {
        "https://api.github.com/repos/alice/lib/commits/v1.0": (200, {}, json.dumps({"sha": SHA}).encode()),
        f"https://codeload.github.com/alice/lib/zip/{SHA}": (200, {}, data),
    }
    return lambda url: routes.get(url, (404, {}, b""))


class SplitFixtureTest(unittest.TestCase):
    def test_fixture_tests_cover_same_ids(self):
        joined = "".join(SPLIT_TESTS.values())
        for name in ("test_T_borrow_dup", "T_due_new", "test_return_ontime", "test_T_init_negative",
                     "test_T_active_order", "test_T_init_independent"):
            self.assertIn(f"def {name}(", joined)


class MultiFileMatrixTest(unittest.TestCase):
    def test_same_cells_as_single_file(self):
        single = matrix(parse(spec1()), {"library_submission.py": CODE_OK}, {"test_lib.py": TESTS_OK}, LEDGER)
        split = matrix(parse(spec1()), SPLIT_CODE, SPLIT_TESTS, LEDGER)
        self.assertEqual(statuses(split), statuses(single))
        self.assertEqual(statuses(split), ["linked"] * 6, [c.reason for c in split.cells])
        self.assertEqual([(c.key, c.status, c.reason_code) for c in split.cells],
                         [(c.key, c.status, c.reason_code) for c in single.cells])

    def test_evidence_points_to_definition_files(self):
        cells = by_key(matrix(parse(spec1()), SPLIT_CODE, SPLIT_TESTS, LEDGER))
        expect = {"trace[0]": ("ops/loans.py", "borrow", "tests/unit/test_borrow.py"),
                  "trace[1]": ("ops/loans.py", "due_date", "tests/unit/test_borrow.py"),
                  "trace[2]": ("pkg/impl.py", "return_book", "tests/test_lib.py"),
                  "trace[3]": ("bootstrap.py", "init_library", "tests/test_lib.py"),
                  "trace[4]": ("pkg/query.py", "active_loans", "tests/test_lib.py")}
        for key, (file, symbol, test_file) in expect.items():
            ev = cells[key].evidence
            code = next(e for e in ev if e["kind"] == "code")
            test = next(e for e in ev if e["kind"] == "test")
            self.assertEqual((code["file"], code["symbol"], test["file"]), (file, symbol, test_file), key)
            line = SPLIT_CODE[file].splitlines()[code["start_line"] - 1]
            self.assertTrue(line.startswith(f"def {symbol}("), (key, line))

    def test_paths_inside_commit(self):
        code = {"code/" + p: t for p, t in SPLIT_CODE.items()}
        tests = {"tests/" + p: t for p, t in SPLIT_TESTS.items()}
        m = matrix(parse(spec1()), code, tests, LEDGER)
        self.assertEqual(statuses(m), ["linked"] * 6)
        ev = next(e for e in by_key(m)["trace[2]"].evidence if e["kind"] == "code")
        self.assertEqual(ev["file"], "code/pkg/impl.py")

    def test_imported_function_not_in_spec_is_red_plus(self):
        code = dict(SPLIT_CODE)
        code["library_submission.py"] = LIB + "from extra import export_csv\nfrom datetime import date\n"
        code["extra.py"] = "def export_csv(state):\n    return ''\n"
        cells = by_key(matrix(parse(spec1()), code, SPLIT_TESTS, LEDGER))
        self.assertEqual(cells["code[export_csv]"].status, "unspecified_implementation")
        self.assertEqual(cells["code[export_csv]"].evidence[0]["file"], "extra.py")
        self.assertNotIn("code[date]", cells)  # 提出にない（標準ライブラリの）名前は数えない
        self.assertNotIn("code[compute_fee]", cells)  # import していない補助関数は公開しない

    def test_entry_choice_and_ambiguity(self):
        nested = {**SPLIT_CODE, "vendor/library_submission.py": "def borrow():\n    pass\n"}
        m = matrix(parse(spec1()), nested, SPLIT_TESTS, LEDGER)
        self.assertEqual(m.sources["code"]["file"], "library_submission.py")
        self.assertEqual(statuses(m), ["linked"] * 6)
        twins = {"a/library_submission.py": CODE_OK, "b/library_submission.py": CODE_OK}
        m = matrix(parse(spec1()), twins, SPLIT_TESTS, LEDGER)
        self.assertEqual(m.sources["code"]["status"], "ambiguous")
        self.assertEqual(by_key(m)["trace[0]"].reason_code, "code_ambiguous")

    def test_unparsable_imported_file_is_unknown(self):
        code = {**SPLIT_CODE, "pkg/impl.py": "def return_book(:\n"}
        cell = by_key(matrix(parse(spec1()), code, SPLIT_TESTS, LEDGER))["trace[2]"]
        self.assertEqual((cell.status, cell.reason_code), ("unknown", "code_unparsed"))
        self.assertIn("pkg/impl.py", cell.reason)

    def test_missing_and_cyclic_imports_do_not_hang(self):
        code = {"library_submission.py": "from a import borrow\nfrom nowhere import due_date\n",
                "a.py": "from b import borrow\n", "b.py": "from a import borrow\n"}
        cells = by_key(matrix(parse(spec1()), code, SPLIT_TESTS, LEDGER))
        self.assertEqual(cells["trace[0]"].reason_code, "symbol_not_found")
        self.assertEqual(cells["trace[1]"].reason_code, "symbol_not_found")

    def test_relative_imports_inside_package(self):
        code = {"library_submission.py": "from app.api import borrow\n",
                "app/__init__.py": "", "app/api.py": "from .core.ops import borrow\n",
                "app/core/__init__.py": "", "app/core/ops.py": "from ..base import borrow\n",
                "app/base.py": "def borrow(state, copy_id, borrower_id, *, on):\n    return state\n"}
        cell = by_key(matrix(parse(spec1()), code, SPLIT_TESTS, LEDGER))["trace[0]"]
        self.assertEqual(cell.status, "linked")  # 相対 import を3段たどって実装に届く
        self.assertEqual(next(e for e in cell.evidence if e["kind"] == "code")["file"], "app/base.py")


class FreezeWithSourceTest(ServiceTestBase):
    """P1：取り込んだ提出を HTTP の凍結に渡す（契約実行は fake）。"""

    def body(self, sub):
        return {"spec": dev_spec(1), "code_files": sub["code_files"], "test_files": sub["test_files"],
                "source": sub["source"]}

    def freeze_http(self, body, req="f1"):
        self.draft()
        self.assertEqual(self.decide().status, 201)
        return self.student.post(f"/attempts/{self.aid}/freeze", json_body=body, headers=self.h(req, 1))

    def test_zip_submission_is_frozen_with_source(self):
        data = project_zip()
        sub = intake.from_zip(data)
        r = self.freeze_http(self.body(sub))
        self.assertEqual(r.status, 200, r.text)
        out = r.json()
        claimed = {**sub["source"], "verified": False}  # HTTP の本文の source は自己申告（§9.14）
        self.assertEqual((out["state"], out["source"]), ("FROZEN", claimed))
        self.assertEqual(out["contract"]["runner"], "fake")
        store, commit = self.app.ctx.evidence, out["git_commit"]
        self.assertEqual(store.read(commit, "submission_source.json"), canonical.dumps(claimed))
        self.assertEqual(store.read(commit, "code/pkg/impl.py").decode("utf-8"), SPLIT_CODE["pkg/impl.py"])
        self.assertEqual(store.read(commit, "tests/tests/unit/test_borrow.py").decode("utf-8"),
                         SPLIT_TESTS["tests/unit/test_borrow.py"])
        with self.assertRaises(Exception):  # README などの skipped は凍結しない
            store.read(commit, "code/README.md")
        # 凍結版から作る対応表も、定義のあるファイルまでたどる
        m = self.student.get(f"/attempts/{self.aid}/matrix").json()
        self.assertEqual(m["summary"]["linked"], 6, m)
        again = self.student.post(f"/attempts/{self.aid}/freeze", json_body=self.body(sub), headers=self.h("f1", 1))
        self.assertEqual(again.json()["git_commit"], commit)  # 再送は同じ版

    def test_github_submission_is_frozen_with_commit_sha(self):
        sub = intake.from_github("https://github.com/alice/lib", "v1.0",
                                 fetch=github_fetch(project_zip(f"lib-{SHA}/")))
        r = self.freeze_http(self.body(sub))
        self.assertEqual(r.status, 200, r.text)
        saved = json.loads(self.app.ctx.evidence.read(r.json()["git_commit"], "submission_source.json"))
        self.assertEqual((saved["kind"], saved["repo"], saved["ref"], saved["commit_sha"]),
                         ("github", "alice/lib", "v1.0", SHA))

    def test_without_source_nothing_changes(self):
        code = {"library_submission.py": "def borrow():\n    pass\n"}
        tests = {"test_a.py": "def test_a():\n    pass\n"}
        r = self.freeze_http({"spec": dev_spec(1), "code_files": code, "test_files": tests})
        self.assertEqual(r.status, 200, r.text)
        self.assertNotIn("source", r.json())
        paths = sorted(self.app.ctx.evidence._git("ls-tree", "-r", "--name-only", r.json()["git_commit"])
                       .decode("utf-8").split())
        self.assertEqual(paths, ["code/library_submission.py", "spec.json", "tests/test_a.py"])
        # 冪等の照合に使う本文も従来の形のまま
        self.assertEqual(service._freeze_body(dev_spec(1), code, tests, None),
                         {"spec": dev_spec(1), "code_files": code, "test_files": tests})

    def test_bad_source_is_422(self):
        sub = intake.from_zip(project_zip())
        self.draft()
        self.assertEqual(self.decide().status, 201)
        for bad in ([1], "zip", {"x": 0.5}):
            body = {**self.body(sub), "source": bad}
            r = self.student.post(f"/attempts/{self.aid}/freeze", json_body=body, headers=self.h("fb", 1))
            self.assertEqual(r.status, 422, (bad, r.text))
        self.assertEqual(self.rows("SELECT * FROM snapshots WHERE phase='P1'"), [])


class FreezeP2WithSourceTest(P2Flow):
    def test_p2_commit_keeps_source(self):
        self.revising()
        self.predict()
        code = {**SPLIT_CODE, "library_submission.py": P2_CODE}
        source = {"kind": "zip", "sha256": "0" * 64}
        final, _ = service.freeze_p2(
            self.conn, self.aid, actor_id=self.uid, request_id="f2", expected_revision=4, spec_json=dev_spec(2),
            code_files=code, test_files=SPLIT_TESTS, store=self.app.ctx.evidence, contract_run=self.contract,
            runner="fake", source=source,
        )
        trusted = {**source, "verified": True}  # サーバーが取り込んだもの
        self.assertEqual(final["source"], trusted)
        store, commit = self.app.ctx.evidence, final["git_commit"]
        self.assertEqual(json.loads(store.read(commit, "submission_source.json")), trusted)
        self.assertEqual(store.read(commit, "code/pkg/query.py").decode("utf-8"), SPLIT_CODE["pkg/query.py"])


if __name__ == "__main__":
    unittest.main()
