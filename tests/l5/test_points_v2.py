"""L5 rubric v2：配点（既定 100・比で縮尺・保存条件）、記述（提案は点にならない・判定で点）、FINAL までの条件、M8 の正規化、HTTP。"""

import json
from fractions import Fraction

from n1.api.app import Config, make_app
from n1.api.deps import COOKIE_NAME, sign_session
from n1.api.testing import Client
from n1.contracts import Forbidden, InvalidRequest, StateConflict
from n1.core import attempts as attempts_core
from n1.grading import m8, points as points_mod, rubric as rubric_mod, score, written as written_mod
from n1.grading.score import Pending

from l5_helpers import GRADING, RULES, TempDirTest, read_json
from v2_helpers import TestResolver, add_attempt, proposal, register_v2, seed_users, text_sha, v2_doc

SECRET = b"k" * 32
ANSWER = "Flask is small and the course already used it."
V2_POINTS = {"behavior": 20, "spec": 15, "written": 20, "change": 15, "quick_check": 10, "slides": 10, "oral": 10}


class RubricTest(TempDirTest):
    def test_v1_builtin_matches_staff_file(self):
        doc = read_json("staff/rubric-internal.json")
        v1 = rubric_mod.V1
        self.assertFalse(v1.has_items)
        self.assertEqual({k: int(v) for k, v in v1.part_points().items()}, {"p1": 40, "p2": 60})
        ids = [s["slot_id"] for s in doc["slots"]]
        self.assertEqual([s.slot_id for s in v1.slots], ids)

    def test_v2_default_total_is_100(self):
        r = rubric_mod.parse_v2(v2_doc())
        self.assertEqual(r.version, "v2")
        self.assertEqual(sum(r.default_points().values()), 100)
        self.assertEqual(r.default_points(), V2_POINTS)
        self.assertEqual({k: int(v) for k, v in r.part_points().items()}, {"p1": 40, "p2": 60})

    def test_validate_points(self):
        r = rubric_mod.parse_v2(v2_doc())
        self.assertEqual(rubric_mod.validate_points(r, dict(V2_POINTS)), V2_POINTS)
        for bad in (dict(V2_POINTS, behavior=21), {**V2_POINTS, "oral": -1}, {"behavior": 100}, "x", dict(V2_POINTS, oral=10.5)):
            with self.subTest(bad=bad), self.assertRaises(InvalidRequest):
                rubric_mod.validate_points(r, bad)
        with self.assertRaises(StateConflict):
            rubric_mod.validate_points(rubric_mod.V1, dict(V2_POINTS))


class ScaleTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.r = rubric_mod.parse_v2(v2_doc())

    def _full(self):
        return {s.key: s.points for s in self.r.subs()}

    def test_default_points_equal_raw(self):
        g = score.compute_grade(self._full(), GRADING, self.r, self.r.default_points())
        self.assertEqual(g["total"], 100)
        self.assertEqual((g["p1_max"], g["p2_max"]), (40, 60))

    def test_ratio_when_points_change(self):
        pts = dict(V2_POINTS, behavior=30, spec=5)  # 合計は 100 のまま
        g = score.compute_grade(self._full(), GRADING, self.r, pts)
        self.assertEqual(g["total"], 100)
        # P1: contract 10*1.5 + trace 10/3 + judgment 20 ; P2 の動作は 15*(1/1.5) ではなく 5+5 に 1.5 倍
        self.assertEqual(g["p1_max"], Fraction(15) + Fraction(10, 3) + 20)
        slot = g["slots"]["P1-CONTRACT"]
        self.assertEqual(slot["points"], 15)
        self.assertEqual(slot["value"], 15)
        # 半分だけ取ると半分の比で縮尺される
        half = self._full()
        half["p1_contract"] = Fraction(5)
        g2 = score.compute_grade(half, GRADING, self.r, pts)
        self.assertEqual(g2["slots"]["P1-CONTRACT"]["value"], Fraction(15, 2))

    def test_maxima_are_sum_of_scaled_subs(self):
        pts = dict(V2_POINTS, slides=0, oral=20)
        g = score.compute_grade(self._full(), GRADING, self.r, pts)
        self.assertEqual(g["p2_max"], 60 - 10 + 10)
        self.assertEqual(g["p1_max"] + g["p2_max"], 100)

    def test_undecided_stays_pending(self):
        sub = self._full()
        del sub["p1_judgment.stack_rationale"]
        g = score.compute_grade(sub, GRADING, self.r, V2_POINTS)
        self.assertIsInstance(g["slots"]["P1-JUDGMENT"]["value"], Pending)
        self.assertIsInstance(g["total"], Pending)

    def test_m8_normalized_by_max(self):
        mut = Fraction(5)
        base = m8.metrics(format_rate=Fraction(1, 2), mutation=mut, p1=Fraction(20), p2=Fraction(30), rules=RULES,
                          p1_points=40, p2_points=60, mutation_points=10)
        scaled = m8.metrics(format_rate=Fraction(1, 2), mutation=Fraction(10), p1=Fraction(10), p2=Fraction(60), rules=RULES,
                            p1_points=20, p2_points=120, mutation_points=20)
        self.assertEqual(base["delta"]["value"], scaled["delta"]["value"])
        self.assertEqual(base["format_gap"]["value"], scaled["format_gap"]["value"])


class SaveAndWrittenTest(TempDirTest):
    def setUp(self):
        super().setUp()
        from n1.core import db

        self.db = db.connect(self.tmp / "t.db")
        self.addCleanup(self.db.close)
        seed_users(self.db)
        self.res = TestResolver()
        self.answer_sha = text_sha(ANSWER)
        register_v2(self.db, self.res, proposals=[proposal("stack_rationale", ANSWER, "right")])
        add_attempt(self.db, "a1", "s1", "DRAFT", revision=1)

    def save(self, body, actor="p1", count=None):
        count = points_mod.version_count(self.db, "ev1") if count is None else count
        return points_mod.save_points(self.db, "ev1", body, actor_id=actor, expected_count=count, resolver=self.res)

    def test_view_defaults(self):
        v = points_mod.points_view(self.db, "ev1", self.res)
        self.assertEqual(v["points"], V2_POINTS)
        self.assertTrue(v["editable"])
        self.assertFalse(v["saved"])

    def test_save_success_and_conditions(self):
        new = dict(V2_POINTS, behavior=30, spec=5)
        v = self.save(new)
        self.assertEqual(v["points"], new)
        self.assertTrue(v["saved"])
        self.assertEqual(v["points_sha256"], points_mod.points_sha(new))
        with self.assertRaises(InvalidRequest):
            self.save(dict(V2_POINTS, behavior=31))
        with self.assertRaises(Forbidden):
            self.save(new, actor="p9")
        with self.assertRaises(Forbidden):
            self.save(new, actor="s1")
        with self.assertRaises(StateConflict):
            self.save(new, count=0)  # 数の食い違い
        # 公開後
        self.db.execute("UPDATE attempts SET state='FROZEN' WHERE attempt_id='a1'")
        self.assertFalse(points_mod.points_view(self.db, "ev1", self.res)["editable"])
        with self.assertRaises(StateConflict):
            self.save(V2_POINTS)

    def test_v1_exam_cannot_save_points(self):
        reg = TestResolver()
        register_v2(self.db, reg, exam_version_id="ev0", with_v2=False)
        with self.assertRaises(StateConflict):
            points_mod.save_points(self.db, "ev0", dict(V2_POINTS), actor_id="p1", expected_count=0, resolver=reg)

    def test_proposal_matches_only_on_sha(self):
        ev = attempts_core.get_attempt(self.db, "a1")
        from n1.core.manifest import get_exam_version

        m = get_exam_version(self.db, ev.exam_version_id).manifest
        p = written_mod.find_proposal(m, "stack_rationale", self.answer_sha, self.res)
        self.assertEqual(p["suggestion"], "right")
        self.assertIsNone(written_mod.find_proposal(m, "stack_rationale", text_sha("other"), self.res))
        self.assertIsNone(written_mod.find_proposal(m, "stack_rationale", None, self.res))
        self.assertIsNone(written_mod.find_proposal(m, "design_intent", self.answer_sha, self.res))

    def _answer(self, text=ANSWER, rev=1, req="r1", actor="s1"):
        return written_mod.submit_answer(self.db, "a1", "stack_rationale", {"body": text}, actor_id=actor,
                                         request_id=req, expected_revision=rev, resolver=self.res)

    def test_answer_rules(self):
        with self.assertRaises(Forbidden):
            self._answer(actor="s2")
        with self.assertRaises(InvalidRequest):
            written_mod.submit_answer(self.db, "a1", "design_intent", {"body": "x"}, actor_id="s1", request_id="r",
                                      expected_revision=1, resolver=self.res)
        with self.assertRaises(InvalidRequest):
            self._answer(text="  ")
        resp, replay = self._answer()
        self.assertFalse(replay)
        self.assertEqual(resp["body_sha256"], self.answer_sha)

    def test_proposal_alone_gives_no_points_and_decision_does(self):
        self._answer()
        rubric = rubric_mod.load(
            __import__("n1.core.manifest", fromlist=["x"]).get_exam_version(self.db, "ev1").manifest, self.res)
        manifest = __import__("n1.core.manifest", fromlist=["x"]).get_exam_version(self.db, "ev1").manifest
        st = written_mod.written_status(self.db, "a1", manifest, rubric, self.res)
        self.assertEqual(st["stack_rationale"]["proposal"]["suggestion"], "right")
        self.assertIsInstance(st["stack_rationale"]["score"], Pending)
        self.assertIsInstance(st["design_intent"]["score"], Pending)

        # DRAFT のままでは判定できない
        with self.assertRaises(StateConflict):
            written_mod.record_decision(self.db, "a1", "stack_rationale", {"choice": "right"}, actor_id="p1",
                                        request_id="d0", expected_revision=1, resolver=self.res)
        self.db.execute("UPDATE attempts SET state='FROZEN' WHERE attempt_id='a1'")
        with self.assertRaises(Forbidden):
            written_mod.record_decision(self.db, "a1", "stack_rationale", {"choice": "right"}, actor_id="s1",
                                        request_id="d1", expected_revision=1, resolver=self.res)
        with self.assertRaises(InvalidRequest):
            written_mod.record_decision(self.db, "a1", "stack_rationale", {"choice": "maybe"}, actor_id="p1",
                                        request_id="d2", expected_revision=1, resolver=self.res)
        for choice, want in (("right", 10), ("partly", 5), ("wrong", 0)):
            rev = attempts_core.get_attempt(self.db, "a1").revision
            written_mod.record_decision(self.db, "a1", "stack_rationale", {"choice": choice}, actor_id="p1",
                                        request_id=f"d-{choice}", expected_revision=rev, resolver=self.res)
            st = written_mod.written_status(self.db, "a1", manifest, rubric, self.res)
            self.assertEqual(st["stack_rationale"]["score"], want, choice)
        self.assertIsNotNone(st["stack_rationale"]["decision"]["proposal_sha256"])

    def test_design_intent_text_rule(self):
        for i, (reason, alt, cost, t) in enumerate((("b\r\nline", " alt ", "cost", "2026-12-22T00:00:02Z"),
                                                    ("first", "", "c0", "2026-12-22T00:00:01Z"))):
            self.db.execute(
                "INSERT INTO decisions(decision_id, attempt_id, phase, reason, rejected_alternative, cost, server_time_utc)"
                " VALUES (?,?,?,?,?,?,?)", (f"dd{i}", "a1", "P1", reason, alt, cost, t))
        self.assertEqual(written_mod.design_intent_text(self.db, "a1"), "first\n\nc0\n\nb\nline\nalt\ncost")


class RoutesV2Test(TempDirTest):
    def setUp(self):
        super().setUp()
        self.res = TestResolver()
        config = Config(data_dir=self.tmp / "data", secret=SECRET)
        config.materials_resolver = self.res
        self.app = make_app(config)
        self.conn = self.app.ctx.connect()
        self.addCleanup(self.conn.close)
        seed_users(self.conn)
        register_v2(self.conn, self.res, proposals=[proposal("stack_rationale", ANSWER, "partly")])
        add_attempt(self.conn, "a1", "s1", "DRAFT", revision=1)

    def client(self, user):
        c = Client(self.app)
        c.cookies[COOKIE_NAME] = sign_session(SECRET, user)
        return c

    def mut(self, user, method, path, body, req, rev=None):
        h = {"X-Request-Id": req}
        if rev is not None:
            h["If-Match"] = str(rev)
        return getattr(self.client(user), method)(path, json_body=body, headers=h)

    def test_points_routes(self):
        for base in ("/exam-versions/ev1/points", "/exam_versions/ev1/points"):
            r = self.client("p1").get(base)
            self.assertEqual(r.status, 200, r.text)
            self.assertEqual(r.json()["points"], V2_POINTS)
        self.assertEqual(Client(self.app).get("/exam-versions/ev1/points").status, 401)
        self.assertEqual(self.client("s1").get("/exam-versions/ev1/points").status, 403)
        r = self.mut("p1", "put", "/exam-versions/ev1/points", dict(V2_POINTS, behavior=25), "pp1", 0)
        self.assertEqual(r.status, 422)
        r = self.mut("p1", "put", "/exam-versions/ev1/points", dict(V2_POINTS, behavior=30, spec=5), "pp2", 0)
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual(self.client("p1").get("/exam-versions/ev1/points").json()["points"]["behavior"], 30)
        self.assertEqual(self.mut("s1", "put", "/exam-versions/ev1/points", dict(V2_POINTS), "pp3", 1).status, 403)
        self.conn.execute("UPDATE attempts SET state='FROZEN' WHERE attempt_id='a1'")
        self.assertEqual(self.mut("p1", "put", "/exam-versions/ev1/points", dict(V2_POINTS), "pp4", 1).status, 409)

    def test_written_review_flow(self):
        r = self.mut("s1", "post", "/attempts/a1/written/stack_rationale", {"body": ANSWER}, "w1", 1)
        self.assertEqual(r.status, 201, r.text)
        self.assertEqual(self.mut("s2", "post", "/attempts/a1/written/stack_rationale", {"body": ANSWER}, "w2", 1).status, 403)

        rev = self.client("p1").get("/attempts/a1/review")
        self.assertEqual(rev.status, 200, rev.text)
        view = rev.json()
        self.assertFalse(view["can_finalize"])
        self.assertEqual(self.client("s1").get("/attempts/a1/review").status, 403)
        items = json.dumps(view)
        self.assertIn("partly", items)  # 提案は見える

        # 判定は FROZEN 以降
        d = self.mut("p1", "post", "/attempts/a1/written/stack_rationale/decision", {"choice": "right"}, "d1", 1)
        self.assertEqual(d.status, 409)
        self.conn.execute("UPDATE attempts SET state='FROZEN', revision=2 WHERE attempt_id='a1'")
        d = self.mut("p1", "post", "/attempts/a1/written/stack_rationale/decision", {"choice": "right"}, "d2", 2)
        self.assertEqual(d.status, 201, d.text)
        self.assertEqual(self.mut("s1", "post", "/attempts/a1/written/stack_rationale/decision", {"choice": "right"}, "d3", 3).status, 403)
        view = self.client("p1").get("/attempts/a1/review").json()
        self.assertFalse(view["can_finalize"])  # 他の項目が残っている
        self.assertTrue(view["missing"])

    def test_presentation_requires_v2_and_values(self):
        self.conn.execute("UPDATE attempts SET state='FROZEN', revision=2 WHERE attempt_id='a1'")
        bad = self.mut("p1", "post", "/attempts/a1/presentation", {"craft": 3, "delivery": 5}, "q1", 2)
        self.assertEqual(bad.status, 422)
        self.assertEqual(self.mut("s1", "post", "/attempts/a1/presentation", {"craft": 5, "delivery": 5}, "q2", 2).status, 403)


class V1UnchangedTest(TempDirTest):
    def test_v1_manifest_loads_builtin(self):
        from n1.core import db

        conn = db.connect(self.tmp / "t.db")
        self.addCleanup(conn.close)
        seed_users(conn)
        res = TestResolver()
        body = register_v2(conn, res, with_v2=False)
        self.assertIs(rubric_mod.load(body, res), rubric_mod.V1)
        v = points_mod.points_view(conn, "ev1", res)
        self.assertIsNone(v["points"])
        self.assertFalse(v["editable"])
