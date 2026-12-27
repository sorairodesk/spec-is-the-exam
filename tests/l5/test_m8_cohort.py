"""M8 の表示（review の m8）と source 別の参考集計（設計 §6.1。指標ごとの n と中央値だけ）。"""

import json
from fractions import Fraction as F

from n1.api.app import Config, make_app
from n1.api.deps import COOKIE_NAME, sign_session
from n1.api.testing import Client
from n1.grading import m8, review

from l5_helpers import TempDirTest
from v2_helpers import TestResolver, add_attempt, register_v2, seed_users

SECRET = b"s" * 32
STUDENTS = ("s1", "s2", "s3", "s4", "s5", "s6")


def num(v):
    """表示用の値を作る（{num, den, display} の形は m8._value に任せる）。"""
    return {**m8._value(F(v))}


class CohortBase(TempDirTest):
    def setUp(self):
        super().setUp()
        self.res = TestResolver()
        config = Config(data_dir=self.tmp / "data", secret=SECRET)
        config.materials_resolver = self.res
        self.app = make_app(config)
        self.conn = self.app.ctx.connect()
        self.addCleanup(self.conn.close)
        seed_users(self.conn, STUDENTS)
        register_v2(self.conn, self.res)
        register_v2(self.conn, self.res, exam_version_id="ev2")
        self.n = 0

    def client(self, user):
        c = Client(self.app)
        c.cookies[COOKIE_NAME] = sign_session(SECRET, user)
        return c

    def attempt(self, attempt_id, student, ev="ev1"):
        self.conn.execute(
            "INSERT INTO attempts(attempt_id, course_id, exam_version_id, student_id, state, revision)"
            " VALUES (?,?,?,?,?,?)", (attempt_id, "c1", ev, student, "READY", 1))

    def grade(self, attempt_id, state="ready"):
        self.n += 1
        gid = f"g{self.n}"
        self.conn.execute(
            "INSERT INTO grades(grade_id, attempt_id, evidence_key_json, components_json, state) VALUES (?,?,?,?,?)",
            (gid, attempt_id, "{}", "{}", state),
        )
        return gid

    def m8_row(self, attempt_id, grade_id, *, source="student_revision", gap=None, delta=None, reason=None):
        def metric(v):
            if v is None:
                return {"na": "証拠なし"}
            return {"value": num(v), "status": m8.OK}

        self.conn.execute(
            "INSERT INTO m8_results(attempt_id, grade_id, format_gap_json, delta_json, source, fallback_reason)"
            " VALUES (?,?,?,?,?,?)",
            (attempt_id, grade_id, json.dumps(metric(gap)), json.dumps(metric(delta)), source, reason),
        )

    def ready_with_m8(self, attempt_id, student, **kw):
        self.attempt(attempt_id, student, kw.pop("ev", "ev1"))
        gid = self.grade(attempt_id)
        self.m8_row(attempt_id, gid, **kw)
        return gid


class ReviewM8Test(CohortBase):
    def review(self, attempt_id="a1", user="p1"):
        return self.client(user).get(f"/attempts/{attempt_id}/review")

    def test_null_before_ready(self):
        add_attempt(self.conn, "a1", "s1", "DRAFT")
        r = self.review()
        self.assertEqual(r.status, 200, r.text)
        self.assertIn("m8", r.json())
        self.assertIsNone(r.json()["m8"])
        self.grade("a1", state="draft")  # READY ではない成績だけでは null のまま
        self.assertIsNone(self.review().json()["m8"])

    def test_student_revision(self):
        self.ready_with_m8("a1", "s1", gap=F(5), delta=F(-1, 3))
        m = self.review().json()["m8"]
        self.assertEqual(m["source"], "student_revision")
        self.assertIsNone(m["fallback_reason"])
        self.assertEqual(m["format_gap"]["value"]["num"], 5)
        self.assertEqual((m["delta"]["value"]["num"], m["delta"]["value"]["den"]), (-1, 3))
        self.assertEqual(m["delta"]["value"]["display"], "-0.33")

    def test_reference_has_fallback_reason(self):
        self.ready_with_m8("a1", "s1", source="reference", gap=None, delta=F(2), reason="学生の版が不足")
        m = self.review().json()["m8"]
        self.assertEqual(m["source"], "reference")
        self.assertEqual(m["fallback_reason"], "学生の版が不足")
        self.assertIn("na", m["format_gap"])
        self.assertNotIn("value", m["format_gap"])

    def test_latest_ready_grade_is_used(self):
        self.attempt("a1", "s1")
        first = self.grade("a1")
        self.m8_row("a1", first, delta=F(1))
        second = self.grade("a1")
        self.m8_row("a1", second, delta=F(9))
        m = self.review().json()["m8"]
        self.assertEqual(m["grade_id"], second)
        self.assertEqual(m["delta"]["value"]["num"], 9)

    def test_review_view_function(self):
        self.ready_with_m8("a1", "s1", delta=F(4))
        view = review.review_view(self.conn, "a1", resolver=self.res)
        self.assertEqual(view["m8"], m8.m8_result(self.conn, "a1"))

    def test_student_forbidden_and_anonymous(self):
        self.ready_with_m8("a1", "s1", delta=F(4))
        self.assertEqual(self.review(user="s1").status, 403)
        self.assertEqual(Client(self.app).get("/attempts/a1/review").status, 401)
        self.assertEqual(self.review("zzz").status, 404)


class MedianTest(CohortBase):
    def test_median_helper(self):
        self.assertIsNone(m8._median([]))
        self.assertEqual(m8._median([F(3)]), F(3))
        self.assertEqual(m8._median([F(5), F(1), F(3)]), F(3))
        self.assertEqual(m8._median([F(4), F(1), F(2), F(10)]), F(3))        # (2+4)/2
        self.assertEqual(m8._median([F(1, 3), F(1, 2)]), F(5, 12))           # Fraction のまま


class CohortSummaryTest(CohortBase):
    def summary(self, user="p1", path="/exam-versions/ev1/m8-summary"):
        return self.client(user).get(path)

    def test_zero_attempts(self):
        r = self.summary()
        self.assertEqual(r.status, 200, r.text)
        body = r.json()
        for source in ("student_revision", "reference"):
            s = body["sources"][source]
            self.assertNotIn("attempts", s)       # 設計 §6.1：総件数は返さない
            for metric in ("format_gap", "delta"):
                self.assertEqual(s[metric], {"n": 0, "median": None})

    def test_odd_and_even_counts(self):
        for i, d in enumerate((F(1), F(5), F(3))):
            self.ready_with_m8(f"a{i}", STUDENTS[i], gap=d, delta=d)
        s = self.summary().json()["sources"]["student_revision"]
        self.assertEqual(s["delta"]["n"], 3)
        self.assertEqual((s["delta"]["median"]["num"], s["delta"]["median"]["den"]), (3, 1))
        self.ready_with_m8("a3", "s4", gap=F(10), delta=F(10))
        s = self.summary().json()["sources"]["student_revision"]
        self.assertEqual(s["delta"]["n"], 4)
        self.assertEqual(s["delta"]["median"]["num"], 4)       # (3+5)/2
        self.assertEqual(s["format_gap"]["median"]["display"], "4.00")

    def test_fraction_median_and_display(self):
        self.ready_with_m8("a0", "s1", delta=F(1, 3))
        self.ready_with_m8("a1", "s2", delta=F(1, 2))
        m = self.summary().json()["sources"]["student_revision"]["delta"]["median"]
        self.assertEqual((m["num"], m["den"]), (5, 12))
        self.assertEqual(m["display"], "0.42")

    def test_na_not_counted_and_not_zero(self):
        self.ready_with_m8("a0", "s1", gap=None, delta=F(2))
        self.ready_with_m8("a1", "s2", gap=F(8), delta=None)
        self.ready_with_m8("a2", "s3", gap=None, delta=None)
        s = self.summary().json()["sources"]["student_revision"]
        self.assertNotIn("attempts", s)
        self.assertEqual(s["format_gap"]["n"], 1)
        self.assertEqual(s["format_gap"]["median"]["num"], 8)       # 0 で埋めていれば 0
        self.assertEqual(s["delta"]["n"], 1)
        self.assertEqual(s["delta"]["median"]["num"], 2)

    def test_all_na_gives_null(self):
        self.ready_with_m8("a0", "s1", gap=None, delta=None)
        s = self.summary().json()["sources"]["student_revision"]
        # 両指標が N/A の答案が1件でも、総件数は出ない（n は有効母数だけ）
        self.assertEqual(set(s), {"format_gap", "delta"})
        self.assertEqual(s["delta"], {"n": 0, "median": None})
        self.assertEqual(s["format_gap"], {"n": 0, "median": None})

    def test_sources_are_separate(self):
        self.ready_with_m8("a0", "s1", gap=F(10), delta=F(10))
        self.ready_with_m8("a1", "s2", gap=F(20), delta=F(20))
        self.ready_with_m8("a2", "s3", source="reference", gap=F(100), delta=F(100), reason="x")
        body = self.summary().json()
        self.assertEqual(body["sources"]["student_revision"]["delta"]["median"]["num"], 15)
        self.assertEqual(body["sources"]["reference"]["delta"]["median"]["num"], 100)
        self.assertEqual(body["sources"]["reference"]["delta"]["n"], 1)
        self.assertEqual(set(body["sources"]), {"student_revision", "reference"})  # 混合の欄がない
        self.assertNotIn("median", body)

    def test_regrade_counted_once(self):
        self.attempt("a0", "s1")
        for d in (F(1), F(2), F(30)):                      # 取り直しで READY の成績が3件
            self.m8_row("a0", self.grade("a0"), delta=d)
        self.ready_with_m8("a1", "s2", delta=F(10))
        s = self.summary().json()["sources"]["student_revision"]
        self.assertEqual(s["delta"]["n"], 2)
        self.assertEqual(s["delta"]["median"]["num"], 20)  # (30+10)/2。古い 1・2 は混ざらない

    def test_attempt_without_ready_grade_or_m8_is_skipped(self):
        self.attempt("a0", "s1")                            # 成績なし
        self.attempt("a1", "s2")
        self.grade("a1", state="final")                     # READY の成績ではない
        self.attempt("a2", "s3")
        self.grade("a2")                                    # m8_results の行がない
        body = self.summary().json()
        self.assertEqual(body["sources"]["student_revision"]["delta"]["n"], 0)
        self.assertEqual(body["without_m8"], 3)

    def test_other_exam_version_excluded(self):
        self.ready_with_m8("a0", "s1", delta=F(10))
        self.ready_with_m8("a1", "s2", delta=F(1000), ev="ev2")
        s1 = self.summary().json()["sources"]["student_revision"]
        self.assertEqual((s1["delta"]["n"], s1["delta"]["median"]["num"]), (1, 10))
        s2 = self.summary(path="/exam_versions/ev2/m8-summary").json()
        self.assertEqual(s2["exam_version_id"], "ev2")
        self.assertEqual(s2["sources"]["student_revision"]["delta"]["median"]["num"], 1000)

    def test_function_matches_route(self):
        self.ready_with_m8("a0", "s1", delta=F(7))
        self.assertEqual(m8.cohort_summary(self.conn, "ev1"), self.summary().json())

    def test_access_control(self):
        self.ready_with_m8("a0", "s1", delta=F(7))
        self.assertEqual(self.summary("s1").status, 403)
        self.assertEqual(self.summary("p9").status, 403)        # 別コースの教授
        self.assertEqual(Client(self.app).get("/exam-versions/ev1/m8-summary").status, 401)
        self.assertEqual(self.summary(path="/exam-versions/nope/m8-summary").status, 404)
