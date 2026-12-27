"""L3 の HTTP（routes_spec）: ゲート、判断ログ、生成ガードと再生、P1 凍結、期待値を出さないこと。"""

from __future__ import annotations

import json
import unittest

from l3helpers import MATERIALS, REPLAY_DIR, TempDirTest, dev_spec, load_json
from n1.api.app import Config, make_app
from n1.api.testing import Client
from n1.core import canonical, db
from n1.generation import ReplayProvider

DRAFT = {"schema": "n1.spec/v1", "fields": {"purpose": "貸出期間を管理する", "io": "", "classes": "", "acceptance": "", "tradeoffs": ""}}
DECISION = {"reason": "R3 の期間を一箇所で変えたい", "rejected_alternative": "画面にも14日を直書きする案", "cost": "専用の方針クラスが1つ増える"}
CODE = {"library_submission.py": "def borrow(state, copy_id, user_id, borrowed_on):\n    raise NotImplementedError\n"}
TESTS = {"test_library.py": "def test_placeholder():\n    assert True\n"}


class SpyProvider(ReplayProvider):
    """生成に渡った入力を記録する（再生データは tests/l3/replay）。"""

    def __init__(self):
        super().__init__(REPLAY_DIR)
        self.calls = []

    def generate(self, spec_json, *, attempt_id, phase, request_id):
        self.calls.append({"spec_json": spec_json, "attempt_id": attempt_id, "phase": phase, "request_id": request_id})
        return super().generate(spec_json, attempt_id=attempt_id, phase=phase, request_id=request_id)


class RoutesTestBase(TempDirTest):
    def setUp(self):
        super().setUp()
        self.app = make_app(Config(data_dir=self.tmp / "data", secret=b"k" * 32))
        self.spy = SpyProvider()
        self.app.ctx.generation_provider = self.spy
        self.student = Client(self.app)
        self.info = self.student.get("/demo/login?role=student").json()
        self.aid = self.info["attempt_id"]

    def h(self, req, rev):
        return {"X-Request-Id": req, "If-Match": str(rev)}

    def draft(self):
        r = self.student.post(f"/attempts/{self.aid}/draft", json_body=DRAFT, headers=self.h("draft", 0))
        self.assertEqual(r.status, 200, r.text)
        return r.json()

    def professor(self):
        prof = Client(self.app)
        prof.cookies = dict(self.student.cookies)
        r = prof.get("/demo/switch?role=professor")
        self.assertEqual(r.status, 200, r.text)
        return prof

    def stranger(self):
        other = Client(self.app)
        other.get("/demo/login?role=student")
        return other

    def decide(self, req="d1", rev=1, body=DECISION, client=None):
        return (client or self.student).post(f"/attempts/{self.aid}/decisions", json_body=body, headers=self.h(req, rev))

    def generate(self, req="g1", rev=1, spec=None, client=None):
        return (client or self.student).post(
            f"/attempts/{self.aid}/generate", json_body={"spec": spec or dev_spec(1)}, headers=self.h(req, rev))

    def freeze(self, req="f1", rev=1, spec=None, client=None):
        body = {"spec": spec or dev_spec(1), "code_files": CODE, "test_files": TESTS}
        return (client or self.student).post(f"/attempts/{self.aid}/freeze", json_body=body, headers=self.h(req, rev))

    def rows(self, sql, *params):
        conn = db.connect(self.app.ctx.db_path)
        try:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()


class RouterLoadedTest(RoutesTestBase):
    def test_router_is_loaded_by_app(self):
        r = self.student.post(f"/attempts/{self.aid}/gate", json_body={"spec": dev_spec(1)})
        self.assertEqual(r.status, 200, r.text)


class GatePreviewTest(RoutesTestBase):
    def test_preview_returns_rules_and_label_without_recording(self):
        self.draft()
        r = self.student.post(f"/attempts/{self.aid}/gate", json_body={"spec": dev_spec(2)})
        self.assertEqual(r.status, 200, r.text)
        body = r.json()
        self.assertEqual(body["label"], "Format gate, not a grade.")
        self.assertFalse(body["recorded"])
        self.assertEqual(body["phase"], "p1")
        self.assertEqual(len(body["rules"]), 14)
        self.assertEqual(self.rows("SELECT * FROM gate_runs"), [])

    def test_preview_rejects_bad_spec_and_strangers(self):
        self.assertEqual(self.student.post(f"/attempts/{self.aid}/gate", json_body={"spec": []}).status, 422)
        self.assertEqual(self.stranger().post(f"/attempts/{self.aid}/gate", json_body={"spec": dev_spec(1)}).status, 403)
        self.assertEqual(Client(self.app).post(f"/attempts/{self.aid}/gate", json_body={"spec": dev_spec(1)}).status, 401)

    def test_draft_state_defaults_to_draft_phase(self):
        body = self.student.post(f"/attempts/{self.aid}/gate", json_body={"spec": DRAFT}).json()
        self.assertEqual(body["phase"], "draft")


class DecisionRoutesTest(RoutesTestBase):
    def test_decision_needs_authoring_and_owner(self):
        self.assertEqual(self.decide(rev=0).status, 409)  # DRAFT
        self.draft()
        self.assertEqual(self.decide(client=self.stranger()).status, 403)
        self.assertEqual(self.decide(client=self.professor()).status, 403)

    def test_decision_is_recorded_with_server_time(self):
        self.draft()
        r = self.decide(body={**DECISION, "server_time_utc": "1999-01-01T00:00:00Z"})
        self.assertEqual(r.status, 201, r.text)
        body = r.json()
        self.assertEqual(body["phase"], "P1")
        self.assertEqual(body["requirement_refs"], ["R3"])
        self.assertNotEqual(body["server_time_utc"], "1999-01-01T00:00:00Z")
        rows = self.rows("SELECT * FROM decisions WHERE attempt_id=?", self.aid)
        self.assertEqual(len(rows), 1)
        self.assertEqual(json.loads(rows[0]["requirement_refs"]), ["R3"])
        # 状態と revision は変わらない
        att = self.student.get(f"/attempts/{self.aid}").json()["attempt"]
        self.assertEqual((att["state"], att["revision"]), ("AUTHORING", 1))

    def test_decision_replay_and_conflicts(self):
        self.draft()
        first = self.decide()
        again = self.decide()
        self.assertEqual(again.status, 200)
        self.assertEqual(again.header("Idempotent-Replay"), "true")
        self.assertEqual(again.json()["decision_id"], first.json()["decision_id"])
        self.assertEqual(len(self.rows("SELECT * FROM decisions")), 1)
        self.assertEqual(self.decide(body={**DECISION, "cost": "別の代償"}).status, 409)  # 本文違いの再送
        self.assertEqual(self.decide(req="d2", rev=0).status, 409)  # 版違い

    def test_incomplete_or_empty_alternative_is_422(self):
        self.draft()
        self.assertEqual(self.decide(body={"reason": "R3 のため"}).status, 422)
        self.assertEqual(self.decide(req="d2", body={**DECISION, "rejected_alternative": "なし"}).status, 422)
        self.assertEqual(self.decide(req="d3", body={**DECISION, "reason": "理由だけ"}).status, 422)
        self.assertEqual(self.rows("SELECT * FROM decisions"), [])
        self.assertEqual(self.student.post(f"/attempts/{self.aid}/decisions", json_body=DECISION).status, 422)

    def test_check_reports_without_saving(self):
        self.draft()
        r = self.student.post(f"/attempts/{self.aid}/decisions/check", json_body={"reason": "R3"})
        self.assertEqual(r.status, 200)
        self.assertEqual(r.json()["missing_fields"], ["rejected_alternative", "cost"])
        self.assertFalse(r.json()["complete"])
        self.assertEqual(self.rows("SELECT * FROM decisions"), [])

    def test_professor_can_list(self):
        self.draft()
        self.decide()
        r = self.professor().get(f"/attempts/{self.aid}/decisions")
        self.assertEqual(r.status, 200)
        self.assertEqual(len(r.json()["decisions"]), 1)
        self.assertEqual(self.stranger().get(f"/attempts/{self.aid}/decisions").status, 403)


class GenerationRoutesTest(RoutesTestBase):
    def test_generation_is_blocked_before_draft(self):
        self.assertEqual(self.generate(rev=0).status, 409)
        self.assertEqual(self.spy.calls, [])

    def test_generation_forbidden_for_non_owner(self):
        self.draft()
        self.assertEqual(self.generate(client=self.stranger()).status, 403)
        self.assertEqual(self.generate(client=self.professor()).status, 403)
        self.assertEqual(self.spy.calls, [])

    def test_generation_replays_and_marks_is_replay(self):
        self.draft()
        r = self.generate()
        self.assertEqual(r.status, 201, r.text)
        body = r.json()
        self.assertTrue(body["is_replay"])
        self.assertEqual(body["provider"], "replay")
        self.assertEqual(body["replay_id"], "test-replay-dev1")
        self.assertIn("Replayed", body["label"])
        rows = self.rows("SELECT * FROM generation_artifacts WHERE attempt_id=?", self.aid)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["is_replay"], rows[0]["provider"], rows[0]["artifact_sha"]), (1, "replay", body["artifact_sha"]))
        listed = self.student.get(f"/attempts/{self.aid}/generations").json()["generations"]
        self.assertTrue(listed[0]["is_replay"])

    def test_generation_input_is_only_the_spec(self):
        self.draft()
        spec = dev_spec(1)
        self.generate(spec=spec)
        self.assertEqual(len(self.spy.calls), 1)
        call = self.spy.calls[0]
        self.assertEqual(call["spec_json"], spec)
        self.assertEqual(call["phase"], "P1")
        self.assertEqual(set(call), {"spec_json", "attempt_id", "phase", "request_id"})

    def test_generation_replay_of_request_does_not_duplicate(self):
        self.draft()
        a = self.generate()
        b = self.generate()
        self.assertEqual(b.header("Idempotent-Replay"), "true")
        self.assertEqual(a.json()["artifact_id"], b.json()["artifact_id"])
        self.assertEqual(len(self.spy.calls), 1)
        self.assertEqual(len(self.rows("SELECT * FROM generation_artifacts")), 1)

    def test_generation_needs_headers(self):
        self.draft()
        r = self.student.post(f"/attempts/{self.aid}/generate", json_body={"spec": dev_spec(1)})
        self.assertEqual(r.status, 422)

    def test_generation_blocked_after_freeze(self):
        self.draft()
        self.decide()
        self.assertEqual(self.freeze().status, 200)
        self.assertEqual(self.generate(rev=2).status, 409)

    def test_no_replay_data_is_503_and_not_recorded(self):
        self.app.ctx.generation_provider = ReplayProvider(self.tmp / "empty")
        self.draft()
        r = self.generate()
        self.assertEqual(r.status, 503)
        self.assertEqual(self.rows("SELECT * FROM generation_artifacts"), [])
        self.assertEqual(self.rows("SELECT * FROM idempotency WHERE request_id='g1'"), [])


class FreezeTest(RoutesTestBase):
    def test_freeze_requires_p1_decision(self):
        self.draft()
        r = self.freeze()
        self.assertEqual(r.status, 409, r.text)
        self.assertEqual(self.rows("SELECT * FROM snapshots WHERE phase='P1'"), [])
        self.assertEqual(self.rows("SELECT * FROM gate_runs"), [])

    def test_freeze_writes_snapshot_gate_run_and_moves_to_frozen(self):
        self.draft()
        self.decide()
        r = self.freeze()
        self.assertEqual(r.status, 200, r.text)
        body = r.json()
        self.assertEqual((body["state"], body["revision"]), ("FROZEN", 2))
        self.assertEqual(body["spec_sha"], canonical.sha256(dev_spec(1)))
        snap = self.rows("SELECT * FROM snapshots WHERE attempt_id=? AND phase='P1'", self.aid)[0]
        self.assertEqual(snap["snapshot_id"], body["snapshot_id"])
        self.assertEqual((snap["code_sha"], snap["student_test_sha"]), (body["code_sha"], body["student_test_sha"]))
        gate = self.rows("SELECT * FROM gate_runs WHERE attempt_id=?", self.aid)
        self.assertEqual(len(gate), 1)
        self.assertEqual(gate[0]["snapshot_id"], body["snapshot_id"])
        self.assertEqual((gate[0]["format_rate_num"], gate[0]["format_rate_den"]), (10, 10))
        store = self.app.ctx.evidence
        self.assertEqual(store.read("refs/attempts/%s/P1" % self.aid, "spec.json"), canonical.dumps(dev_spec(1)))
        self.assertEqual(store.read(body["git_commit"], "code/library_submission.py"), CODE["library_submission.py"].encode())
        runs = self.student.get(f"/attempts/{self.aid}/gate_runs").json()["gate_runs"]
        self.assertEqual(runs[0]["phase"], "P1")
        page = self.student.get(f"/attempts/{self.aid}/gate.html")
        self.assertEqual(page.status, 200)
        self.assertIn("Format gate, not a grade.", page.text)

    def test_freeze_is_idempotent_and_state_checked(self):
        self.draft()
        self.decide()
        a = self.freeze()
        b = self.freeze()
        self.assertEqual(b.header("Idempotent-Replay"), "true")
        self.assertEqual(a.json()["snapshot_id"], b.json()["snapshot_id"])
        self.assertEqual(self.freeze(req="f2", rev=2).status, 409)  # FROZEN から再凍結はできない

    def test_freeze_rejects_duplicate_ids_but_not_ambiguity(self):
        self.draft()
        self.decide()
        dup = dev_spec(1)
        dup["requirements"].append(dict(dup["requirements"][0]))
        self.assertEqual(self.freeze(spec=dup).status, 422)
        vague = dev_spec(1)
        vague["fields"]["purpose"] += "必要に応じて適切に扱う。"
        r = self.freeze(req="f2", spec=vague)
        self.assertEqual(r.status, 200, r.text)
        f06 = next(x for x in r.json()["gate"]["rules"] if x["rule_id"] == "F06")
        self.assertEqual(f06["status"], "flag")

    def test_freeze_by_other_users_is_forbidden(self):
        self.draft()
        self.decide()
        self.assertEqual(self.freeze(client=self.stranger()).status, 403)
        self.assertEqual(self.freeze(client=self.professor()).status, 403)

    def test_freeze_rejects_missing_files(self):
        self.draft()
        self.decide()
        r = self.student.post(f"/attempts/{self.aid}/freeze", json_body={"spec": dev_spec(1), "code_files": {}, "test_files": TESTS}, headers=self.h("f1", 1))
        self.assertEqual(r.status, 422)


class NoHiddenValuesTest(RoutesTestBase):
    """L3 の応答と生成入力に、L0 の非公開の期待値・鍵の中身が入らないこと。"""

    def _hidden_markers(self):
        index = load_json(MATERIALS / "expected" / "g2" / "index.v2.json")
        markers = {"answer_key", "x_evidence", "expected/g2", index["answer_key_version"]}
        for c in index["cases"]:
            if c["kind"] != "gate_rule":
                markers.add(c["case_id"])
                markers.add(c["sha256"])
        return markers

    def test_responses_and_generation_input_have_no_hidden_values(self):
        self.draft()
        self.decide()
        texts = [
            self.student.post(f"/attempts/{self.aid}/gate", json_body={"spec": dev_spec(3)}).text,
            self.generate().text,
            self.student.get(f"/attempts/{self.aid}/decisions").text,
            self.freeze(rev=1).text,
            self.student.get(f"/attempts/{self.aid}/gate_runs").text,
            self.student.get(f"/attempts/{self.aid}/gate.html").text,
            self.student.get(f"/attempts/{self.aid}/generations").text,
            json.dumps(self.spy.calls, ensure_ascii=False),
        ]
        for marker in self._hidden_markers():
            for i, text in enumerate(texts):
                with self.subTest(marker=marker, response=i):
                    self.assertNotIn(marker, text)


if __name__ == "__main__":
    unittest.main()
