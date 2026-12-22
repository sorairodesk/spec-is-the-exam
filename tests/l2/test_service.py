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
        self.assertEqual(rec.result["summary"]["p1_contract"],
                         {"scored_pass": 22, "scored_total": 22, "precondition_pass": 8, "precondition_total": 8})
        self.assertEqual(rec.result["code_files"], ["library_submission.py"])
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
        self.assertIsNone(bad.result["summary"]["p1_contract"])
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
        files = dict(submission("p1"))
        files["library_contract.py"] = b"# forged\n"
        files["pkg/helper.py"] = b"x = 1\n"
        files["notes.txt"] = b"hi\n"
        tree = self.store.put_tree(files)
        code, skipped = service.read_code_tree(self.store, tree)
        self.assertEqual(sorted(code), ["library_submission.py"])
        self.assertEqual(sorted(skipped), ["library_contract.py", "notes.txt", "pkg/helper.py"])

    def test_runs_rows_are_append_only(self):
        a, s = self.setup_p1()
        rec = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p1_contract", runner="fake",
                                   store=self.store)
        with self.assertRaises(Exception):
            self.conn.execute("UPDATE runs SET status='infra_error' WHERE run_id=?", (rec.run_id,))


@unittest.skipUnless(IMAGE_ID, "worker image not built")
class PodmanServiceTest(ServiceTestBase):
    def tearDown(self):
        out = subprocess.run(["podman", "ps", "-a", "--filter", "name=n1-run-", "--format", "{{.Names}}"],
                             capture_output=True, text=True).stdout.strip()
        self.assertEqual(out, "", "container left behind")

    def test_p1_contract_on_p1_reference(self):
        a, s = self.setup_p1()
        rec = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p1_contract", runner="podman",
                                   store=self.store)
        self.assertEqual(rec.status, "ok", rec.infra_reason)
        self.assertEqual(rec.runner, "podman")
        self.assertEqual(rec.image_digest, IMAGE_ID)
        self.assertEqual(rec.result["manifest_image_digest"], IMAGE_ID)
        summary = rec.result["summary"]["p1_contract"]
        bad = {c.case_id: (c.verdict, c.observation.get("diff")) for c in rec.cases if c.verdict != "pass"}
        print("\nSERVICE p1_contract on p1 (podman): scored %d/%d, precondition %d/%d, run_id=%s, mismatches=%s" % (
            summary["scored_pass"], summary["scored_total"], summary["precondition_pass"],
            summary["precondition_total"], rec.run_id, json.dumps(bad, ensure_ascii=False)))
        self.assertEqual(summary, {"scored_pass": 22, "scored_total": 22,
                                   "precondition_pass": 8, "precondition_total": 8})
        self.assertEqual(len(rec.cases), 30)
        for c in rec.cases:
            with self.subTest(case=c.case_id):
                self.assertEqual((c.outcome, c.verdict), ("completed", "pass"), c.observation)
        # 2 回目は同じ行を返し、コンテナを動かさない
        again = service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p1_contract", runner="podman",
                                     store=self.store)
        self.assertEqual(again.run_id, rec.run_id)


if __name__ == "__main__":
    unittest.main()
