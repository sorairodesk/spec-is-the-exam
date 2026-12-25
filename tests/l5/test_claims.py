"""記述の「主張の確かめ」（AI の判定）：保存、再送、権限、状態、失敗、古い判定、判定との結び付き。

AI は呼ばない。checker は偽のもので、保存済みの結果の再生は一時フォルダで確かめる。
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

from n1.api.app import Config, make_app
from n1.api.deps import COOKIE_NAME, sign_session
from n1.api.testing import Client
from n1.contracts import Forbidden, InvalidRequest, RevisionConflict, StateConflict
from n1.core import manifest
from n1.grading import claims, review, written
from n1.grading import claims_base as cb
from n1.specgate import service

from l5_helpers import (GRADING, L5_ITEMS, L5_PREFIXES, M9, REPO_ROOT, RULES, RUNNER, TempDirTest, add_frozen_attempt,
                        head_commit, setup_oral_pending, stub_machine_inputs)
from test_v2_e2e import (ANSWER_FILE, DECISION, SECRET, _contract_stub, _entries, read_json_file)
from l5_helpers import MATERIALS

CODE = "def borrow(book):\n    LOAN_DAYS = 14\n    return LOAN_DAYS\n"
SPEC = MATERIALS / "fixtures" / "dev" / "spec-1.json"


def good_output(check_input, verdict="supported", quote_line=2):
    answer = check_input["answer"]
    target = next(f for f in check_input["files"] if f["path"].endswith("library_submission.py"))
    text = target["text"].split("\n")[quote_line - 1]
    return {"claims": [{"claim": "c", "answer_quote": answer.split("\n")[0][:30], "verdict": verdict, "reason": "r",
                        "evidence": [{"file": target["path"], "line": quote_line, "quote": text.strip()}]}]}


class Fake:
    """偽の checker。呼び出しの入力と、呼んだときに取引の中だったかを残す。"""

    def __init__(self, conn, make=None, exc=None):
        self.conn, self.make, self.exc, self.inputs, self.in_tx = conn, make or good_output, exc, [], []

    def __call__(self, check_input):
        self.inputs.append(check_input)
        self.in_tx.append(self.conn.in_transaction)
        if self.exc is not None:
            raise self.exc
        return {"mode": "replay", "model": "claude-opus-test", "generated_at_utc": "2026-12-25T04:00:00Z",
                "output": self.make(check_input)}


class ClaimBase(TempDirTest):
    def setUp(self):
        super().setUp()
        self.app = make_app(Config(data_dir=self.tmp / "data", secret=SECRET))
        self.conn = c = self.app.ctx.connect()
        self.addCleanup(c.close)
        c.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('p1','教授','professor','demo')")
        c.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('p9','他の教授','professor','demo')")
        c.execute("INSERT INTO courses(course_id, title, class_size_frozen) VALUES ('c1','C',1)")
        c.execute("INSERT INTO courses(course_id, title, class_size_frozen) VALUES ('c9','C9',0)")
        c.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','p1','professor')")
        c.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c9','p9','professor')")
        c.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('s1','s1','student','demo')")
        c.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','s1','student')")
        body = manifest.build(entries=_entries(), rules=RULES, m9=M9, grading=GRADING, runner=RUNNER)
        manifest.register(c, exam_version_id="ev1", course_id="c1", manifest=body, selected_card="C2")
        manifest.approve(c, "ev1", "p1", resolver=manifest.GitResolver(REPO_ROOT, head_commit()),
                         required_items=L5_ITEMS, required_prefixes=L5_PREFIXES)
        c.execute("INSERT INTO attempts(attempt_id, course_id, exam_version_id, student_id, state, revision)"
                  " VALUES ('a1','c1','ev1','s1','DRAFT',0)")
        student = Client(self.app)
        student.cookies[COOKIE_NAME] = sign_session(SECRET, "s1")
        r = student.post("/attempts/a1/draft", json_body={"fields": {"purpose": "図書館の貸出を管理する"}},
                         headers={"X-Request-Id": "d0", "If-Match": "0"})
        self.assertEqual(r.status, 200, r.text)
        self.answer = ANSWER_FILE.read_text(encoding="utf-8")
        written.submit_answer(c, "a1", "stack_rationale", {"body": self.answer}, actor_id="s1",
                              request_id="w1", expected_revision=1)
        r = student.post("/attempts/a1/decisions", json_body=DECISION, headers={"X-Request-Id": "d1", "If-Match": "1"})
        self.assertEqual(r.status, 201, r.text)
        service.freeze_p1(
            c, "a1", actor_id="s1", request_id="f1", expected_revision=1, spec_json=read_json_file(SPEC),
            code_files={"library_submission.py": CODE, "helper.py": "X = 1\n"},
            test_files={"test_a.py": "def test_secret_student_test():\n    pass\n"},
            store=self.app.ctx.evidence, contract_run=_contract_stub,
        )
        setup_oral_pending(c, "a1", "s1")  # ORAL_PENDING、revision 6
        self.n = 0

    def rid(self):
        self.n += 1
        return f"req-{self.n}"

    def run_check(self, checker, *, item="stack_rationale", actor="p1", rev=6, rid=None, mode="replay", attempt="a1"):
        return claims.run_check(self.conn, attempt, item, {}, actor_id=actor, request_id=rid or self.rid(),
                                expected_revision=rev, store=self.app.ctx.evidence, checker=checker, mode=mode)

    def decide(self, body, rev=6, rid=None):
        return written.record_decision(self.conn, "a1", "stack_rationale", body, actor_id="p1",
                                       request_id=rid or self.rid(), expected_revision=rev)

    def points(self):
        view = review.review_view(self.conn, "a1", machine_inputs=stub_machine_inputs)
        return [(i["item_id"], i["points"]) for i in view["items"]], view

    def count(self, table="claim_checks"):
        return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


class RunCheckTest(ClaimBase):
    def test_ok_is_saved_replayed_and_does_not_change_points(self):
        before, _ = self.points()
        fake = Fake(self.conn)
        result, replayed = self.run_check(fake, rid="r1")
        self.assertFalse(replayed)
        self.assertEqual((result["outcome"], result["mode"], result["model"]), ("ok", "replay", "claude-opus-test"))
        claim = result["claims"][0]
        self.assertEqual((claim["verdict"], claim["model_verdict"], claim["downgrade_reasons"]), ("supported", "supported", []))
        self.assertEqual(claim["evidence"][0]["quote"], "    LOAN_DAYS = 14")  # コードの行そのもの（字下げつき）
        body = {k: v for k, v in result.items() if k != "result_sha256"}
        self.assertEqual(result["result_sha256"], __import__("n1.core.canonical", fromlist=["x"]).sha256(body))
        again, replayed = self.run_check(fake, rid="r1")
        self.assertTrue(replayed)
        self.assertEqual(again, result)
        self.assertEqual((self.count(), len(fake.inputs)), (1, 1))
        self.assertEqual(self.points()[0], before)
        self.assertEqual(claims.latest_check(self.conn, "a1", "stack_rationale"), result)

    def test_input_has_only_p1_code_and_checker_runs_outside_transaction(self):
        fake = Fake(self.conn)
        self.run_check(fake)
        files = fake.inputs[0]["files"]
        self.assertEqual([f["path"] for f in files], ["code/helper.py", "code/library_submission.py"])
        self.assertNotIn("secret_student_test", json.dumps(fake.inputs[0]))
        self.assertEqual(fake.in_tx, [False])

    def test_invented_quote_is_downgraded(self):
        def make(ci):
            out = good_output(ci)
            out["claims"][0]["evidence"][0]["quote"] = "    LOAN_DAYS = 99"
            return out
        result, _ = self.run_check(Fake(self.conn, make))
        claim = result["claims"][0]
        self.assertEqual((claim["verdict"], claim["model_verdict"]), ("unverifiable", "supported"))
        self.assertEqual((claim["downgrade_reasons"], claim["dropped_evidence"], claim["evidence"]),
                         (["evidence_not_found"], 1, []))

    def test_failures_become_unavailable_without_leaking(self):
        cases = [
            (claims.ClaimCheckError("no_saved_result"), "no_saved_result"),
            (claims.ClaimCheckError("weird"), "failed"),
            (RuntimeError("/home/secret/path exploded"), "failed"),
            (TimeoutError("slow"), "timeout"),
        ]
        for i, (exc, reason) in enumerate(cases):
            with self.subTest(reason=reason, i=i):
                result, _ = self.run_check(Fake(self.conn, exc=exc))
                self.assertEqual((result["outcome"], result["reason"], result["claims"], result["model"]),
                                 ("unavailable", reason, [], None))
                self.assertNotIn("secret", json.dumps(result))
        result, _ = self.run_check(Fake(self.conn, make=lambda ci: {"nope": 1}))
        self.assertEqual((result["outcome"], result["reason"]), ("unavailable", "bad_output"))
        broken = Fake(self.conn, make=lambda ci: {"claims": [{**good_output(ci)["claims"][0], "reason": "\ud800"}]})
        result, _ = self.run_check(broken)
        self.assertEqual((result["outcome"], result["reason"]), ("unavailable", "bad_output"))
        self.assertEqual(self.count(), 6)

    def test_too_large_input_is_unavailable(self):
        orig = cb.MAX_INPUT_BYTES
        cb.MAX_INPUT_BYTES = 100
        self.addCleanup(setattr, cb, "MAX_INPUT_BYTES", orig)
        fake = Fake(self.conn)
        result, _ = self.run_check(fake)
        self.assertEqual((result["outcome"], result["reason"], fake.inputs), ("unavailable", "input_too_large", []))

    def test_unavailable_does_not_block_decision_or_change_points(self):
        self.run_check(Fake(self.conn, exc=RuntimeError("x")))
        self.decide({"choice": "right"})
        self.assertEqual(self.points()[1]["items"][0]["points"] is not None, True)
        self.assertEqual(written.latest_decision(self.conn, "a1", "stack_rationale")["claim_check_sha256"], None)

    def test_permissions_and_inputs(self):
        for actor in ("s1", "p9"):
            with self.subTest(actor=actor), self.assertRaises(Forbidden):
                self.run_check(Fake(self.conn), actor=actor)
        with self.assertRaises(InvalidRequest):
            self.run_check(Fake(self.conn), item="nope")
        with self.assertRaises(InvalidRequest):
            claims.run_check(self.conn, "a1", "stack_rationale", {"x": 1}, actor_id="p1", request_id="z",
                             expected_revision=6, store=self.app.ctx.evidence, checker=Fake(self.conn))
        with self.assertRaises(RevisionConflict):
            self.run_check(Fake(self.conn), rev=5)
        with self.assertRaises(StateConflict):
            self.run_check(Fake(self.conn), mode="off")
        with self.assertRaises(ValueError):
            self.run_check(Fake(self.conn), mode="live")
        self.assertEqual(self.count(), 0)

    def test_state_conditions(self):
        for state in ("DRAFT", "AUTHORING", "FINAL"):
            with self.subTest(state=state):
                self.conn.execute("UPDATE attempts SET state=? WHERE attempt_id='a1'", (state,))
                with self.assertRaises(StateConflict):
                    self.run_check(Fake(self.conn))
        self.assertEqual(self.count(), 0)

    def test_no_answer_is_409(self):
        add_frozen_attempt(self.conn, "a2", "s1")
        with self.assertRaises(StateConflict):
            self.run_check(Fake(self.conn), attempt="a2", rev=2)

    def test_changed_answer_makes_check_stale(self):
        result, _ = self.run_check(Fake(self.conn))
        self.conn.execute("INSERT INTO written_answers(attempt_id, item_id, body, body_sha256, submitted_at)"
                          " VALUES ('a1','stack_rationale','new text',?,'2026-12-25T00:00:00Z')", (written.text_sha256("new text"),))
        self.assertIsNone(claims.latest_check(self.conn, "a1", "stack_rationale"))
        self.assertIsNone(self.points()[1]["items"][0]["claim_check"])

    def test_changed_snapshot_makes_check_stale(self):
        self.run_check(Fake(self.conn))
        orig = claims._current_p1
        claims._current_p1 = lambda conn, attempt_id: {"snapshot_id": "other", "code_sha": "f" * 64}
        self.addCleanup(setattr, claims, "_current_p1", orig)
        self.assertIsNone(claims.latest_check(self.conn, "a1", "stack_rationale"))


    def test_read_checked_code_returns_code_only_for_a_matching_check(self):
        store = self.app.ctx.evidence
        self.assertIsNone(claims.read_checked_code(self.conn, "a1", "stack_rationale", store))  # 結果がまだない
        self.run_check(Fake(self.conn))
        before = self.count()
        files = claims.read_checked_code(self.conn, "a1", "stack_rationale", store)
        self.assertTrue(files and all(path.startswith("code/") for path in files))
        self.assertIn("    LOAN_DAYS = 14", "\n".join(files.values()))
        self.assertEqual(self.count(), before)  # 読むだけで何も書かない
        self.conn.execute("INSERT INTO written_answers(attempt_id, item_id, body, body_sha256, submitted_at)"
                          " VALUES ('a1','stack_rationale','new text',?,'2026-12-25T00:00:00Z')", (written.text_sha256("new text"),))
        self.assertIsNone(claims.read_checked_code(self.conn, "a1", "stack_rationale", store))  # 答えが変わったら読まない


class DecisionLinkTest(ClaimBase):
    def test_matching_sha_is_recorded_and_returned(self):
        result, _ = self.run_check(Fake(self.conn))
        sha = result["result_sha256"]
        resp, _ = self.decide({"choice": "partly", "claim_check_sha256": sha})
        self.assertEqual(resp["claim_check_sha256"], sha)
        row = self.conn.execute("SELECT choice, claim_check_sha256, decided_at FROM written_decision_checks").fetchone()
        self.assertEqual((row["choice"], row["claim_check_sha256"], row["decided_at"]), ("partly", sha, resp["decided_at"]))
        self.assertEqual(written.latest_decision(self.conn, "a1", "stack_rationale")["claim_check_sha256"], sha)
        self.assertEqual(self.decide({"choice": "partly", "claim_check_sha256": sha}, rid="again")[1], False)

    def test_mismatch_stale_and_bad_form(self):
        result, _ = self.run_check(Fake(self.conn))
        for bad in ("0" * 64, None):
            with self.subTest(bad=bad), self.assertRaises(StateConflict):
                self.decide({"choice": "right", "claim_check_sha256": bad} if bad else {"choice": "right", "claim_check_sha256": "0" * 64})
        for bad in ("ABC", "A" * 64, 5):
            with self.subTest(bad=bad), self.assertRaises(InvalidRequest):
                self.decide({"choice": "right", "claim_check_sha256": bad})
        # 答えが変わった後は、古い判定を見て決めたことにできない
        self.conn.execute("INSERT INTO written_answers(attempt_id, item_id, body, body_sha256, submitted_at)"
                          " VALUES ('a1','stack_rationale','new','%s','2026-12-25T00:00:00Z')" % written.text_sha256("new"))
        with self.assertRaises(StateConflict):
            self.decide({"choice": "right", "claim_check_sha256": result["result_sha256"]})
        self.assertEqual((self.count("written_decisions"), self.count("written_decision_checks")), (0, 0))

    def test_decision_without_key_is_as_before(self):
        resp, _ = self.decide({"choice": "right"})
        self.assertNotIn("claim_check_sha256", resp)
        self.assertEqual(self.count("written_decision_checks"), 0)


class ReplayCheckerTest(ClaimBase):
    def saved(self, directory, **over):
        ci = None

        class Spy:
            def __call__(s, check_input):
                nonlocal ci
                ci = check_input
                raise claims.ClaimCheckError("no_saved_result")
        self.run_check(Spy())
        doc = {"schema": cb.SCHEMA, "item_id": "stack_rationale", "input_sha256": cb.input_sha256(ci),
               "model": "claude-opus-x", "generated_at_utc": "2026-12-25T04:00:00Z", "prompt_sha256": "0" * 64,
               "output": good_output(ci)}
        doc.update(over)
        (Path(directory) / f"{cb.input_sha256(ci)}.json").write_text(json.dumps(doc), encoding="utf-8")

    def test_replay_from_directory(self):
        with tempfile.TemporaryDirectory() as d:
            empty, _ = self.run_check(claims.replay_checker(Path(d)))
            self.assertEqual((empty["outcome"], empty["reason"]), ("unavailable", "no_saved_result"))
            self.saved(d)
            ok, _ = self.run_check(claims.replay_checker(Path(d)))
            self.assertEqual((ok["outcome"], ok["model"]), ("ok", "claude-opus-x"))

    def test_saved_file_with_wrong_item_is_bad_output(self):
        with tempfile.TemporaryDirectory() as d:
            self.saved(d, item_id="design_intent")
            result, _ = self.run_check(claims.replay_checker(Path(d)))
            self.assertEqual((result["outcome"], result["reason"]), ("unavailable", "bad_output"))


class HttpTest(ClaimBase):
    def setUp(self):
        super().setUp()
        self.fake = Fake(self.conn)
        self.app.ctx.config.claim_checker = self.fake

    def post(self, user, path, body, rid, rev=6):
        c = Client(self.app)
        c.cookies[COOKIE_NAME] = sign_session(SECRET, user)
        return c.post(path, json_body=body, headers={"X-Request-Id": rid, "If-Match": str(rev)})

    def test_route_review_and_roles(self):
        path = "/attempts/a1/written/stack_rationale/claim-check"
        self.assertEqual(self.post("s1", path, {}, "h0").status, 403)
        self.assertEqual(self.post("p9", path, {}, "h0").status, 403)
        first = self.post("p1", path, {}, "h1")
        self.assertEqual(first.status, 201, first.text)
        self.assertEqual(self.post("p1", path, {}, "h1").status, 200)
        c = Client(self.app)
        c.cookies[COOKIE_NAME] = sign_session(SECRET, "p1")
        view = c.get("/attempts/a1/review").json()
        self.assertEqual(view["claim_check_mode"], "replay")
        item = next(i for i in view["items"] if i["item_id"] == "stack_rationale")
        self.assertEqual(item["claim_check"]["result_sha256"], first.json()["result_sha256"])
        self.assertIsNone(next(i for i in view["items"] if i["item_id"] == "design_intent")["claim_check"])
        r = self.post("p1", "/attempts/a1/written/stack_rationale/decision",
                      {"choice": "right", "claim_check_sha256": first.json()["result_sha256"]}, "h2")
        self.assertEqual(r.status, 201, r.text)

    def test_config_rejects_live_and_unknown(self):
        for bad in ("live", "x"):
            with self.assertRaises(ValueError):
                Config(data_dir=self.tmp / "d2", secret=SECRET, claim_checks=bad)


if __name__ == "__main__":
    unittest.main()
