"""契約実行のサービス contract_run（interfaces §9.6）。

fake の実行器で、DB への記録・冪等・infra_error の作り直し・取引の扱い・入力の検査を確かめる。
podman とイメージがあれば、参照実装の P1 snapshot に p1_contract を走らせ、期待値（採点 22/22・
前提検証 8/8）と一致することを確かめる。

参照実装は学生コードとして扱い、ホストでは import も exec もしない（バイト列を証拠 Git に入れるだけ）。
ExamVersion は L1 のデモと同じ手順（固定 commit の資産一覧から作り、教授が manifest.approve で承認）で作る。
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "src"))

from n1.api.demo import DEFAULT_MATERIALS_COMMIT, DemoMaterials  # noqa: E402
from n1.contracts import InvalidRequest, NotFound, StateConflict  # noqa: E402
from n1.core import db, manifest  # noqa: E402
from n1.core.evidence import EvidenceStore  # noqa: E402
from n1.runner import service, supervisor  # noqa: E402
from n1.runner.fake import FakeRunner  # noqa: E402

REPO = supervisor.REPO_ROOT
REF = REPO / "materials" / "reference"
LID = "L-2026.12.22-2"


def image_id():
    """supervisor.IMAGE の Image ID（sha256:...）。podman かイメージがなければ None。"""
    try:
        proc = subprocess.run(["podman", "image", "inspect", "--format", "{{.Id}}", supervisor.IMAGE],
                              capture_output=True, text=True)
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    return "sha256:" + proc.stdout.strip().removeprefix("sha256:")


IMAGE_ID = image_id()


def submission(version):
    # 学生コードとして扱うのでバイト列で読むだけ
    return {"library_submission.py": (REF / version / "library_submission.py").read_bytes()}


def _cut(src, start, end):
    """src の start の行から end の行の手前までを切り出す（どちらも行の先頭の文字列）。"""
    i = src.index("\n" + start) + 1
    j = src.index("\n" + end, i) + 1
    return src[i:j], src[:i] + src[j:]


def split_reference(version):
    """参照実装を、サブフォルダとパッケージに分けた提出に組み替える（§9.8 の実行の試験用）。

    文字列として切り貼りするだけで、ホストでは import も exec もしない。分け方は次のとおり。
      domain/model.py          BookCopy・Borrower・Loan（__init__.py のない名前空間パッケージ）
      pkg/__init__.py          from .policies import ...（通常のパッケージ。相対 import）
      pkg/policies.py          LoanPolicy・FeePolicy
      pkg/sub/__init__.py      空
      pkg/sub/register.py      LoanRegister（from domain.model import Loan）
      helpers.py               _check_id・_check_date・_check_period（最上位のモジュール）
      library_submission.py    残り。import helpers、from pkg.sub.register import ... などで組み立てる
    """
    src = (REF / version / "library_submission.py").read_text(encoding="utf-8")
    head_end = src.index("\n)\n", src.index("from library_contract import")) + 3
    head = src[src.index("from __future__"):head_end]
    model, src = _cut(src, "@dataclass(frozen=True)\nclass BookCopy", "class LoanPolicy")
    policies, src = _cut(src, "class LoanPolicy", "class LoanRegister")
    register, src = _cut(src, "class LoanRegister", "class LibraryService")
    checks, src = _cut(src, "def _check_id", "def init_library")
    imports = ("import helpers\n"
               "from domain.model import BookCopy, Borrower, Loan\n"
               "from pkg import FeePolicy, LoanPolicy\n"
               "from pkg.sub.register import LoanRegister\n"
               "from helpers import _check_date, _check_id, _check_period\n")
    main = src[:head_end] + "\n" + imports + src[head_end:]
    assert "class LoanRegister" not in main and "def _check_id" not in main and "class BookCopy" not in main
    assert "import helpers\n" in main
    return {
        "library_submission.py": main.encode(),
        "helpers.py": (head + "\n\n" + checks).encode(),
        "domain/model.py": (head + "\n\n" + model).encode(),
        "pkg/__init__.py": b"from .policies import FeePolicy, LoanPolicy\n",
        "pkg/policies.py": (head + "\nfrom domain.model import BookCopy\n\n\n" + policies).encode(),
        "pkg/sub/__init__.py": b"",
        "pkg/sub/register.py": (head + "\nfrom domain.model import Loan\n\n\n" + register).encode(),
    }


class ServiceTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.materials = DemoMaterials(REPO, DEFAULT_MATERIALS_COMMIT)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)
        self.conn = db.connect(tmp / "n1.sqlite3")
        self.addCleanup(self.conn.close)
        self.store = EvidenceStore(tmp / "evidence.git")
        self._seed_people()

    def _seed_people(self):
        c = self.conn
        c.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('p1','教授','professor','demo')")
        c.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('s1','学生1','student','demo')")
        c.execute("INSERT INTO courses(course_id, title, class_size_frozen) VALUES ('c1','C',1)")
        c.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','p1','professor')")
        c.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','s1','student')")

    def make_exam(self, *, approved=True, card="C2", ev_id="ev1"):
        runner = {"image_digest": IMAGE_ID or "sha256:" + "0" * 64, "limits_id": LID,
                  "scorer_commit": DEFAULT_MATERIALS_COMMIT}
        man = dict(self.materials.manifest, runner=runner)
        manifest.register(self.conn, exam_version_id=ev_id, course_id="c1", manifest=man, selected_card=card)
        if approved:
            manifest.approve(self.conn, ev_id, "p1", resolver=self.materials.resolver)
        return ev_id

    def make_attempt(self, ev_id="ev1", attempt_id="a1"):
        self.conn.execute(
            "INSERT INTO attempts(attempt_id, course_id, exam_version_id, student_id, state, revision)"
            " VALUES (?,?,?,?,?,0)", (attempt_id, "c1", ev_id, "s1", "AUTHORING"))
        return attempt_id

    def make_snapshot(self, attempt_id, phase, files, snapshot_id=None):
        tree = self.store.put_tree(files)
        commit = self.store.make_commit(tree, None, "%s %s" % (attempt_id, phase))
        snapshot_id = snapshot_id or "snap-%s-%s" % (attempt_id, phase)
        self.conn.execute("INSERT INTO snapshots(snapshot_id, attempt_id, phase, code_sha, git_ref) VALUES (?,?,?,?,?)",
                          (snapshot_id, attempt_id, phase, tree, commit))
        return snapshot_id

    def setup_p1(self, **exam_kw):
        ev = self.make_exam(**exam_kw)
        a = self.make_attempt(ev)
        s = self.make_snapshot(a, "P1", submission("p1"))
        return a, s

    def run_rows(self, snapshot_id):
        return self.conn.execute("SELECT * FROM runs WHERE snapshot_id=? ORDER BY rowid", (snapshot_id,)).fetchall()


class FakeServiceTest(ServiceTestBase):
    def test_p1_contract_records_run_and_cases(self):
        a, s = self.setup_p1()
        runner = FakeRunner()
        rec = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p1_contract", runner=runner,
                                   store=self.store)
        self.assertEqual(rec.status, "ok")
        self.assertEqual(rec.runner, "fake")
        self.assertEqual((rec.purpose, rec.phase, rec.attempt_id, rec.snapshot_id), ("p1_contract", "P1", a, s))
        self.assertEqual(rec.exam_version_id, "ev1")
        self.assertEqual(rec.limits_id, LID)
        self.assertEqual(rec.image_digest, "fake")
        self.assertEqual(rec.scorer_commit, DEFAULT_MATERIALS_COMMIT)
        self.assertRegex(rec.contract_tests_sha or "", r"^[0-9a-f]{64}$")
        self.assertEqual(len(rec.cases), 30)
        sc = service.run_score(rec)
        self.assertEqual((sc.purpose, sc.run_id), ("p1_contract", rec.run_id))
        self.assertEqual((sc.scored_pass, sc.scored_total, sc.precondition_pass, sc.precondition_total),
                         (22, 22, 8, 8))
        self.assertEqual(rec.result["summary"], {"total": 30, "pass": 30, "fail": 0, "invalid": 0})
        self.assertEqual(rec.result["code_files"], ["library_submission.py"])
        self.assertIsNone(rec.result["base_snapshot_id"])
        self.assertEqual(rec.code_sha, self.conn.execute("SELECT code_sha FROM snapshots WHERE snapshot_id=?",
                                                         (s,)).fetchone()[0])
        # DB の行そのものにも runner=fake と attempt_id が入っている
        rows = self.run_rows(s)
        self.assertEqual(len(rows), 1)
        self.assertEqual(json.loads(rows[0]["result_json"])["runner"], "fake")
        self.assertEqual(rows[0]["attempt_id"], a)
        n = self.conn.execute("SELECT count(*) FROM run_cases WHERE run_id=?", (rec.run_id,)).fetchone()[0]
        self.assertEqual(n, 30)
        # 実行器には契約ケースの台本だけが渡り、コードは証拠 Git の tree から読んだもの
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(runner.calls[0][2], ["library_submission.py"])

    def test_idempotent_when_ok_exists(self):
        a, s = self.setup_p1()
        runner = FakeRunner()
        first = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p1_contract", runner=runner,
                                     store=self.store)
        second = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p1_contract", runner=runner,
                                      store=self.store)
        self.assertEqual(first.run_id, second.run_id)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(len(self.run_rows(s)), 1)

    def test_infra_error_is_redone(self):
        a, s = self.setup_p1()
        bad = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p1_contract",
                                   runner=FakeRunner(status="infra_error"), store=self.store)
        self.assertEqual(bad.status, "infra_error")
        self.assertEqual(bad.infra_reason, "fake: infra_error")
        self.assertIsNone(bad.result["scoring"])
        self.assertIsNone(service.run_score(bad))
        self.assertEqual(service.contract_scores(self.conn, a), {})
        good = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p1_contract",
                                    runner=FakeRunner(), store=self.store)
        self.assertNotEqual(bad.run_id, good.run_id)
        self.assertEqual(good.status, "ok")
        self.assertEqual(good.result["retry_of"], bad.run_id)
        self.assertEqual([r["status"] for r in self.run_rows(s)], ["infra_error", "ok"])
        self.assertEqual(service.latest_run(self.conn, s, "p1_contract").run_id, good.run_id)

    def test_fail_verdicts_are_recorded(self):
        a, s = self.setup_p1()
        rec = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p1_contract",
                                   runner=FakeRunner(verdicts={"P1-BRW-01": "fail"}), store=self.store)
        self.assertEqual(rec.status, "ok")
        by_id = {c.case_id: c for c in rec.cases}
        self.assertEqual(by_id["P1-BRW-01"].verdict, "fail")
        self.assertEqual(rec.result["summary"]["fail"], 1)

    def test_refuses_inside_transaction(self):
        a, s = self.setup_p1()
        self.conn.execute("BEGIN")
        try:
            with self.assertRaises(RuntimeError):
                service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p1_contract",
                                     runner=FakeRunner(), store=self.store)
        finally:
            self.conn.execute("ROLLBACK")

    def test_unapproved_exam_version(self):
        a, s = self.setup_p1(approved=False)
        with self.assertRaises(StateConflict):
            service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p1_contract",
                                 runner=FakeRunner(), store=self.store)
        self.assertEqual(self.run_rows(s), [])

    def test_rejects_bad_inputs(self):
        a, s = self.setup_p1()
        with self.assertRaises(InvalidRequest):
            service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation", runner="fake",
                                 store=self.store)
        with self.assertRaises(InvalidRequest):
            service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="nope", runner="fake",
                                 store=self.store)
        with self.assertRaises(NotFound):
            service.contract_run(self.conn, attempt_id="other", snapshot_id=s, purpose="p1_contract",
                                 runner="fake", store=self.store)
        d0 = self.make_snapshot(a, "DRAFT0", submission("p1"))
        with self.assertRaises(InvalidRequest):
            service.contract_run(self.conn, attempt_id=a, snapshot_id=d0, purpose="p1_contract", runner="fake",
                                 store=self.store)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM runs").fetchone()[0], 0)

    def test_p2_purposes_use_selected_card_suite(self):
        ev = self.make_exam(card="C2")
        a = self.make_attempt(ev)
        s = self.make_snapshot(a, "P2", submission("c2"))
        full = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p2_contract", runner="fake",
                                    store=self.store)
        f2p = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="f2p", runner="fake",
                                   store=self.store)
        p2p = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p2p", runner="fake",
                                   store=self.store)
        self.assertEqual(full.result["suite"], "c2")
        self.assertEqual(full.phase, "P2")
        self.assertEqual((len(full.cases), len(f2p.cases), len(p2p.cases)), (8, 3, 5))
        self.assertEqual(sorted(c.case_id for c in full.cases), sorted(c.case_id for c in f2p.cases + p2p.cases))
        self.assertEqual(len({full.run_id, f2p.run_id, p2p.run_id}), 3)

    def test_default_runner_follows_configure(self):
        a, s = self.setup_p1()
        before = service.current_mode()
        self.addCleanup(service.configure, before)
        service.configure("fake")
        rec = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p1_contract", store=self.store)
        self.assertEqual(rec.runner, "fake")
        with self.assertRaises(ValueError):
            service.configure("docker")

    def test_store_defaults_to_evidence_git_next_to_db(self):
        a, s = self.setup_p1()
        rec = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p1_contract", runner="fake")
        self.assertEqual(rec.status, "ok")

    def test_code_tree_skips_files_worker_cannot_take(self):
        """サブフォルダの .py は相対パスのまま渡し、import できない名前と .py 以外は渡さない（§9.8）。"""
        files = dict(submission("p1"))
        files["library_contract.py"] = b"# forged\n"
        files["pkg/helper.py"] = b"x = 1\n"
        files["pkg/__init__.py"] = b""
        files["ns/deep/mod.py"] = b"y = 2\n"
        files["notes.txt"] = b"hi\n"
        files["pkg/data.json"] = b"{}\n"
        files["bad-name/x.py"] = b"z = 3\n"
        files["1pkg/x.py"] = b"z = 4\n"
        tree = self.store.put_tree(files)
        code, skipped = service.read_code_tree(self.store, tree)
        self.assertEqual(sorted(code), ["library_submission.py", "ns/deep/mod.py", "pkg/__init__.py",
                                        "pkg/helper.py"])
        self.assertEqual(code["ns/deep/mod.py"], b"y = 2\n")
        self.assertEqual(sorted(skipped), ["1pkg/x.py", "bad-name/x.py", "library_contract.py", "notes.txt",
                                           "pkg/data.json"])

    def test_code_tree_path_rule_matches_worker(self):
        """read_code_tree が渡すパスの規則は、worker のハーネス（main.py の FILE_RE）と同じ。"""
        src = (REPO / "runner" / "harness" / "main.py").read_text(encoding="utf-8")
        self.assertIn("FILE_RE = re.compile(r\"%s\")" % service._CODE_FILE.pattern, src)
        ok = ["a.py", "_x.py", "pkg/__init__.py", "a/b/c/d/e/f/g/h/i.py"]
        bad = ["/a.py", "../a.py", "a/../b.py", "a//b.py", "a/b", "a-b.py", "a/.b.py", "a/b/c/d/e/f/g/h/i/j.py",
               "a\\b.py", "a.b.py"]
        for p in ok:
            self.assertRegex(p, service._CODE_FILE)
        for p in bad:
            self.assertIsNone(service._CODE_FILE.match(p), p)

    def test_fake_runner_gets_subfolder_files(self):
        ev = self.make_exam()
        a = self.make_attempt(ev)
        files = dict(split_reference("p1"))
        s = self.make_snapshot(a, "P1", files)
        runner = FakeRunner()
        rec = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p1_contract", runner=runner,
                                   store=self.store)
        self.assertEqual(rec.status, "ok")
        self.assertEqual(rec.result["code_files"], sorted(files))
        self.assertEqual(runner.calls[0][2], sorted(files))

    def test_runs_rows_are_append_only(self):
        a, s = self.setup_p1()
        rec = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p1_contract", runner="fake",
                                   store=self.store)
        with self.assertRaises(Exception):
            self.conn.execute("UPDATE runs SET status='infra_error' WHERE run_id=?", (rec.run_id,))


class FakeScoreTest(ServiceTestBase):
    """L5 向けの点の読み出し。分母はマニフェストの索引から決める。"""

    def test_p1_denominator_excludes_preconditions(self):
        a, s = self.setup_p1()
        rec = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p1_contract",
                                   runner=FakeRunner(verdicts={"P1-BRW-01": "fail", "P1-PRE-01": "fail"}),
                                   store=self.store)
        sc = service.run_score(rec)
        self.assertEqual(sc.scored_total, 22)
        self.assertEqual(sc.precondition_total, 8)
        pre = set(rec.result["scoring"]["precondition_ids"])
        self.assertEqual(sc.scored_pass, 22 - (0 if "P1-BRW-01" in pre else 1))
        self.assertEqual(sc.precondition_pass, 8 - sum(1 for c in ("P1-BRW-01", "P1-PRE-01") if c in pre))
        self.assertEqual(service.contract_scores(self.conn, a),
                         {"p1_contract": {"passed": sc.scored_pass, "denominator": 22}, "p1_run_id": rec.run_id})

    def test_p2_scores_from_p2_contract_groups(self):
        ev = self.make_exam(card="C2")
        a = self.make_attempt(ev)
        p1 = self.make_snapshot(a, "P1", submission("p1"))
        p2 = self.make_snapshot(a, "P2", submission("c2"))
        r1 = service.contract_run(self.conn, attempt_id=a, snapshot_id=p1, purpose="p1_contract", runner="fake",
                                  store=self.store)
        f2p_ids = [c.case_id for c in service.contract_run(
            self.conn, attempt_id=a, snapshot_id=p2, purpose="f2p", runner="fake", store=self.store).cases]
        whole = service.contract_run(self.conn, attempt_id=a, snapshot_id=p2, purpose="p2_contract",
                                     runner=FakeRunner(verdicts={f2p_ids[0]: "invalid"}), store=self.store)
        sc = service.run_score(whole)
        self.assertEqual((sc.scored_total, sc.scored_pass), (8, 7))
        self.assertEqual(dict(sc.groups), {"F2P": {"total": 3, "pass": 2}, "P2P": {"total": 5, "pass": 5}})
        got = service.contract_scores(self.conn, a)
        self.assertEqual(got, {
            "p1_contract": {"passed": 22, "denominator": 22}, "p1_run_id": r1.run_id,
            "f2p": {"passed": 2, "denominator": 3}, "f2p_run_id": whole.run_id,
            "p2p": {"passed": 5, "denominator": 5}, "p2p_run_id": whole.run_id,
            "p2_run_id": whole.run_id,
        })

    def test_p2_scores_fall_back_to_separate_runs(self):
        ev = self.make_exam(card="C2")
        a = self.make_attempt(ev)
        p2 = self.make_snapshot(a, "P2", submission("c2"))
        f2p = service.contract_run(self.conn, attempt_id=a, snapshot_id=p2, purpose="f2p", runner="fake",
                                   store=self.store)
        p2p = service.contract_run(self.conn, attempt_id=a, snapshot_id=p2, purpose="p2p",
                                   runner=FakeRunner(default="fail"), store=self.store)
        self.assertEqual(service.contract_scores(self.conn, a), {
            "f2p": {"passed": 3, "denominator": 3}, "f2p_run_id": f2p.run_id,
            "p2p": {"passed": 0, "denominator": 5}, "p2p_run_id": p2p.run_id,
        })

    def test_mutation_run_has_no_score(self):
        ev = self.make_exam(card="C2")
        a = self.make_attempt(ev)
        p2 = self.make_snapshot(a, "P2", submission("c2"))
        rec = service.contract_run(self.conn, attempt_id=a, snapshot_id=p2, purpose="mutation", runner="fake",
                                   code_files=submission("c2"), store=self.store)
        self.assertIsNone(service.run_score(rec))
        self.assertEqual(service.contract_scores(self.conn, a), {})


def mutation_template(tid, version="v2"):
    from n1.mutation import directory_reader, load_template
    materials = REPO / "materials"
    doc = json.loads((materials / "mutation" / "templates" / ("%s.%s.json" % (tid, version))).read_text(encoding="utf-8"))
    return load_template(doc, directory_reader(materials))


def template_scripts(t):
    return [t.cases[r].script for r in ("yes", "no", "witness")]


class FakeMutationTest(ServiceTestBase):
    def setup_p2(self, version="c2"):
        ev = self.make_exam(card="C2")
        a = self.make_attempt(ev)
        return a, self.make_snapshot(a, "P2", submission(version))

    def test_code_files_required_only_for_mutation(self):
        a, s = self.setup_p2()
        with self.assertRaises(InvalidRequest):
            service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation", runner="fake",
                                 store=self.store)
        for purpose in ("p1_contract", "p2_contract", "f2p", "p2p"):
            with self.subTest(purpose=purpose), self.assertRaises(InvalidRequest):
                service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose=purpose, runner="fake",
                                     code_files=submission("c2"), store=self.store)
        for bad in ({}, {"library_submission.py": "text"}, {"notes.txt": b"x"}, {"../x.py": b"x"}):
            with self.subTest(code_files=bad), self.assertRaises(InvalidRequest):
                service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation", runner="fake",
                                     code_files=bad, store=self.store)
        self.assertEqual(self.run_rows(s), [])

    def test_mutation_records_given_code_and_base_snapshot(self):
        import hashlib
        a, s = self.setup_p2()
        mutant = {"library_submission.py": submission("c2")["library_submission.py"] + b"\n# mutant\n"}
        runner = FakeRunner()
        rec = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation", runner=runner,
                                   code_files=mutant, store=self.store)
        self.assertEqual(rec.status, "ok")
        self.assertEqual((rec.purpose, rec.phase, rec.snapshot_id), ("mutation", "P2", s))
        self.assertEqual(rec.result["suite"], "mutation")
        self.assertEqual(len(rec.cases), 18)
        self.assertTrue(all(c.verdict is None for c in rec.cases))
        self.assertIsNone(rec.result["summary"])
        self.assertIsNone(rec.result["scoring"])
        self.assertEqual(rec.result["base_snapshot_id"], s)
        self.assertEqual(rec.result["code_sha256"],
                         {"library_submission.py": hashlib.sha256(mutant["library_submission.py"]).hexdigest()})
        snap_sha = self.conn.execute("SELECT code_sha FROM snapshots WHERE snapshot_id=?", (s,)).fetchone()[0]
        self.assertNotEqual(rec.code_sha, snap_sha)
        self.assertEqual(rec.code_sha, self.store.put_tree(mutant))
        # 実行器に渡ったのは渡したコード（snapshot の tree ではない）
        self.assertEqual(runner.calls[0][2], ["library_submission.py"])
        # run_cases の verdict は NULL
        nulls = self.conn.execute("SELECT count(*) FROM run_cases WHERE run_id=? AND verdict IS NULL",
                                  (rec.run_id,)).fetchone()[0]
        self.assertEqual(nulls, 18)

        # 同じコードは同じ Run、別のコードは別の Run
        again = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation", runner=runner,
                                     code_files=dict(mutant), store=self.store)
        self.assertEqual(again.run_id, rec.run_id)
        orig = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation", runner=runner,
                                    code_files=submission("c2"), store=self.store)
        self.assertNotEqual(orig.run_id, rec.run_id)
        self.assertEqual(orig.code_sha, snap_sha)
        self.assertEqual(len(runner.calls), 2)
        self.assertEqual(service.latest_run(self.conn, s, "mutation", code_sha=rec.code_sha).run_id, rec.run_id)
        self.assertEqual(service.latest_run(self.conn, s, "mutation", code_sha=orig.code_sha).run_id, orig.run_id)
        # mutation の Run は契約の冪等に混ざらない
        p2c = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p2_contract", runner=runner,
                                   store=self.store)
        self.assertNotIn(p2c.run_id, (rec.run_id, orig.run_id))

    def test_mutation_infra_error_is_redone_per_code(self):
        a, s = self.setup_p2()
        bad = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation",
                                   runner=FakeRunner(status="infra_error"), code_files=submission("c2"),
                                   store=self.store)
        other = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation", runner="fake",
                                     code_files={"library_submission.py": b"x = 1\n"}, store=self.store)
        self.assertIsNone(other.result["retry_of"])
        good = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation", runner="fake",
                                    code_files=submission("c2"), store=self.store)
        self.assertEqual(good.result["retry_of"], bad.run_id)

    def test_mutation_runner_matches_run_cases_shape(self):
        from n1.runner import RunMeta
        a, s = self.setup_p2()
        t = mutation_template("MUT-C2-A2-01")
        scripts = template_scripts(t)
        runner = FakeRunner()
        run = service.mutation_runner(self.conn, attempt_id=a, snapshot_id=s, runner=runner, store=self.store)
        res = run(code_files=submission("c2"), case_scripts=scripts, limits_id=LID, run_meta=RunMeta("ignored"))
        self.assertEqual(res.status, "ok")
        self.assertEqual([c.case_id for c in res.cases], [sc["case_id"] for sc in scripts])
        self.assertNotEqual(res.run_id, "ignored")
        rec = service.get_run(self.conn, res.run_id)
        self.assertEqual((rec.purpose, rec.result["base_snapshot_id"]), ("mutation", s))
        # 実行するのは渡した台本のケースだけ（索引の 18 件全部ではない）
        wanted = [sc["case_id"] for sc in scripts]
        self.assertEqual(sorted(c.case_id for c in rec.cases), sorted(wanted))
        self.assertEqual(sorted(runner.calls[0][1]), sorted(wanted))
        # 同じ台本の再送は同じ Run（コンテナは 1 回）
        again = run(code_files=submission("c2"), case_scripts=list(reversed(scripts)), limits_id=LID)
        self.assertEqual(again.run_id, res.run_id)
        self.assertEqual(len(runner.calls), 1)
        # 別のテンプレート（別のケースの集合）は、同じコードでも別の Run で、そのケースだけを実行する
        t2 = mutation_template("MUT-SH-A1-01")
        scripts2 = template_scripts(t2)
        res2 = run(code_files=submission("c2"), case_scripts=scripts2, limits_id=LID)
        self.assertNotEqual(res2.run_id, res.run_id)
        self.assertEqual(len(runner.calls), 2)
        self.assertEqual(sorted(runner.calls[1][1]), sorted(sc["case_id"] for sc in scripts2))

    def test_mutation_runner_parallel_from_threads(self):
        import threading
        from n1.mutation import build_quiz_pair
        a, s = self.setup_p2()
        t = mutation_template("MUT-C2-A2-01")
        scripts = template_scripts(t)
        run = service.mutation_runner(self.conn, attempt_id=a, snapshot_id=s, runner="fake", store=self.store)
        box = {}

        def one(name, files):
            try:
                box[name] = run(code_files=files, case_scripts=scripts, limits_id=LID)
            except BaseException as exc:  # noqa: BLE001
                box[name] = exc

        jobs = [("orig", submission("c2")), ("mut", {"library_submission.py": b"x = 1\n"}),
                ("orig2", submission("c2"))]
        threads = [threading.Thread(target=one, args=j) for j in jobs]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        for name, _ in jobs:
            self.assertNotIsInstance(box[name], BaseException, box[name])
        self.assertEqual(box["orig"].run_id, box["orig2"].run_id)
        self.assertNotEqual(box["orig"].run_id, box["mut"].run_id)
        self.assertEqual(len(self.run_rows(s)), 2)
        # L4 の build_quiz_pair にそのまま渡せる（型の食い違いや台本の不一致にならない）
        try:
            out = build_quiz_pair(submission("c2"), t, runner=run, limits_id=LID)
        except Exception as exc:  # noqa: BLE001
            out = exc
        self.assertNotIsInstance(out, (TypeError, InvalidRequest))

    def test_fake_observations_follow_l0_expected(self):
        """fake の変異の Run は L0 の期待値どおりの観測を返す（原版は steps、変異版は x_mutant_steps）。"""
        from n1.runner import compare
        a, s = self.setup_p2()
        orig = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation", runner="fake",
                                    code_files=submission("c2"), store=self.store, code_role="original")
        mutant = {"library_submission.py": submission("c2")["library_submission.py"] + b"\n# mutant\n"}
        mut = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation", runner="fake",
                                   code_files=mutant, store=self.store, code_role="mutant")
        self.assertEqual((orig.runner, mut.runner), ("fake", "fake"))
        self.assertEqual((orig.result["code_role"], mut.result["code_role"]), ("original", "mutant"))
        expected_dir = REPO / "materials" / "expected" / "cases" / "mutation"
        differs = 0
        for rec, key in ((orig, "steps"), (mut, "x_mutant_steps")):
            res = rec.to_run_result([c.case_id for c in rec.cases])
            self.assertEqual(len(res.cases), 18)
            for cr in res.cases:
                with self.subTest(role=key, case=cr.case_id):
                    exp = json.loads((expected_dir / ("%s.expected.json" % cr.case_id)).read_text(encoding="utf-8"))
                    self.assertEqual(cr.outcome, "completed")
                    steps = exp.get(key, exp["steps"])
                    self.assertEqual(len(cr.steps), len(steps))
                    self.assertEqual(compare({"case_id": cr.case_id, "steps": steps}, cr).verdict, "pass")
                    if key == "x_mutant_steps" and exp.get(key) is not None and exp[key] != exp["steps"]:
                        differs += 1
                        self.assertEqual(compare(exp, cr).verdict, "fail")
        self.assertGreater(differs, 0)

    def test_mutation_case_ids_run_only_given_cases(self):
        """case_ids を渡すと、そのケースだけを索引の順で実行する。冪等のキーはケースの集合も含む。"""
        a, s = self.setup_p2()
        index = json.loads((REPO / "materials" / "cases" / "index.json").read_text(encoding="utf-8"))
        all_ids = [e["case_id"] for e in index["suites"]["mutation"]]
        pick = [all_ids[5], all_ids[1], all_ids[3]]
        runner = FakeRunner()
        rec = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation", runner=runner,
                                   code_files=submission("c2"), store=self.store, case_ids=pick)
        in_order = [c for c in all_ids if c in pick]
        self.assertEqual(runner.calls[0][1], in_order)
        self.assertEqual([c.case_id for c in rec.cases], in_order)
        self.assertEqual(rec.result["case_ids"], in_order)
        self.assertIsNotNone(rec.result["case_set_sha256"])
        # 順序・重複が違っても同じ集合なら同じ Run
        same = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation", runner=runner,
                                    code_files=submission("c2"), store=self.store, case_ids=in_order + [pick[0]])
        self.assertEqual(same.run_id, rec.run_id)
        self.assertEqual(len(runner.calls), 1)
        # 別の集合と全件は別の Run
        other = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation", runner=runner,
                                     code_files=submission("c2"), store=self.store, case_ids=pick[:2])
        full = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation", runner=runner,
                                    code_files=submission("c2"), store=self.store)
        self.assertEqual(len({rec.run_id, other.run_id, full.run_id}), 3)
        self.assertEqual(runner.calls[1][1], [c for c in all_ids if c in pick[:2]])
        self.assertEqual(runner.calls[2][1], all_ids)
        self.assertIsNone(full.result["case_set_sha256"])
        # 全件の再送は全件の Run を返す（絞った Run と取り違えない）
        full2 = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation", runner=runner,
                                     code_files=submission("c2"), store=self.store)
        self.assertEqual(full2.run_id, full.run_id)
        self.assertEqual(len(runner.calls), 3)

    def test_mutation_case_ids_infra_error_is_redone_per_case_set(self):
        a, s = self.setup_p2()
        all_ids = [e["case_id"] for e in json.loads(
            (REPO / "materials" / "cases" / "index.json").read_text(encoding="utf-8"))["suites"]["mutation"]]
        bad = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation",
                                   runner=FakeRunner(status="infra_error"), code_files=submission("c2"),
                                   store=self.store, case_ids=all_ids[:3])
        other = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation", runner="fake",
                                     code_files=submission("c2"), store=self.store, case_ids=all_ids[3:6])
        self.assertIsNone(other.result["retry_of"])
        good = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation", runner="fake",
                                    code_files=submission("c2"), store=self.store, case_ids=all_ids[:3])
        self.assertEqual(good.result["retry_of"], bad.run_id)

    def test_mutation_case_ids_are_checked_before_running(self):
        a, s = self.setup_p2()
        runner = FakeRunner()
        for bad in ([], ["NOT-IN-INDEX"], "MUT-C2-A2-01-yes", [1], [""], {"a": 1}):
            with self.subTest(case_ids=bad), self.assertRaises(InvalidRequest):
                service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation", runner=runner,
                                     code_files=submission("c2"), store=self.store, case_ids=bad)
        p1_id = json.loads((REPO / "materials" / "cases" / "index.json").read_text(
            encoding="utf-8"))["suites"]["p1_contract"][0]["case_id"]
        with self.assertRaises(InvalidRequest):  # 索引の別のスイートのケースも断る
            service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation", runner=runner,
                                 code_files=submission("c2"), store=self.store, case_ids=[p1_id])
        for purpose in ("p1_contract", "p2_contract", "f2p", "p2p"):
            with self.subTest(purpose=purpose), self.assertRaises(InvalidRequest):
                service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose=purpose, runner=runner,
                                     store=self.store, case_ids=[p1_id])
        self.assertEqual(runner.calls, [])
        self.assertEqual(self.run_rows(s), [])

    def test_code_role_only_for_mutation(self):
        a, s = self.setup_p2()
        with self.assertRaises(InvalidRequest):
            service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p2_contract", runner="fake",
                                 store=self.store, code_role="original")
        with self.assertRaises(InvalidRequest):
            service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation", runner="fake",
                                 code_files=submission("c2"), store=self.store, code_role="other")
        self.assertEqual(self.run_rows(s), [])
        rec = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="mutation", runner="fake",
                                   code_files=submission("c2"), store=self.store)
        self.assertIsNone(rec.result["code_role"])
        # code_role が無ければ原版の観測（steps）を返す
        self.assertTrue(all(c.outcome == "completed" and c.observation["steps"] for c in rec.cases))

    def test_fake_build_quiz_pair_adopts_student_revision(self):
        """fake でも L4 の build_quiz_pair が学生版のペアを採用する（original_not_completed で止まらない）。"""
        from n1.mutation import QuizPair, build_quiz_pair
        a, s = self.setup_p2()
        t = mutation_template("MUT-C2-A2-01", "v3")
        runner = FakeRunner()
        run = service.mutation_runner(self.conn, attempt_id=a, snapshot_id=s, runner=runner, store=self.store)
        pair = build_quiz_pair(submission("c2"), t, runner=run, limits_id=LID)
        self.assertIsInstance(pair, QuizPair, pair)
        self.assertEqual((pair.source, pair.fallback_reason), ("student_revision", None))
        self.assertEqual(pair.image_digest, "fake")
        orig = service.get_run(self.conn, pair.original_run_id)
        mut = service.get_run(self.conn, pair.mutant_run_id)
        self.assertEqual((orig.result["code_role"], mut.result["code_role"]), ("original", "mutant"))
        self.assertEqual((orig.runner, mut.runner), ("fake", "fake"))
        self.assertEqual(len(runner.calls), 2)
        # 2 回目も同じ（決定的）。Run は作り直さない
        again = build_quiz_pair(submission("c2"), t, runner=run, limits_id=LID)
        self.assertEqual((again.original_run_id, again.mutant_run_id), (pair.original_run_id, pair.mutant_run_id))
        self.assertEqual(len(runner.calls), 2)

    def test_fake_reference_pair_is_built(self):
        """学生版が切り替わったときの参照ペアも fake で作れる（参照実装の原版を変異版と取り違えない）。"""
        from n1.mutation import QuizPair, build_reference_pair, directory_reader
        a, s = self.setup_p2("c1")
        t = mutation_template("MUT-C2-A2-01", "v3")
        run = service.mutation_runner(self.conn, attempt_id=a, snapshot_id=s, runner="fake", store=self.store)
        pair = build_reference_pair(t, directory_reader(REPO / "materials"), "ast_unmatched", runner=run,
                                    limits_id=LID)
        self.assertIsInstance(pair, QuizPair)
        self.assertEqual((pair.source, pair.fallback_reason), ("reference", "ast_unmatched"))

    def test_mutation_runner_rejects_mismatch(self):
        a, s = self.setup_p2()
        scripts = template_scripts(mutation_template("MUT-C2-A2-01"))
        run = service.mutation_runner(self.conn, attempt_id=a, snapshot_id=s, runner="fake", store=self.store)
        with self.assertRaises(InvalidRequest):
            run(code_files=submission("c2"), case_scripts=scripts, limits_id="L-other")
        forged = [dict(scripts[0], steps=[])] + scripts[1:]
        with self.assertRaises(InvalidRequest):
            run(code_files=submission("c2"), case_scripts=forged, limits_id=LID)
        with self.assertRaises(InvalidRequest):
            run(code_files=submission("c2"), case_scripts=[{"case_id": "P1-BRW-01"}], limits_id=LID)


@unittest.skipUnless(IMAGE_ID, "worker image not built")
class PodmanServiceTest(ServiceTestBase):
    def tearDown(self):
        # このテストが記録した Run のコンテナだけを見る（同じ機械で他のテストが動いていても誤検知しない）
        mine = [r[0] for r in self.conn.execute("SELECT run_id FROM runs")]
        out = subprocess.run(["podman", "ps", "-a", "--format", "{{.Names}}"],
                             capture_output=True, text=True).stdout.split()
        left = [n for n in out if any(n.startswith("n1-run-%s-" % rid) for rid in mine)]
        self.assertEqual(left, [], "container left behind")

    def acceptance_runner(self):
        """検収用の実行器（時間切れを再実行しない）。監督記録は "podman" 指定と同じく DB のディレクトリに置く。"""
        return service.PodmanRunner(service._data_dir_of(self.conn), retry_timeouts=False)

    def test_p1_contract_on_p1_reference(self):
        a, s = self.setup_p1()
        rec = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p1_contract",
                                   runner=self.acceptance_runner(), store=self.store)
        self.assertEqual(rec.status, "ok", rec.infra_reason)
        self.assertEqual(rec.runner, "podman")
        self.assertEqual(rec.image_digest, IMAGE_ID)
        self.assertEqual(rec.result["manifest_image_digest"], IMAGE_ID)
        sc = service.run_score(rec)
        bad = {c.case_id: (c.verdict, c.observation.get("diff")) for c in rec.cases if c.verdict != "pass"}
        print("\nSERVICE p1_contract on p1 (podman): scored %d/%d, precondition %d/%d, run_id=%s, mismatches=%s" % (
            sc.scored_pass, sc.scored_total, sc.precondition_pass, sc.precondition_total, rec.run_id,
            json.dumps(bad, ensure_ascii=False)))
        self.assertEqual((sc.scored_pass, sc.scored_total, sc.precondition_pass, sc.precondition_total),
                         (22, 22, 8, 8))
        self.assertEqual(service.contract_scores(self.conn, a),
                         {"p1_contract": {"passed": 22, "denominator": 22}, "p1_run_id": rec.run_id})
        self.assertEqual(len(rec.cases), 30)
        for c in rec.cases:
            with self.subTest(case=c.case_id):
                self.assertEqual((c.outcome, c.verdict), ("completed", "pass"), c.observation)
        # 2 回目は同じ行を返し、コンテナを動かさない
        again = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p1_contract",
                                     runner=self.acceptance_runner(), store=self.store)
        self.assertEqual(again.run_id, rec.run_id)

    def test_p1_contract_on_reference_split_into_packages(self):
        """サブフォルダ・パッケージ・名前空間パッケージに分けた参照実装でも、P1 契約は 22/22・8/8（§9.8）。"""
        ev = self.make_exam()
        a = self.make_attempt(ev)
        files = split_reference("p1")
        s = self.make_snapshot(a, "P1", files)
        rec = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p1_contract",
                                   runner=self.acceptance_runner(), store=self.store)
        self.assertEqual(rec.status, "ok", rec.infra_reason)
        self.assertEqual(rec.image_digest, IMAGE_ID)
        self.assertEqual(rec.result["code_files"], sorted(files))
        sc = service.run_score(rec)
        bad = {c.case_id: (c.verdict, c.observation.get("diff"), c.observation.get("steps"))
               for c in rec.cases if c.verdict != "pass"}
        print("\nSERVICE p1_contract on p1 split into packages (podman): scored %d/%d, precondition %d/%d, "
              "files=%s, mismatches=%s" % (sc.scored_pass, sc.scored_total, sc.precondition_pass,
                                           sc.precondition_total, sorted(files), json.dumps(bad, ensure_ascii=False)))
        self.assertEqual((sc.scored_pass, sc.scored_total, sc.precondition_pass, sc.precondition_total),
                         (22, 22, 8, 8))
        self.assertEqual(len(rec.cases), 30)

    def test_mutation_runner_with_build_quiz_pair(self):
        """参照実装を学生の P2 として、L4 の build_quiz_pair を mutation_runner で動かす。"""
        from n1.mutation import QuizPair, build_quiz_pair
        tids = ("MUT-C2-A2-01", "MUT-SH-A1-01")
        t0 = mutation_template(tids[0])
        base = t0.reference_pair["base_reference"].split("/")[1]
        ev = self.make_exam(card=base.upper() if base.startswith("c") else "C2")
        a = self.make_attempt(ev)
        s = self.make_snapshot(a, "P2", submission(base))
        run = service.mutation_runner(self.conn, attempt_id=a, snapshot_id=s, runner=self.acceptance_runner(),
                                      store=self.store)
        pairs = []
        for tid in tids:
            with self.subTest(template=tid):
                t = mutation_template(tid)
                if t.reference_pair["base_reference"].split("/")[1] != base:
                    continue
                pair = build_quiz_pair(submission(base), t, runner=run, limits_id=LID)
                self.assertIsInstance(pair, QuizPair, pair)
                self.assertEqual(pair.mutant_sha256, t.reference_pair["mutant_sha256"])
                self.assertEqual(pair.image_digest, IMAGE_ID)
                orig = service.get_run(self.conn, pair.original_run_id)
                mut = service.get_run(self.conn, pair.mutant_run_id)
                self.assertEqual((orig.purpose, mut.purpose), ("mutation", "mutation"))
                self.assertEqual((orig.result["base_snapshot_id"], mut.result["base_snapshot_id"]), (s, s))
                self.assertEqual(mut.result["code_sha256"]["library_submission.py"], pair.mutant_sha256)
                # 原版・変異版の Run は、このテンプレートの台本のケースだけを実行した
                wanted = sorted(sc["case_id"] for sc in template_scripts(t))
                self.assertEqual(sorted(c.case_id for c in orig.cases), wanted)
                self.assertEqual(sorted(c.case_id for c in mut.cases), wanted)
                pairs.append(pair)
        rows = self.run_rows(s)
        print("\nSERVICE mutation (podman): pairs=%s runs=%d" % (
            [(p.template_id, p.original_run_id, p.mutant_run_id) for p in pairs], len(rows)))
        # ケースの集合が違うので、原版の Run もテンプレートごとに別
        self.assertEqual(len({p.original_run_id for p in pairs}), len(pairs))
        self.assertEqual(len(rows), 2 * len(pairs))


if __name__ == "__main__":
    unittest.main()
