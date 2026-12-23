"""P2 の凍結（REVISING -> PREDICTING）と出題の準備（設計 §3.2、interfaces §9.6）。

本物の流れで REVISING まで進める（P1 凍結 → 教授の公開 → 影響予測の確定）。
契約実行は runs に書く差し替え、変異の Run は L2 の mutation_runner に偽の実行器を渡して動かす（runs に
記録される）。偽物は学生コードを実行せず、
コードの sha256 で元版と変異版を見分けてテンプレートの期待値どおりの観測を返す。
P2 のコードには参照実装 c2 をバイト列のまま使う（ホストで import・実行しない）。
"""

from __future__ import annotations

import hashlib
import json
import types
import unittest
from unittest import mock

from l3helpers import MATERIALS, dev_spec
from n1 import change, specgate
from n1.contracts import AttemptState, CaseResult, RunResult, StateConflict, StepObservation
from n1.core import canonical
from n1.core.db import new_id
from n1.mutation import directory_reader, load_template
from n1.specgate import service
from test_service import ServiceTestBase

TEMPLATE_ID = "MUT-C2-A2-01"
P2_CODE = (MATERIALS / "reference" / "c2" / "library_submission.py").read_bytes().decode("utf-8")
P2_TESTS = {"test_a.py": "def test_a():\n    pass\n"}
PREDICTION = dict(change_set=["A2"], keep_set=["A8", "A9"], reasons={"A2": "R3 の期間が変わる"})
TICKET = dict(
    variant="貸出期間が変わる",
    invariant="冊数の上限は変えない",
    affected=["R3", "A2"],
    options=[{"title": "期間を設定値にする", "cost": "設定の管理が増える"},
             {"title": "期間を定数で直す", "cost": "次の変更でまた直す"},
             {"title": "期間を会員種別ごとに持つ", "cost": "分岐が増える"}],
    recommendation=1,
    reason="R3 の期間だけが変わるので、期間を設定値にして冊数の上限には触れない",
    cost="設定値の管理が増える",
)


def _template():
    doc = json.loads((MATERIALS / "mutation" / "templates" / f"{TEMPLATE_ID}.v3.json").read_text(encoding="utf-8"))
    return load_template(doc, directory_reader(MATERIALS))


class RecordingContract:
    """contract_run と同じ引数を受け、runs に P2 の行を書く差し替え。"""

    def __init__(self, status="ok"):
        self.status = status
        self.calls = []

    def __call__(self, conn, *, attempt_id, snapshot_id, purpose, runner=None):
        self.calls.append({"purpose": purpose, "snapshot_id": snapshot_id, "in_transaction": conn.in_transaction})
        ev = conn.execute("SELECT exam_version_id FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()[0]
        phase = "P1" if purpose == "p1_contract" else "P2"
        run_id = new_id("run_")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO runs(run_id, exam_version_id, attempt_id, snapshot_id, status, result_json, purpose, phase)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (run_id, ev, attempt_id, snapshot_id, self.status, json.dumps({"runner": "fake"}), purpose, phase),
        )
        conn.execute("COMMIT")
        return types.SimpleNamespace(run_id=run_id, status=self.status)


def _resolve(v, names):
    if isinstance(v, str) and v.startswith("$new:"):
        return names.setdefault(v[5:], "loan-%s" % v[5:])
    if isinstance(v, str) and v.startswith("$") and "." in v:
        return names.setdefault(v[1:].split(".", 1)[0], "loan-%s" % v[1:].split(".", 1)[0])
    if isinstance(v, dict):
        return {k: _resolve(x, names) for k, x in v.items()}
    if isinstance(v, list):
        return [_resolve(x, names) for x in v]
    return v


def _observe(steps):
    names: dict = {}
    out = []
    for i, s in enumerate(steps):
        if s["kind"] == "raise":
            out.append(StepObservation(i, "raise", None, s["exception"]))
        elif s["kind"] == "state":
            out.append(StepObservation(i, "state", None, None))
        else:
            out.append(StepObservation(i, "return", _resolve(s["value"], names), None))
    return tuple(out)


class FakeQuizRunner:
    """L2 の実行器の形（name と run(...) -> (RunResult, verdicts)）。mutation_runner に runner として渡す。

    original_sha と同じコードを元版とみなし、テンプレートの期待値どおりの観測を返す。テンプレートに
    ないケース（mutation スイートのほかのテンプレートの分）は観測なしの completed にする。
    """

    name = "fake-quiz"

    def __init__(self, original_sha: str, status="ok"):
        self.tmpl = _template()
        self.original_sha = original_sha
        self.status = status
        self.calls = []

    def run(self, *, code_files, cases, limits_id, run_meta, contract, image_digest):  # noqa: ARG002
        sha = hashlib.sha256(code_files["library_submission.py"]).hexdigest()
        version = "original" if sha == self.original_sha else "mutant"
        self.calls.append({"run_id": run_meta.run_id, "version": version})
        by_id = {c.case_id: c for c in self.tmpl.cases.values()}
        results = []
        for case in cases:
            asset = by_id.get(case.case_id)
            if asset is None:
                results.append(CaseResult(case.case_id, "n", "completed", (), None, None, 1))
                continue
            steps = asset.mutant_steps if version == "mutant" else asset.original_steps
            results.append(CaseResult(asset.case_id, "n", "completed", _observe(steps), None, None, 1))
        if self.status != "ok":
            results = []
        return (RunResult(run_meta.run_id, "n1.run/v1", self.status, None if self.status == "ok" else "boom",
                          "sha256:test", limits_id, tuple(results), "t0", "t1", "log"), {})


class P2Flow(ServiceTestBase):
    """REVISING まで進める手順と P2 凍結の呼び出し（テストは持たない）。"""

    def setUp(self):
        super().setUp()
        self.contract = RecordingContract()

    def revising(self):
        """DRAFT → AUTHORING → FROZEN → CHANGE_OPEN → REVISING（revision 4）。"""
        self.draft()
        self.assertEqual(self.decide().status, 201)
        self.save(dev_spec(1))
        service.freeze_p1(
            self.conn, self.aid, actor_id=self.uid, request_id="f1", expected_revision=1, spec_json=dev_spec(1),
            code_files={"library_submission.py": "def borrow():\n    pass\n"}, test_files=P2_TESTS,
            store=self.app.ctx.evidence, contract_run=self.contract,
        )
        ev = self.rows("SELECT exam_version_id, course_id FROM attempts WHERE attempt_id=?", self.aid)[0]
        prof = self.rows("SELECT user_id FROM enrollments WHERE course_id=? AND role='professor'", ev["course_id"])
        change.release(self.conn, ev["exam_version_id"], prof[0]["user_id"])
        self.assertEqual(self.state(), ("CHANGE_OPEN", 3))

    def predict(self, *, with_ticket=True):
        att = change.submit_prediction(self.conn, self.aid, actor_id=self.uid, request_id="pred",
                                       expected_revision=3, **PREDICTION)
        self.assertEqual((att.state, att.revision), (AttemptState.REVISING, 4))
        if with_ticket:  # P2 の凍結の前に変更票を出す（interfaces §9.10）
            self.ticket()

    def ticket(self):
        _, replayed = change.submit_ticket(self.conn, self.aid, self.uid, TICKET, request_id="tk",
                                           expected_revision=4)
        self.assertFalse(replayed)

    def original_sha(self):
        return hashlib.sha256(P2_CODE.encode("utf-8")).hexdigest()

    def freeze2(self, req="f2", rev=4, quiz_runner=None, runner=None, spec=None, code=P2_CODE, contract=None):
        return service.freeze_p2(
            self.conn, self.aid, actor_id=self.uid, request_id=req, expected_revision=rev,
            spec_json=spec or dev_spec(2), code_files={"library_submission.py": code}, test_files=P2_TESTS,
            store=self.app.ctx.evidence, contract_run=contract or self.contract,
            quiz_runner=quiz_runner, runner=runner,
        )

    def state(self):
        row = self.rows("SELECT state, revision FROM attempts WHERE attempt_id=?", self.aid)[0]
        return row["state"], row["revision"]


class FreezeP2Test(P2Flow):
    # ------------------------------------------------------------ 成功

    def test_freeze_p2_writes_snapshot_runs_quiz_and_moves_to_predicting(self):
        self.revising()
        self.predict()
        runner = FakeQuizRunner(self.original_sha())
        final, replayed = self.freeze2(quiz_runner=runner)
        self.assertFalse(replayed)
        self.assertEqual(self.state(), ("PREDICTING", 5))
        self.assertEqual((final["state"], final["revision"]), ("PREDICTING", 5))

        p1 = self.rows("SELECT snapshot_id, git_ref FROM snapshots WHERE phase='P1'")[0]
        p2 = self.rows("SELECT * FROM snapshots WHERE phase='P2'")
        self.assertEqual(len(p2), 1)
        self.assertEqual((p2[0]["snapshot_id"], p2[0]["parent_snapshot_id"]), (final["snapshot_id"], p1["snapshot_id"]))
        self.assertEqual(len(self.rows("SELECT * FROM gate_runs WHERE snapshot_id=?", final["snapshot_id"])), 1)

        # 契約実行は取引の外で P2・F2P・P2P の順
        p2_calls = [c for c in self.contract.calls if c["snapshot_id"] == final["snapshot_id"]]
        self.assertEqual([c["purpose"] for c in p2_calls], ["p2_contract", "f2p", "p2p"])
        self.assertTrue(all(not c["in_transaction"] for c in p2_calls))
        # P1 の snapshot には、そのあとに p2_contract が1回（interfaces §9.17）
        p1_id = p1["snapshot_id"]
        self.assertEqual([c["purpose"] for c in self.contract.calls if c["snapshot_id"] == p1_id],
                         ["p1_contract", "p2_contract"])
        self.assertEqual(set(final["contracts"]), {"p2_contract", "f2p", "p2p"})

        quizzes = self.rows("SELECT * FROM quizzes WHERE attempt_id=? ORDER BY slot", self.aid)
        self.assertEqual([q["slot"] for q in quizzes], [1, 2])
        self.assertTrue(all(q["p2_snapshot_id"] == final["snapshot_id"] for q in quizzes))
        self.assertTrue(all(q["template_id"] == TEMPLATE_ID and q["source"] == "student_revision" for q in quizzes))
        keys = self.rows("SELECT quiz_id FROM quiz_keys")
        self.assertEqual({k["quiz_id"] for k in keys}, {q["quiz_id"] for q in quizzes})
        self.assertEqual(final["quiz"]["quiz_ids"], [q["quiz_id"] for q in quizzes])

        # 学生向けの問題に鍵・YES/NO・case_id を入れない
        text = json.dumps(final["quiz"]["problems"], ensure_ascii=False)
        for hidden in ("answer_key", "case_id", TEMPLATE_ID + "-YES", "fallback_reason"):
            self.assertNotIn(hidden, text)
        self.assertEqual([p["slot"] for p in final["quiz"]["problems"]], [1, 2])

        # 変異の Run は元版と変異版の2本
        self.assertEqual(sorted(c["version"] for c in runner.calls), ["mutant", "original"])
        # quizzes の run_id は runs の run_id（L2 の mutation_runner が記録した変異の Run。§9.6）
        mut_runs = self.rows("SELECT run_id, snapshot_id, status, result_json FROM runs"
                             " WHERE attempt_id=? AND purpose='mutation'", self.aid)
        self.assertEqual(len(mut_runs), 2)
        by_run = {r["run_id"]: r for r in mut_runs}
        for q in quizzes:
            for rid in (q["original_run_id"], q["mutant_run_id"]):
                self.assertIn(rid, by_run)
                self.assertEqual(by_run[rid]["snapshot_id"], final["snapshot_id"])
                self.assertEqual(by_run[rid]["status"], "ok")
                self.assertEqual(json.loads(by_run[rid]["result_json"])["runner"], "fake-quiz")
            self.assertNotEqual(q["original_run_id"], q["mutant_run_id"])
        self.assertEqual(sorted(c["run_id"] for c in runner.calls), sorted(by_run))
        # P2 の ref を張る
        self.assertEqual(self.app.ctx.evidence.resolve(f"refs/attempts/{self.aid}/P2"), final["git_commit"])

    def test_resend_after_predicting_is_replayed(self):
        self.revising()
        self.predict()
        first, _ = self.freeze2(quiz_runner=FakeQuizRunner(self.original_sha()))
        again_runner = FakeQuizRunner(self.original_sha())
        n_calls = len(self.contract.calls)
        final, replayed = self.freeze2(quiz_runner=again_runner)
        self.assertTrue(replayed)
        self.assertEqual(final, first)
        self.assertEqual(again_runner.calls, [])
        self.assertEqual(len(self.contract.calls), n_calls)
        self.assertEqual(len(self.rows("SELECT * FROM quizzes")), 2)

    def test_http_resend_after_predicting_is_replay_not_409(self):
        """PREDICTING のあと同じ X-Request-Id・同じ本文の再送は、P1 の凍結へ回さず冪等の再送にする。"""
        self.revising()
        self.predict()
        first, _ = self.freeze2(quiz_runner=FakeQuizRunner(self.original_sha()))
        body = {"spec": dev_spec(2), "code_files": {"library_submission.py": P2_CODE}, "test_files": P2_TESTS}
        r = self.student.post(f"/attempts/{self.aid}/freeze", json_body=body, headers=self.h("f2", 4))
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual(r.header("Idempotent-Replay"), "true")
        self.assertEqual(r.json(), first)
        self.assertNotIn(service.ISSUE_KEY, r.json())
        # 本文が違えば 409（冪等の衝突）、新しい要求 ID は P1 の凍結として 409
        body2 = dict(body, spec=dev_spec(1))
        self.assertEqual(self.student.post(f"/attempts/{self.aid}/freeze", json_body=body2,
                                           headers=self.h("f2", 4)).status, 409)
        self.assertEqual(self.student.post(f"/attempts/{self.aid}/freeze", json_body=body,
                                           headers=self.h("f9", 5)).status, 409)
        self.assertEqual(self.state(), ("PREDICTING", 5))

    def test_ui_freeze_resend_after_predicting_is_replay(self):
        self.revising()
        self.predict()
        kw = dict(spec_json=dev_spec(2), code_files={"library_submission.py": P2_CODE}, test_files=P2_TESTS,
                  contract_run=self.contract)
        runner = FakeQuizRunner(self.original_sha())
        att = specgate.freeze(self.conn, self.aid, actor_id=self.uid, request_id="f2", expected_revision=4,
                              quiz_runner=runner, **kw)
        self.assertEqual((att.state, att.revision), (AttemptState.PREDICTING, 5))
        n_calls = len(runner.calls)
        for fn in (specgate.freeze, specgate.freeze_p2):
            again = fn(self.conn, self.aid, actor_id=self.uid, request_id="f2", expected_revision=4,
                       quiz_runner=runner, **kw)
            self.assertEqual((again.state, again.revision), (AttemptState.PREDICTING, 5))
        self.assertEqual(len(runner.calls), n_calls)
        self.assertEqual(len(self.rows("SELECT * FROM quizzes")), 2)

    def test_concurrent_same_request_marks_later_one_as_replay(self):
        """同じ要求 ID の2本が並行し、後の1本が遷移の取引で再送と判定されても Idempotent-Replay の印を返す。"""
        from n1.mutation import prepare_quiz

        self.revising()
        self.predict()
        inner = {}

        def racing_prepare(*args, **kwargs):
            if not inner:  # 1本目が出題の準備をしている間に、2本目が最後まで進む
                inner["result"] = self.freeze2(quiz_runner=FakeQuizRunner(self.original_sha()))
            return prepare_quiz(*args, **kwargs)

        outer, outer_replayed = service.freeze_p2(
            self.conn, self.aid, actor_id=self.uid, request_id="f2", expected_revision=4,
            spec_json=dev_spec(2), code_files={"library_submission.py": P2_CODE}, test_files=P2_TESTS,
            store=self.app.ctx.evidence, contract_run=self.contract,
            quiz_runner=FakeQuizRunner(self.original_sha()), prepare=racing_prepare,
        )
        first, first_replayed = inner["result"]
        self.assertFalse(first_replayed)
        self.assertTrue(outer_replayed)
        self.assertEqual(outer, first)
        self.assertNotIn(service.ISSUE_KEY, outer)
        self.assertEqual(len(self.rows("SELECT * FROM quizzes")), 2)

    def test_unrecorded_run_ids_are_not_written_to_quizzes(self):
        """quizzes の run_id が runs にない（実行器を迂回した）ペアは出題に使わず準備保留にする。"""
        import dataclasses

        from n1.mutation import prepare_quiz

        self.revising()
        self.predict()

        def detached(*args, **kwargs):
            pair = prepare_quiz(*args, **kwargs)
            return dataclasses.replace(pair, original_run_id="mut-x-orig", mutant_run_id="mut-x-mut")

        pending, _ = service.freeze_p2(
            self.conn, self.aid, actor_id=self.uid, request_id="f2", expected_revision=4,
            spec_json=dev_spec(2), code_files={"library_submission.py": P2_CODE}, test_files=P2_TESTS,
            store=self.app.ctx.evidence, contract_run=self.contract,
            quiz_runner=FakeQuizRunner(self.original_sha()), prepare=detached,
        )
        self.assertEqual(pending["quiz"], {"pending": True, "reason": "mutation_run_unrecorded"})
        self.assertEqual(self.state(), ("REVISING", 4))
        self.assertEqual(self.rows("SELECT * FROM quizzes"), [])

    def test_public_freeze_dispatches_to_p2(self):
        self.revising()
        self.predict()
        att = specgate.freeze(self.conn, self.aid, actor_id=self.uid, request_id="f2", expected_revision=4,
                              spec_json=dev_spec(2), code_files={"library_submission.py": P2_CODE},
                              test_files=P2_TESTS, contract_run=self.contract,
                              quiz_runner=FakeQuizRunner(self.original_sha()))
        self.assertEqual((att.state, att.revision), (AttemptState.PREDICTING, 5))

    def test_ui_freeze_p2_entry(self):
        """L6 が拾う n1.specgate.freeze_p2(conn, attempt_id, *, actor_id, request_id, expected_revision) -> Attempt。"""
        self.revising()
        kw = dict(spec_json=dev_spec(2), code_files={"library_submission.py": P2_CODE}, test_files=P2_TESTS,
                  contract_run=self.contract)
        self.assertEqual(self.status_of(specgate.freeze_p2, self.conn, self.aid, actor_id=self.uid,
                                        request_id="f2", expected_revision=3, **kw), 409)  # CHANGE_OPEN
        self.predict()
        held = specgate.freeze_p2(self.conn, self.aid, actor_id=self.uid, request_id="f2", expected_revision=4,
                                  quiz_runner=FakeQuizRunner(self.original_sha(), status="infra_error"), **kw)
        self.assertEqual((held.state, held.revision), (AttemptState.REVISING, 4))  # 準備保留
        att = specgate.freeze_p2(self.conn, self.aid, actor_id=self.uid, request_id="f2", expected_revision=4,
                                 quiz_runner=FakeQuizRunner(self.original_sha()), **kw)
        self.assertEqual((att.state, att.revision), (AttemptState.PREDICTING, 5))
        self.assertEqual(self.status_of(specgate.freeze_p2, self.conn, self.aid, actor_id=self.uid,
                                        request_id="f9", expected_revision=5, **kw), 409)

    # ------------------------------------------------------------ 空の提出（interfaces §9.19）

    def test_ui_freeze_p2_rejects_empty_and_mixed_submissions_without_record(self):
        self.revising()
        self.predict()
        tables = ("snapshots", "gate_runs", "runs", "audit_events", "idempotency", "quizzes")
        before = {t: len(self.rows(f"SELECT * FROM {t}")) for t in tables}
        code = {"library_submission.py": P2_CODE}
        cases = (
            {}, {"code_files": code}, {"test_files": P2_TESTS},
            {"use_stored_artifact": True, "code_files": code},
            {"use_stored_artifact": True, "test_files": P2_TESTS},
            {"use_stored_artifact": True, "source": {"kind": "zip"}},
        )
        for fn in (specgate.freeze, specgate.freeze_p2):
            for kwargs in cases:
                with self.subTest(fn=fn.__name__, kwargs=sorted(kwargs)):
                    self.assertEqual(self.status_of(fn, self.conn, self.aid, actor_id=self.uid, request_id="f2",
                                                    expected_revision=4, spec_json=dev_spec(2),
                                                    contract_run=self.contract, **kwargs), 422)
        self.assertEqual({t: len(self.rows(f"SELECT * FROM {t}")) for t in tables}, before)
        self.assertEqual(self.state(), ("REVISING", 4))

    def test_ui_freeze_p2_accepts_stored_artifact(self):
        self.revising()
        self.predict()
        provider = types.SimpleNamespace(generate=lambda *a, **k: types.SimpleNamespace(
            files={"library_submission.py": P2_CODE}, test_files=P2_TESTS))
        att = specgate.freeze_p2(self.conn, self.aid, actor_id=self.uid, request_id="f2", expected_revision=4,
                                 spec_json=dev_spec(2), use_stored_artifact=True, provider=provider,
                                 contract_run=self.contract, quiz_runner=FakeQuizRunner(self.original_sha()))
        self.assertEqual((att.state, att.revision), (AttemptState.PREDICTING, 5))
        snap = self.rows("SELECT git_ref FROM snapshots WHERE phase='P2'")[0]
        stored = self.app.ctx.evidence.read(snap["git_ref"], "code/library_submission.py")
        self.assertEqual(stored.decode("utf-8"), canonical.normalize(P2_CODE))

    # ------------------------------------------------------------ 準備保留

    def test_infra_error_in_mutation_run_holds_in_revising_and_resend_resumes(self):
        self.revising()
        self.predict()
        pending, replayed = self.freeze2(quiz_runner=FakeQuizRunner(self.original_sha(), status="infra_error"))
        self.assertFalse(replayed)
        self.assertEqual(self.state(), ("REVISING", 4))
        self.assertEqual((pending["state"], pending["revision"]), ("REVISING", 4))
        self.assertEqual(pending["quiz"], {"pending": True, "reason": "worker_infra_error"})
        self.assertEqual(self.rows("SELECT * FROM quizzes"), [])
        self.assertEqual(len(self.rows("SELECT * FROM snapshots WHERE phase='P2'")), 1)  # 凍結 P2 は残る
        audit = self.rows("SELECT payload_json FROM audit_events WHERE action='quiz.pending' AND target=?", self.aid)
        self.assertEqual(json.loads(audit[0]["payload_json"])["reason"], "worker_infra_error")

        # 凍結 P2 は変えない（改訂・生成は 409、中身の違う凍結も 409）
        self.assertEqual(self.status_of(self.save, dev_spec(1), req="s9", rev=4), 409)
        self.assertEqual(self.generate(req="g9", rev=4).status, 409)
        self.assertEqual(self.status_of(self.freeze2, req="f3", spec=dev_spec(1),
                                        quiz_runner=FakeQuizRunner(self.original_sha())), 409)

        # 同じ中身の再送は snapshot を使い直して準備からやり直す
        final, _ = self.freeze2(quiz_runner=FakeQuizRunner(self.original_sha()))
        self.assertEqual(self.state(), ("PREDICTING", 5))
        self.assertEqual(final["snapshot_id"], pending["snapshot_id"])
        self.assertEqual(len(self.rows("SELECT * FROM snapshots WHERE phase='P2'")), 1)
        self.assertEqual(len(self.rows("SELECT * FROM quizzes")), 2)

    def test_fake_mode_records_mutation_runs_and_holds(self):
        """fake でも変異の Run は L2 の mutation_runner を通って runs に記録される。

        L2 の FakeRunner は観測値を返すので（7332dcf 以降）、出題の準備ができて PREDICTING まで進む。
        fake の実行器が infra_error を返すときは、REVISING のまま準備保留にする。
        """
        from n1.runner.fake import FakeRunner

        self.revising()
        self.predict()
        pending, _ = self.freeze2(runner="fake", quiz_runner=FakeRunner(status="infra_error"))
        self.assertEqual(self.state(), ("REVISING", 4))
        self.assertEqual(pending["quiz"], {"pending": True, "reason": "worker_infra_error"})
        self.assertEqual(self.rows("SELECT * FROM quizzes"), [])

        final, _ = self.freeze2(runner="fake")
        self.assertEqual(self.state(), ("PREDICTING", 5))
        self.assertFalse(final["quiz"]["pending"])
        self.assertEqual(len(final["quiz"]["quiz_ids"]), 2)
        self.assertEqual(final["snapshot_id"], pending["snapshot_id"])
        runs = self.rows("SELECT run_id, snapshot_id, status, result_json FROM runs"
                         " WHERE attempt_id=? AND purpose='mutation'", self.aid)
        self.assertGreaterEqual(len(runs), 1)
        self.assertTrue(all(r["snapshot_id"] == final["snapshot_id"] for r in runs))
        self.assertTrue(all(json.loads(r["result_json"])["runner"] == "fake" for r in runs))
        ok_runs = {r["run_id"] for r in runs if r["status"] == "ok"}
        quizzes = self.rows("SELECT original_run_id, mutant_run_id FROM quizzes ORDER BY slot")
        self.assertEqual(len(quizzes), 2)
        self.assertTrue(all({q["original_run_id"], q["mutant_run_id"]} <= ok_runs for q in quizzes))

    def test_contract_infra_error_does_not_block_quiz(self):
        self.revising()
        self.predict()
        final, _ = self.freeze2(quiz_runner=FakeQuizRunner(self.original_sha()),
                                contract=_P2InfraContract(self.contract))
        self.assertEqual(self.state(), ("PREDICTING", 5))
        self.assertTrue(all(c["pending"] for c in final["contracts"].values()))

    # ------------------------------------------------------------ ガード

    def test_needs_prediction_and_revising(self):
        self.revising()
        runner = FakeQuizRunner(self.original_sha())
        self.assertEqual(self.status_of(self.freeze2, rev=3, quiz_runner=runner), 409)  # CHANGE_OPEN
        self.assertEqual(self.rows("SELECT * FROM snapshots WHERE phase='P2'"), [])
        self.predict()
        self.assertEqual(self.status_of(self.freeze2, rev=3, quiz_runner=runner), 409)  # revision 違い
        self.assertEqual(runner.calls, [])

    # ------------------------------------------------------------ 変更票（interfaces §9.10）

    def test_freeze_without_ticket_is_409_and_leaves_nothing(self):
        """変更票がなければ P2 の凍結は 409。snapshot も Run も Quiz も作らず、状態も変えない。"""
        self.revising()
        self.predict(with_ticket=False)
        runner = FakeQuizRunner(self.original_sha())
        before_runs = len(self.rows("SELECT run_id FROM runs"))
        with self.assertRaises(StateConflict) as ctx:
            self.freeze2(quiz_runner=runner)
        self.assertIn("変更票", str(ctx.exception))
        self.assertEqual(self.state(), ("REVISING", 4))
        self.assertEqual(self.rows("SELECT snapshot_id FROM snapshots WHERE phase='P2'"), [])
        self.assertEqual(len(self.rows("SELECT run_id FROM runs")), before_runs)
        self.assertEqual(self.rows("SELECT quiz_id FROM quizzes"), [])
        self.assertEqual(runner.calls, [])
        self.assertEqual(self.contract.calls[-1]["purpose"], "p1_contract")  # P2 の契約実行は呼ばれていない

    def test_http_freeze_without_ticket_is_409_then_proceeds_after_ticket(self):
        self.revising()
        self.predict(with_ticket=False)
        body = {"spec": dev_spec(2), "code_files": {"library_submission.py": P2_CODE}, "test_files": P2_TESTS}
        r = self.student.post(f"/attempts/{self.aid}/freeze", json_body=body, headers=self.h("f2", 4))
        self.assertEqual(r.status, 409, r.text)
        self.assertEqual(self.state(), ("REVISING", 4))
        self.assertEqual(self.rows("SELECT snapshot_id FROM snapshots WHERE phase='P2'"), [])
        self.ticket()
        final, replayed = self.freeze2(quiz_runner=FakeQuizRunner(self.original_sha()))
        self.assertFalse(replayed)
        self.assertEqual(self.state(), ("PREDICTING", 5))

    def test_http_freeze_in_fake_mode_returns_202(self):
        """fake の実行器が infra_error を返すと 202（準備保留）。同じ本文の再送で PREDICTING まで進む（200）。"""
        from n1.runner import fake as fake_runner

        real = fake_runner.FakeRunner
        self.revising()
        self.predict()
        body = {"spec": dev_spec(2), "code_files": {"library_submission.py": P2_CODE}, "test_files": P2_TESTS}
        with mock.patch.object(fake_runner, "FakeRunner", lambda **kw: real(status="infra_error")):
            r = self.student.post(f"/attempts/{self.aid}/freeze", json_body=body, headers=self.h("f2", 4))
        self.assertEqual(r.status, 202, r.text)
        out = r.json()
        self.assertEqual((out["state"], out["quiz"]["pending"]), ("REVISING", True))
        self.assertEqual(out["quiz"]["reason"], "worker_infra_error")
        self.assertEqual(set(out["contracts"]), {"p2_contract", "f2p", "p2p"})
        self.assertEqual(self.state(), ("REVISING", 4))

        r = self.student.post(f"/attempts/{self.aid}/freeze", json_body=body, headers=self.h("f2", 4))
        self.assertEqual(r.status, 200, r.text)
        out = r.json()
        self.assertEqual((out["state"], out["quiz"]["pending"], len(out["quiz"]["quiz_ids"])), ("PREDICTING", False, 2))
        self.assertEqual(self.state(), ("PREDICTING", 5))

    def test_http_p2_takes_student_code_and_tests(self):
        """P2 の凍結も P1 と同じ形で、学生が書いたコードとテストを API から受け取り、P2 の凍結版に置く。"""
        self.revising()
        self.predict()
        url, h = f"/attempts/{self.aid}/freeze", self.h("f2", 4)
        code = {"library_submission.py": P2_CODE, "pkg/helper.py": "X = 1\n"}
        tests = {"test_mine.py": "def test_due():\n    assert True\n", "sub/test_more.py": "def test_b():\n    assert 1\n"}
        for bad in ({"code_files": {}, "test_files": tests}, {"code_files": code, "test_files": {}},
                    {"code_files": code}, {"code_files": {"a.py": 1}, "test_files": tests},
                    {"code_files": code, "test_files": {f"t{i}.py": "" for i in range(65)}},
                    {"code_files": {"../x.py": "x"}, "test_files": tests}):
            r = self.student.post(url, json_body={"spec": dev_spec(2), **bad}, headers=h)
            self.assertEqual(r.status, 422, (bad.keys(), r.text))
        self.assertEqual(self.rows("SELECT * FROM snapshots WHERE phase='P2'"), [])

        r = self.student.post(url, json_body={"spec": dev_spec(2), "code_files": code, "test_files": tests}, headers=h)
        self.assertIn(r.status, (200, 202), r.text)
        commit = r.json()["git_commit"]
        store = self.app.ctx.evidence
        self.assertEqual(store.read(commit, "code/pkg/helper.py").decode("utf-8"), "X = 1\n")
        self.assertEqual(store.read(commit, "code/library_submission.py").decode("utf-8"), canonical.normalize(P2_CODE))
        self.assertEqual(store.read(commit, "tests/sub/test_more.py").decode("utf-8"), tests["sub/test_more.py"])


try:
    from test_freeze_contract import PODMAN_IMAGE_ID
except ImportError:  # pragma: no cover
    PODMAN_IMAGE_ID = None


@unittest.skipUnless(PODMAN_IMAGE_ID, "podman か worker イメージがない")
class PodmanFreezeP2Test(P2Flow):
    """出題の準備を実 podman（L2 の mutation_runner 経由）で1件だけ通す。契約実行は差し替える。"""

    def test_freeze_p2_with_podman_mutation_runs(self):
        self.revising()
        self.predict()
        final, _ = self.freeze2(runner="podman")
        self.assertEqual(self.state(), ("PREDICTING", 5))
        quizzes = self.rows("SELECT template_id, source, original_run_id, mutant_run_id FROM quizzes ORDER BY slot")
        self.assertEqual([q["template_id"] for q in quizzes], [TEMPLATE_ID, TEMPLATE_ID])
        self.assertEqual(quizzes[0]["source"], "student_revision")
        for rid in (quizzes[0]["original_run_id"], quizzes[0]["mutant_run_id"]):
            run = self.rows("SELECT purpose, status, snapshot_id FROM runs WHERE run_id=?", rid)
            self.assertEqual([(r["purpose"], r["status"], r["snapshot_id"]) for r in run],
                             [("mutation", "ok", final["snapshot_id"])])
        print(f"\nL3 podman P2 freeze: quiz={final['quiz']['quiz_ids']} runs={quizzes[0]['original_run_id']}")


class _P2InfraContract:
    """P1 は ok、P2 の3本は infra_error で記録する差し替え。"""

    def __init__(self, base: RecordingContract):
        self.ok = base
        self.bad = RecordingContract(status="infra_error")

    def __call__(self, conn, **kw):
        return (self.ok if kw["purpose"] == "p1_contract" else self.bad)(conn, **kw)


if __name__ == "__main__":
    unittest.main()
