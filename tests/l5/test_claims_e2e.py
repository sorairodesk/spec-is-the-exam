"""主張の確かめを、デモの提出の流れで HTTP から通す：提出 → 凍結 → claim-check → 判定 → written_decision_checks。

a の処理（n1.grading.claims）が統合されるまでは skip する。AI は呼ばない（保存済みの結果の再生だけ）。
入力の SHA が、デモが実際に凍結する P1 の code/… から作った保存データと一致することも確かめる。
"""

import json
import unittest

from n1.api.app import Config, make_app
from n1.api.deps import COOKIE_NAME, sign_session
from n1.api.testing import Client
from n1.core import manifest
from n1.grading import claims_base as cb, rubric as rubric_mod, written
from n1.specgate import service

from l5_helpers import (
    GRADING, L5_ITEMS, L5_PREFIXES, M9, MATERIALS, REPO_ROOT, RULES, RUNNER, TempDirTest,
    head_commit, read_json, setup_oral_pending, state_of,
)
from test_claim_checks_data import BUILDER, INPUTS
from test_v2_e2e import _contract_stub, _entries, read_json_file

try:
    from n1.grading import claims
except ImportError:  # a の処理が統合されるまで
    claims = None

SECRET = b"k" * 32
DEMO = MATERIALS / "fixtures" / "demo" / "claims"
SKIP_REASON = "n1.grading.claims がまだない（担当 a の処理の統合後に動く）"


class ClaimCheckE2ETest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.app = make_app(Config(data_dir=self.tmp / "data", secret=SECRET))
        self.conn = c = self.app.ctx.connect()
        self.addCleanup(c.close)
        c.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('p1','Prof','professor','demo')")
        c.execute("INSERT INTO courses(course_id, title, class_size_frozen) VALUES ('c1','C',1)")
        c.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','p1','professor')")
        c.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('s1','s1','student','demo')")
        c.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','s1','student')")
        body = manifest.build(entries=_entries(), rules=RULES, m9=M9, grading=GRADING, runner=RUNNER)
        manifest.register(c, exam_version_id="ev1", course_id="c1", manifest=body, selected_card="C2")
        manifest.approve(c, "ev1", "p1", resolver=manifest.GitResolver(REPO_ROOT, head_commit()),
                         required_items=L5_ITEMS, required_prefixes=L5_PREFIXES)
        c.execute("INSERT INTO attempts(attempt_id, course_id, exam_version_id, student_id, state, revision)"
                  " VALUES ('a1','c1','ev1','s1','DRAFT',0)")
        student = self.client("s1")
        r = student.post("/attempts/a1/draft", json_body={"fields": {"purpose": "Library loans"}},
                         headers={"X-Request-Id": "d0", "If-Match": "0"})
        self.assertEqual(r.status, 200, r.text)
        written.submit_answer(c, "a1", "stack_rationale",
                              {"body": (DEMO / "stack-rationale.txt").read_text(encoding="utf-8")},
                              actor_id="s1", request_id="w1", expected_revision=1)
        decision = json.loads((DEMO / "decision.json").read_text(encoding="utf-8"))["decision"]
        r = student.post("/attempts/a1/decisions", json_body=decision, headers={"X-Request-Id": "d1", "If-Match": "1"})
        self.assertEqual(r.status, 201, r.text)
        # デモの「Demo: use the stored artifact」と同じ凍結（保存した生成物の再生）
        service.freeze(c, "a1", actor_id="s1", request_id="f1", expected_revision=1,
                       spec_json=read_json_file(MATERIALS / "fixtures" / "dev" / "spec-1.json"),
                       store=self.app.ctx.evidence, contract_run=_contract_stub, use_stored_artifact=True)
        setup_oral_pending(c, "a1", "s1")
        self.n = 0

    def client(self, user_id):
        c = Client(self.app)
        c.cookies[COOKIE_NAME] = sign_session(SECRET, user_id)
        return c

    def post(self, path, body, *, rev=6):
        self.n += 1
        return self.client("p1").post(path, json_body=body, headers={"X-Request-Id": f"r{self.n}", "If-Match": str(rev)})

    def written_score(self, item_id):
        manifest_doc = manifest.get_exam_version(self.conn, "ev1").manifest
        status = written.written_status(self.conn, "a1", manifest_doc, rubric_mod.load(manifest_doc, None))
        return status[item_id]["score"]

    def test_frozen_snapshot_builds_the_saved_input(self):
        """デモの凍結が作った P1 の snapshot から作る入力の SHA が、保存データのファイル名と一致する（a の処理は要らない）。"""
        from n1.specgate import m3
        snap = m3.find_snapshot(self.conn, "a1", "P1")
        code = m3.read_snapshot(self.app.ctx.evidence, snap)[1]
        self.assertEqual(sorted(code), ["code/library_submission.py"])
        for item_id in ("stack_rationale", "design_intent"):
            answer = written.latest_answer(self.conn, "a1", item_id)["body"]
            check_input = cb.build_input(item_id, cb.QUESTIONS[item_id], answer, code)
            self.assertEqual(cb.input_sha256(check_input), cb.input_sha256(INPUTS[item_id]), item_id)
            self.assertTrue((MATERIALS / "grading" / "claim-checks" / f"{cb.input_sha256(check_input)}.json").is_file())

    @unittest.skipIf(claims is None, SKIP_REASON)
    def test_frozen_input_matches_the_saved_results(self):
        """凍結した P1 の入力から作った SHA が、保存データのファイル名と一致する（1ファイルでも違うと判定なしになる）。"""
        for item_id in ("stack_rationale", "design_intent"):
            result = self.post(f"/attempts/a1/written/{item_id}/claim-check", {})
            self.assertEqual(result.status, 201, result.text)
            body = result.json()
            self.assertEqual(body["outcome"], "ok", body)
            self.assertEqual(body["input_sha256"], cb.input_sha256(INPUTS[item_id]))
            self.assertEqual(body["mode"], "replay")

    @unittest.skipIf(claims is None, SKIP_REASON)
    def test_check_decision_and_scores(self):
        before = self.written_score("stack_rationale")
        result = self.post("/attempts/a1/written/stack_rationale/claim-check", {})
        self.assertEqual(result.status, 201, result.text)
        check = result.json()
        verdicts = {c["claim"]: c["verdict"] for c in check["claims"]}
        self.assertIn("contradicted", verdicts.values())
        self.assertIn("supported", verdicts.values())
        self.assertIn("unverifiable", verdicts.values())
        lies = [c for c in check["claims"] if "SQLite" in c["claim"]]
        self.assertTrue(lies and all(c["verdict"] != "supported" for c in lies))
        self.assertEqual(self.written_score("stack_rationale"), before)  # 判定だけでは点は動かない
        self.assertEqual(state_of(self.conn, "a1"), ("ORAL_PENDING", 6))

        review = self.client("p1").get("/attempts/a1/review").json()
        item = next(i for i in review["items"] if i["item_id"] == "stack_rationale")
        self.assertEqual(item["claim_check"]["result_sha256"], check["result_sha256"])
        self.assertEqual(review["claim_check_mode"], "replay")

        # 教授がこの判定を見て決める。キーつきと、キーなし（design_intent）で、同じ choice は同じ点になる
        keyed = self.post("/attempts/a1/written/stack_rationale/decision",
                          {"choice": "right", "claim_check_sha256": check["result_sha256"]})
        self.assertIn(keyed.status, (200, 201), keyed.text)
        plain = self.post("/attempts/a1/written/design_intent/decision", {"choice": "right"})
        self.assertIn(plain.status, (200, 201), plain.text)
        self.assertEqual(self.written_score("stack_rationale"), self.written_score("design_intent"))
        rows = self.conn.execute("SELECT item_id, choice, claim_check_sha256 FROM written_decision_checks"
                                 " WHERE attempt_id='a1'").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("stack_rationale", "right", check["result_sha256"])])


if __name__ == "__main__":
    unittest.main()
