"""凍結のときの契約実行（interfaces §9.6）。

freeze は P1 snapshot と gate_run を確定したあと、取引の外で L2 の contract_run(purpose='p1_contract') を呼び、
最後に遷移する。ここでは contract_run を差し替えて取引の分け方と途中の失敗を確かめる。
L2 の偽の runner を通す確認と、実 podman の凍結1件は下のクラスにある。
"""

from __future__ import annotations

import json
import types
import unittest

from l3helpers import REPLAY_DIR, dev_spec
from n1 import specgate
from n1.contracts import AttemptState
from n1.core.db import new_id
from n1.generation import ReplayProvider
from n1.specgate import m3, service
from test_service import ServiceTestBase


class RecordingContract:
    """contract_run と同じ引数を受け、runs に1行書く差し替え。"""

    def __init__(self, status="ok", fail=False):
        self.status = status
        self.fail = fail
        self.calls = []

    def __call__(self, conn, *, attempt_id, snapshot_id, purpose, runner=None):
        self.calls.append({"attempt_id": attempt_id, "snapshot_id": snapshot_id, "purpose": purpose,
                           "in_transaction": conn.in_transaction})
        if self.fail:
            raise RuntimeError("契約実行の途中で落ちた")
        ev = conn.execute("SELECT exam_version_id FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()[0]
        run_id = new_id("run_")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO runs(run_id, exam_version_id, attempt_id, snapshot_id, status, result_json, purpose, phase)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (run_id, ev, attempt_id, snapshot_id, self.status, json.dumps({"runner": "fake"}), purpose, "P1"),
        )
        conn.execute("COMMIT")
        return types.SimpleNamespace(run_id=run_id, status=self.status)


class FreezeContractTest(ServiceTestBase):
    def ready(self, spec=None):
        self.draft()
        self.assertEqual(self.decide().status, 201)
        self.save(spec or dev_spec(1))

    def freeze(self, contract, req="f1", rev=1, spec=None):
        return service.freeze_p1(
            self.conn, self.aid, actor_id=self.uid, request_id=req, expected_revision=rev,
            spec_json=spec or dev_spec(1), code_files={"library_submission.py": "def borrow():\n    pass\n"},
            test_files={"test_a.py": "def test_a():\n    pass\n"}, store=self.app.ctx.evidence, contract_run=contract,
        )

    def state(self):
        row = self.rows("SELECT state, revision FROM attempts WHERE attempt_id=?", self.aid)[0]
        return row["state"], row["revision"]

    def test_contract_runs_outside_transaction_before_transition(self):
        self.ready()
        contract = RecordingContract()
        final, replayed = self.freeze(contract)
        self.assertFalse(replayed)
        self.assertEqual(self.state(), ("FROZEN", 2))
        snap = self.rows("SELECT snapshot_id FROM snapshots WHERE phase='P1'")[0]["snapshot_id"]
        self.assertEqual(contract.calls, [{"attempt_id": self.aid, "snapshot_id": snap, "purpose": "p1_contract",
                                           "in_transaction": False}])
        self.assertEqual(final["contract"]["status"], "ok")
        self.assertEqual((final["contract"]["runner"], final["contract"]["pending"]), ("fake", False))
        self.assertEqual(final["contract"]["run_id"], self.rows("SELECT run_id FROM runs")[0]["run_id"])

    def test_infra_error_still_freezes_as_pending(self):
        self.ready()
        final, _ = self.freeze(RecordingContract(status="infra_error"))
        self.assertEqual(self.state(), ("FROZEN", 2))
        self.assertEqual((final["contract"]["status"], final["contract"]["pending"]), ("infra_error", True))

    def test_resend_after_freeze_does_not_run_again(self):
        self.ready()
        self.freeze(RecordingContract())
        again = RecordingContract()
        _, replayed = self.freeze(again)
        self.assertTrue(replayed)
        self.assertEqual(again.calls, [])
        self.assertEqual(len(self.rows("SELECT * FROM runs")), 1)

    def test_failure_in_contract_leaves_authoring_and_resend_resumes(self):
        self.ready()
        with self.assertRaises(RuntimeError):
            self.freeze(RecordingContract(fail=True))
        self.assertEqual(self.state(), ("AUTHORING", 1))
        self.assertEqual(len(self.rows("SELECT * FROM snapshots WHERE phase='P1'")), 1)  # 追記のみなので残る
        with self.assertRaises(Exception) as ctx:  # 遷移前の P1 は凍結した版として見せない
            m3.find_snapshot(self.conn, self.aid)
        self.assertEqual(getattr(ctx.exception, "status", None), 404)
        self.assertEqual(self.student.get(f"/attempts/{self.aid}/matrix").status, 404)
        resumed = RecordingContract()
        final, _ = self.freeze(resumed)  # 同じ要求・同じ中身の再送は続きから進む
        self.assertEqual(self.state(), ("FROZEN", 2))
        self.assertEqual(len(self.rows("SELECT * FROM snapshots WHERE phase='P1'")), 1)
        self.assertEqual(len(self.rows("SELECT * FROM gate_runs")), 1)
        self.assertEqual(resumed.calls[0]["snapshot_id"], final["snapshot_id"])

    def test_resend_with_other_content_after_failure_is_409(self):
        self.ready()
        with self.assertRaises(RuntimeError):
            self.freeze(RecordingContract(fail=True))
        other = dev_spec(2)
        self.save(other, req="s2")
        self.assertEqual(self.status_of(self.freeze, RecordingContract(), req="f2", spec=other), 409)
        self.assertEqual(self.state(), ("AUTHORING", 1))

    def test_no_decision_is_409_without_snapshot_or_run(self):
        self.draft()
        self.save(dev_spec(1))
        contract = RecordingContract()
        self.assertEqual(self.status_of(self.freeze, contract), 409)
        self.assertEqual(contract.calls, [])
        self.assertEqual(self.rows("SELECT * FROM snapshots WHERE phase='P1'"), [])

    def test_public_freeze_passes_contract_run(self):
        self.ready()
        contract = RecordingContract()
        att = specgate.freeze(self.conn, self.aid, actor_id=self.uid, request_id="f1", expected_revision=1,
                              provider=ReplayProvider(REPLAY_DIR), contract_run=contract, use_stored_artifact=True)
        self.assertEqual(att.state, AttemptState.FROZEN)
        self.assertEqual(len(contract.calls), 1)


class L2FakeRunnerFreezeTest(ServiceTestBase):
    """差し替えなし。HTTP の凍結が L2 の contract_run と偽の runner（Config.runner_mode の既定 fake）を通る。"""

    def test_http_freeze_records_p1_contract_run(self):
        self.draft()
        self.assertEqual(self.decide().status, 201)
        body = {"spec": dev_spec(1), "code_files": {"library_submission.py": "def borrow():\n    pass\n"},
                "test_files": {"test_a.py": "def test_a():\n    pass\n"}}
        r = self.student.post(f"/attempts/{self.aid}/freeze", json_body=body, headers=self.h("f1", 1))
        self.assertEqual(r.status, 200, r.text)
        out = r.json()
        self.assertEqual(out["state"], "FROZEN")
        runs = self.rows("SELECT * FROM runs WHERE snapshot_id=?", out["snapshot_id"])
        self.assertEqual(len(runs), 1)
        self.assertEqual((runs[0]["purpose"], runs[0]["attempt_id"]), ("p1_contract", self.aid))
        self.assertEqual(json.loads(runs[0]["result_json"]).get("runner"), "fake")
        self.assertEqual(out["contract"]["run_id"], runs[0]["run_id"])
        self.assertEqual(out["contract"]["runner"], "fake")
        self.assertEqual(out["contract"]["status"], runs[0]["status"])
        again = self.student.post(f"/attempts/{self.aid}/freeze", json_body=body, headers=self.h("f1", 1))
        self.assertEqual(again.json()["contract"], out["contract"])  # 再送は記録した応答を返し、走らせ直さない
        self.assertEqual(len(self.rows("SELECT * FROM runs")), 1)


PODMAN_IMAGE_ID = None
try:
    from n1.runner import supervisor as _supervisor
    import subprocess as _subprocess

    _proc = _subprocess.run(["podman", "image", "inspect", "--format", "{{.Id}}", _supervisor.IMAGE],
                            capture_output=True, text=True)
    if _proc.returncode == 0 and _proc.stdout.strip():
        PODMAN_IMAGE_ID = "sha256:" + _proc.stdout.strip().removeprefix("sha256:")
except OSError:
    PODMAN_IMAGE_ID = None


@unittest.skipUnless(PODMAN_IMAGE_ID, "podman か worker イメージがない（実 podman の凍結は1件だけで、環境がなければ省く）")
class PodmanFreezeTest(ServiceTestBase):
    """実 podman で凍結を1件だけ通す。参照実装 P1 は学生コードとして扱い、文字列で読んで証拠 Git に置くだけ。"""

    def test_freeze_with_podman_runner(self):
        self.draft()
        self.assertEqual(self.decide().status, 201)
        ref = _supervisor.REPO_ROOT / "materials" / "reference" / "p1" / "library_submission.py"
        final, _ = service.freeze_p1(
            self.conn, self.aid, actor_id=self.uid, request_id="f1", expected_revision=1, spec_json=dev_spec(1),
            code_files={"library_submission.py": ref.read_text(encoding="utf-8")}, test_files={},
            store=self.app.ctx.evidence, require_tests=False, runner="podman",
        )
        self.assertEqual(self.rows("SELECT state FROM attempts WHERE attempt_id=?", self.aid)[0]["state"], "FROZEN")
        self.assertEqual(final["contract"]["runner"], "podman")
        run = self.rows("SELECT * FROM runs WHERE run_id=?", final["contract"]["run_id"])[0]
        self.assertEqual(run["purpose"], "p1_contract")
        # ok か infra_error かはデモのマニフェストの runner.image_digest による（infra_error でも凍結は進む）
        self.assertIn(run["status"], ("ok", "infra_error"))
        self.assertEqual(final["contract"]["pending"], run["status"] != "ok")
        print(f"\nL3 podman freeze: status={run['status']} image={run['image_digest']} "
              f"summary={json.loads(run['result_json']).get('summary')}")


if __name__ == "__main__":
    unittest.main()
