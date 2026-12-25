"""P2 の凍結で P1 の snapshot にも p2_contract の Run を作る（interfaces §9.17）。

契約実行の差し替えは、L2 と同じく runs・run_cases・result_json.scoring を書き、ok の Run は同じ
(snapshot, purpose) で使い直す。D3 の分数は、ここで作った Run を L5 の読み出し（machine）に通して確かめる。
"""

from __future__ import annotations

import json
import types

from l3helpers import dev_spec
from n1.change.materials import default_resolver, load_json
from n1.contracts import AttemptState
from n1.core.db import new_id
from n1.core.manifest import get_exam_version
from n1.grading import machine
from n1.specgate import service
from test_freeze_p2 import P2Flow, FakeQuizRunner, P2_CODE, P2_TESTS


def _suite(conn, attempt_id):
    att = conn.execute("SELECT exam_version_id FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
    ev = get_exam_version(conn, att["exam_version_id"])
    index = load_json(ev.manifest, machine.INDEX_ITEM, default_resolver())
    return index, machine.suite_ids(index, ev.selected_card), ev.selected_card


class CasesContract:
    """L2 の contract_run の差し替え。ケースごとの verdict を run_cases に書き、ok の Run は使い直す。

    p1_fail・p2_fail：それぞれの snapshot の側で失敗にするケースの添字（F2P は f2p、P2P は p2p の順）。
    p1_side_status：P1 の snapshot の p2_contract の Run の status。p1_side_raises なら例外を投げる。
    """

    def __init__(self, p1_fail=(), p2_fail=(), p1_side_status="ok", p1_side_raises=False):
        self.p1_fail, self.p2_fail = set(p1_fail), set(p2_fail)
        self.p1_side_status, self.p1_side_raises = p1_side_status, p1_side_raises
        self.calls = []

    def __call__(self, conn, *, attempt_id, snapshot_id, purpose, runner=None):
        snap = conn.execute("SELECT phase, code_sha FROM snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
        phase = snap["phase"]
        self.calls.append({"purpose": purpose, "snapshot_id": snapshot_id, "phase": phase,
                           "in_transaction": conn.in_transaction})
        old = conn.execute("SELECT run_id FROM runs WHERE snapshot_id=? AND purpose=? AND status='ok'",
                           (snapshot_id, purpose)).fetchone()
        if old is not None:
            return types.SimpleNamespace(run_id=old["run_id"], status="ok")
        p1_side = phase == "P1" and purpose == "p2_contract"
        if p1_side and self.p1_side_raises:
            raise RuntimeError("worker down")
        status = self.p1_side_status if p1_side else "ok"
        index, ids, card = _suite(conn, attempt_id)
        entries = index["suites"][card.lower()]
        fails = self.p1_fail if phase == "P1" else self.p2_fail
        verdicts, groups = {}, {}
        order = {"F2P": 0, "P2P": 0}
        for e in entries:
            i = order[e["purpose"]]
            order[e["purpose"]] += 1
            ok = (e["purpose"].lower(), i) not in fails
            verdicts[e["case_id"]] = "pass" if ok else "fail"
            g = groups.setdefault(e["purpose"], {"total": 0, "pass": 0})
            g["total"] += 1
            g["pass"] += 1 if ok else 0
        if purpose == "p1_contract":
            verdicts, scoring = {}, None
        elif purpose == "p2_contract":
            scoring = {"scored_total": len(entries), "scored_pass": sum(v == "pass" for v in verdicts.values()),
                       "scored_ids": [e["case_id"] for e in entries], "precondition_total": 0,
                       "precondition_pass": 0, "precondition_ids": [], "groups": groups}
        else:
            want = {"f2p": "F2P", "p2p": "P2P"}[purpose]
            sub = [e["case_id"] for e in entries if e["purpose"] == want]
            verdicts = {c: verdicts[c] for c in sub}
            scoring = {"scored_total": len(sub), "scored_pass": sum(v == "pass" for v in verdicts.values()),
                       "scored_ids": sub, "precondition_total": 0, "precondition_pass": 0, "precondition_ids": [],
                       "groups": {}}
        if status != "ok":
            verdicts, scoring = {}, None
        ev = conn.execute("SELECT exam_version_id FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()[0]
        run_id = new_id("run_")
        result = {"runner": "podman", "code_sha": snap["code_sha"], "scoring": scoring}
        if status != "ok":
            result["infra_reason"] = "worker_timeout"
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO runs(run_id, exam_version_id, attempt_id, snapshot_id, status, result_json, purpose, phase)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (run_id, ev, attempt_id, snapshot_id, status, json.dumps(result), purpose, phase))
        for cid, verdict in verdicts.items():
            conn.execute("INSERT INTO run_cases(run_id, case_id, outcome, verdict, observation_json)"
                         " VALUES (?,?,?,?,'{}')", (run_id, cid, "ok", verdict))
        conn.execute("COMMIT")
        return types.SimpleNamespace(run_id=run_id, status=status)


class P1CompareRunTest(P2Flow):
    def p1_snapshot(self):
        return self.rows("SELECT snapshot_id FROM snapshots WHERE phase='P1'")[0]["snapshot_id"]

    def p1_side_runs(self):
        return self.rows("SELECT run_id, status FROM runs WHERE snapshot_id=? AND purpose='p2_contract'",
                         self.p1_snapshot())

    def prepare(self, contract):
        self.contract = contract
        self.revising()
        self.predict()

    def test_one_p1_side_run_and_not_in_contracts(self):
        self.prepare(CasesContract())
        final, _ = self.freeze2(quiz_runner=FakeQuizRunner(self.original_sha()))
        runs = self.p1_side_runs()
        self.assertEqual([r["status"] for r in runs], ["ok"])
        self.assertEqual(set(final["contracts"]), {"p2_contract", "f2p", "p2p"})
        self.assertNotIn(runs[0]["run_id"], json.dumps(final))
        # 呼び出しは取引の外
        self.assertTrue(all(not c["in_transaction"] for c in self.contract.calls))

    def test_resend_does_not_add_runs(self):
        self.prepare(CasesContract())
        # 準備保留（REVISING のまま）の再送でも、P1 側の ok の Run を使い直す
        pending, _ = self.freeze2(quiz_runner=FakeQuizRunner(self.original_sha(), status="infra_error"))
        self.assertTrue(pending["quiz"]["pending"])
        self.assertEqual(len(self.p1_side_runs()), 1)
        final, _ = self.freeze2(quiz_runner=FakeQuizRunner(self.original_sha()))
        self.assertEqual(final["state"], "PREDICTING")
        self.assertEqual(len(self.p1_side_runs()), 1)
        again, replayed = self.freeze2(quiz_runner=FakeQuizRunner(self.original_sha()))
        self.assertTrue(replayed)
        self.assertEqual(len(self.p1_side_runs()), 1)

    def check_p1_side_failure(self, contract):
        self.prepare(contract)
        final, _ = self.freeze2(quiz_runner=FakeQuizRunner(self.original_sha()))
        self.assertEqual(self.state(), ("PREDICTING", 5))
        self.assertEqual(final["state"], AttemptState.PREDICTING.value)
        self.assertFalse(self.conn.in_transaction)
        raw = machine.runs_machine_inputs(self.conn, self.aid)
        _, ids, _ = _suite(self.conn, self.aid)
        for k in ("f2p", "p2p"):  # 点は P2 の Run だけで決まり、P1 側の失敗で変わらない
            self.assertEqual((raw[k]["passed"], raw[k]["denominator"]), (len(ids[k]), len(ids[k])))
        self.assertNotIn("maintenance", raw)
        self.assertIsNone(machine.d3_value(raw.get("maintenance")))

    def test_p1_side_infra_error_does_not_stop_freeze_or_change_points(self):
        self.check_p1_side_failure(CasesContract(p1_side_status="infra_error"))

    def test_p1_side_exception_is_logged_and_does_not_stop_freeze(self):
        with self.assertLogs("n1.specgate.service", level="ERROR"):
            self.check_p1_side_failure(CasesContract(p1_side_raises=True))

    def test_d3_is_a_fraction_from_runs_made_by_freeze_p2(self):
        # P1 では F2P 1件目が失敗、P2P は全件成功。P2 では P2P 1件目だけ失敗（新規回帰）
        self.prepare(CasesContract(p1_fail={("f2p", 0)}, p2_fail={("p2p", 0)}))
        self.freeze2(quiz_runner=FakeQuizRunner(self.original_sha()))
        raw = machine.runs_machine_inputs(self.conn, self.aid)
        _, ids, _ = _suite(self.conn, self.aid)
        n_p2p = len(ids["p2p"])
        self.assertEqual(raw["maintenance"]["f2p"].get("achieved"), 1)
        self.assertEqual(raw["maintenance"]["p2p"], {"new_regression": 1, "kept": n_p2p - 1})
        self.assertEqual(machine.d3_value(raw["maintenance"]), {"numerator": n_p2p - 1, "denominator": n_p2p})

    def test_student_response_and_screens_hide_p1_side_run_professor_sees_it(self):
        self.prepare(CasesContract(p1_fail={("f2p", 0)}, p2_fail={("p2p", 0)}))
        body = {"spec": dev_spec(2), "code_files": {"library_submission.py": P2_CODE}, "test_files": P2_TESTS}
        from unittest import mock

        from n1.runner import service as runner_service

        real = runner_service.contract_run
        mine = self.contract

        def routed(conn, **kw):  # 変異の Run などは本物の L2 に任せ、契約実行だけ差し替える
            if kw["purpose"] in ("p1_contract", "p2_contract", "f2p", "p2p"):
                return mine(conn, **kw)
            return real(conn, **kw)

        with mock.patch.object(runner_service, "contract_run", routed):
            r = self.student.post(f"/attempts/{self.aid}/freeze", json_body=body, headers=self.h("f2", 4))
        self.assertIn(r.status, (200, 202), r.text)
        p1_run = self.p1_side_runs()[0]["run_id"]
        self.assertNotIn(p1_run, r.text)
        self.assertEqual(set(r.json()["contracts"]), {"p2_contract", "f2p", "p2p"})

        def phases(page):
            import re
            return re.findall(r"<td[^>]*>\s*Part 1 \(frozen\)\s*</td>", page)

        student_page = self.student.get(f"/ui/attempts/{self.aid}").text
        prof_page = self.professor().get(f"/ui/attempts/{self.aid}").text
        student_p1 = [p for p in phases(student_page)]
        prof_p1 = [p for p in phases(prof_page)]
        # 学生の Run の一覧には P1 の行が p1_contract の1行だけ。教授には P1 側の p2_contract の行も出る
        self.assertEqual(len(prof_p1), len(student_p1) + 1)

        review = self.professor().get(f"/ui/roster/{self.aid}")
        self.assertEqual(review.status, 200, review.text)
        self.assertIn("Maintained", review.text)
        self.assertIn("New regression", review.text)
        self.assertNotIn("New regression", student_page)
        self.assertNotIn("Maintained", student_page)
