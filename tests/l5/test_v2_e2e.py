"""v2 の rubric の実ファイル（materials/staff/rubric-internal-v2.json）で、DRAFT から FINAL まで通す。

記述2項目・スライド・口頭の教授の判定がそろうまで READY・FINAL に進まないこと、そろえば進んで
点が配点どおりになることを確かめる。教材は materials/ の実ファイルをマニフェストに入れ、承認も実際の
Git の参照で行う（テスト用の差し替えはしない）。
"""

import json
import types
from fractions import Fraction as F

from n1.api.app import Config, make_app
from n1.api.deps import COOKIE_NAME, sign_session
from n1.api.testing import Client
from n1.contracts import StateConflict
from n1.core import db, manifest
from n1.core.db import new_id
from n1.specgate import service
from n1.grading import grade, points as points_mod, review, rubric as rubric_mod, written
from n1.grading.score import Pending

from l5_helpers import (
    GRADING,
    L5_ITEMS,
    L5_PREFIXES,
    M9,
    MATERIALS,
    REPO_ROOT,
    RULES,
    RUNNER,
    TempDirTest,
    add_day4_rows,
    add_frozen_attempt,
    asset_entries,
    head_commit,
    oral_body,
    read_json,
    setup_oral_pending,
    state_of,
    stub_machine_inputs,
    stub_machine_scorer,
)
from n1.grading import oral, quiz

SECRET = b"k" * 32
DECISION = {"reason": "R3 の期間を一箇所で変えたい", "rejected_alternative": "画面にも14日を直書きする案",
            "cost": "専用の方針クラスが1つ増える"}


def read_json_file(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _contract_stub(conn, *, attempt_id, snapshot_id, purpose, runner=None):
    """L2 の contract_run の代わりに、同じ形の runs の行を1つ書く（コンテナは動かさない）。"""
    run_id = new_id("run_")
    ev = conn.execute("SELECT exam_version_id FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()[0]
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO runs(run_id, exam_version_id, attempt_id, snapshot_id, status, result_json, purpose, phase)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (run_id, ev, attempt_id, snapshot_id, "ok", json.dumps({"runner": "fake"}), purpose, "P1"),
    )
    conn.execute("COMMIT")
    return types.SimpleNamespace(run_id=run_id, status="ok")


V2_ITEM = "staff/rubric-internal-v2.json"
PROPOSAL_ITEM = "grading/proposals/stack_rationale-dev-1.json"
ANSWER_FILE = MATERIALS / "fixtures" / "dev" / "stack-rationale-1.txt"


def _entries() -> list[dict]:
    keys = ("item_id", "version", "immutable_ref", "sha256", "x_hash_basis", "visibility")
    by_id = {e["item_id"]: e for e in asset_entries()}
    for e in read_json("MANIFEST-ASSETS.json")["entries"]:
        if e["item_id"] in (V2_ITEM, PROPOSAL_ITEM):
            by_id[e["item_id"]] = {k: e[k] for k in keys if k in e}
    return list(by_id.values())


class V2RealFileE2ETest(TempDirTest):
    def setUp(self):
        super().setUp()
        config = Config(data_dir=self.tmp / "data", secret=SECRET)
        self.app = make_app(config)
        self.conn = self.app.ctx.connect()
        self.addCleanup(self.conn.close)
        c = self.conn
        c.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('p1','教授','professor','demo')")
        c.execute("INSERT INTO courses(course_id, title, class_size_frozen) VALUES ('c1','C',1)")
        c.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','p1','professor')")
        c.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('s1','s1','student','demo')")
        c.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','s1','student')")
        body = manifest.build(entries=_entries(), rules=RULES, m9=M9, grading=GRADING, runner=RUNNER)
        manifest.register(c, exam_version_id="ev1", course_id="c1", manifest=body, selected_card="C2")
        manifest.approve(
            c, "ev1", "p1", resolver=manifest.GitResolver(REPO_ROOT, head_commit()),
            required_items=L5_ITEMS, required_prefixes=L5_PREFIXES,
        )
        self.n = 0
        # DRAFT で記述（選定理由）を書き、P1 を凍結してから P2 を進める
        # DRAFT → AUTHORING → FROZEN は、正規の API（draft・decisions・freeze_p1）を通す（SQL で状態を書き換えない）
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
        r = student.post("/attempts/a1/decisions", json_body=DECISION,
                         headers={"X-Request-Id": "d1", "If-Match": "1"})
        self.assertEqual(r.status, 201, r.text)
        service.freeze_p1(
            c, "a1", actor_id="s1", request_id="f1", expected_revision=1,
            spec_json=read_json_file(MATERIALS / "fixtures" / "dev" / "spec-1.json"),
            code_files={"library_submission.py": "def borrow():\n    pass\n"},
            test_files={"test_a.py": "def test_a():\n    pass\n"},
            store=self.app.ctx.evidence, contract_run=_contract_stub,
        )
        self.assertEqual(state_of(c, "a1"), ("FROZEN", 2))
        setup_oral_pending(c, "a1", "s1")

    def rid(self):
        self.n += 1
        return f"req-{self.n}"

    def ev_manifest(self):
        return manifest.get_exam_version(self.conn, "ev1").manifest

    def prof(self, body):
        return grade.record_professor_inputs(self.conn, "a1", body, actor_id="p1", request_id=self.rid(), expected_revision=6)

    def decide(self, item_id, choice, rev=6):
        return written.record_decision(self.conn, "a1", item_id, {"choice": choice}, actor_id="p1",
                                       request_id=self.rid(), expected_revision=rev)

    def slides(self, body):
        return review.record_presentation(self.conn, "a1", body, actor_id="p1", request_id=self.rid(), expected_revision=6)

    def oral_q(self, q, parts):
        return oral.record_oral(self.conn, "a1", oral_body("a1", q, parts=parts), examiner_id="p1",
                                request_id=self.rid(), expected_revision=6)

    def q4(self, slot, a, b):
        return quiz.record_q4(self.conn, f"quiz-a1-{slot}", {"q4_a": a, "q4_b": b}, scored_by="p1",
                              request_id=self.rid(), expected_revision=6, machine_scorer=stub_machine_scorer)

    def ready(self, rev=6):
        return grade.mark_ready(self.conn, "a1", actor_id="p1", request_id=self.rid(), expected_revision=rev,
                                machine_inputs=stub_machine_inputs)

    def final(self, rev=7):
        return grade.finalize(self.conn, "a1", actor_id="p1", request_id=self.rid(), expected_revision=rev,
                              machine_inputs=stub_machine_inputs)

    def test_real_v2_file_is_loaded(self):
        r = rubric_mod.load(self.ev_manifest(), None)
        self.assertEqual(r.version, "v2")
        self.assertTrue(r.has_items)
        self.assertEqual(
            points_mod.current_points(self.conn, "ev1", r) or r.default_points(),
            {"behavior": 20, "spec": 15, "written": 20, "change": 15, "quick_check": 10, "slides": 10, "oral": 10},
        )

    def test_proposal_is_replayed_but_never_scores(self):
        st = written.written_status(self.conn, "a1", self.ev_manifest(), rubric_mod.load(self.ev_manifest(), None))
        prop = st["stack_rationale"]["proposal"]
        self.assertIsNotNone(prop, "実ファイルの提案は答えの SHA-256 で一致するはず")
        self.assertEqual(prop["suggestion"], "right")
        # 提案があっても、教授が判定するまで点はつかない
        self.assertIsInstance(st["stack_rationale"]["score"], Pending)

    def test_blocked_until_every_professor_input_then_scores_match_weights(self):
        # 何も入れない：READY は 409
        with self.assertRaises(StateConflict):
            self.ready()
        # 機械の枠（口頭・Q4）と教授の枠だけそろえても、記述2項目・スライドが残れば 409
        self.oral_q("q1", {"score": {"num": 5, "den": 2}})
        self.oral_q("q2", {"score": 5})
        self.q4(1, 1, {"num": 1, "den": 2})
        self.q4(2, 0, {"num": 1, "den": 2})
        self.prof({"p2_revision.spec_revision": {"num": 5, "den": 2}, "p2_turn_decision": 5})
        with self.assertRaises(StateConflict) as cm:
            self.ready()
        msg = str(cm.exception)
        for need in ("p1_judgment.stack_rationale", "p1_judgment.design_intent",
                     "p2_presentation.craft", "p2_presentation.delivery"):
            self.assertIn(need, msg)
        self.assertEqual(state_of(self.conn, "a1"), ("ORAL_PENDING", 6))
        # 記述2項目だけ判定してもスライドが残る
        self.decide("stack_rationale", "right")
        self.decide("design_intent", "partly")
        with self.assertRaises(StateConflict) as cm:
            self.ready()
        self.assertIn("p2_presentation", str(cm.exception))
        self.assertNotIn("p1_judgment", str(cm.exception))
        # スライドの片方だけでも足りない
        self.slides({"craft": 5})
        with self.assertRaises(StateConflict) as cm:
            self.ready()
        self.assertIn("p2_presentation.delivery", str(cm.exception))
        self.slides({"delivery": {"num": 5, "den": 2}})

        resp, _ = self.ready()
        self.assertEqual(state_of(self.conn, "a1"), ("READY", 7))
        # M8・M9 の行が無いうちは確定しない
        with self.assertRaises(StateConflict):
            self.final()
        add_day4_rows(self.conn, "a1")
        self.final()
        self.assertEqual(state_of(self.conn, "a1"), ("FINAL", 8))

        fg = grade.final_grade(self.conn, "a1")
        comp = fg["components"]
        got = {s["slot_id"]: s for s in comp["slots"]}
        sub = {k: F(v["num"], v["den"]) for s in comp["slots"] for k, v in s["sub"].items()}

        # 独立に計算した期待値（配点どおり。実ファイルの満点と、教授・機械の入力から手で計算）
        expected_sub = {
            "p1_contract": F(20, 22) * 10,
            "p1_trace": F(9, 10) * 10,
            "p1_judgment.stack_rationale": F(10),        # right = 満点
            "p1_judgment.design_intent": F(5),           # partly = 半分
            "p2_predict.change_set": F(5),
            "p2_predict.keep_set": F(5),
            "p2_revision.f2p": F(5),
            "p2_revision.p2p": F(4, 5) * 5,
            "p2_revision.spec_revision": F(5, 2),
            "p2_mutation.slot1": 1 + 1 + 0 + 1 + F(1, 2),
            "p2_mutation.slot2": 1 + 1 + 1 + 0 + F(1, 2),
            "p2_turn_decision": F(5),
            "p2_presentation.craft": F(5),
            "p2_presentation.delivery": F(5, 2),
            "p2_oral.q1": F(5, 2),
            "p2_oral.q2": F(5),
        }
        self.assertEqual(sub, expected_sub)
        p1 = sum(v for k, v in expected_sub.items() if k.startswith("p1_"))
        p2 = sum(v for k, v in expected_sub.items() if k.startswith("p2_"))
        self.assertEqual(F(comp["p1"]["num"], comp["p1"]["den"]), p1)
        self.assertEqual(F(comp["p2"]["num"], comp["p2"]["den"]), p2)
        self.assertEqual(F(comp["total"]["num"], comp["total"]["den"]), p1 + p2)
        # 枠の満点の合計は100（P1 40・P2 60）
        self.assertEqual(sum(F(s["points"]) if isinstance(s["points"], int) else F(s["points"]["num"], s["points"]["den"])
                             for s in got.values()), 100)
        self.assertEqual(comp["p1_max"], 40)
        self.assertEqual(comp["p2_max"], 60)
        self.assertEqual(comp["rubric_version"], "v2")
        # 配点の記録（points_json）が成績に残る
        self.assertEqual(comp["points_json"],
                         {"behavior": 20, "spec": 15, "written": 20, "change": 15, "quick_check": 10, "slides": 10, "oral": 10})
        self.assertEqual(comp["points_sha256"], points_mod.points_sha(comp["points_json"]))

    def test_decision_blocked_in_draft(self):
        # DRAFT の間は判定できない（ORAL_PENDING の Attempt を DRAFT に戻して確かめる）
        self.conn.execute("UPDATE attempts SET state='DRAFT' WHERE attempt_id='a1'")
        with self.assertRaises(StateConflict):
            self.decide("stack_rationale", "right")

    def test_decision_blocked_after_final(self):
        self.conn.execute("UPDATE attempts SET state='FINAL' WHERE attempt_id='a1'")
        with self.assertRaises(StateConflict):
            self.decide("stack_rationale", "right")
