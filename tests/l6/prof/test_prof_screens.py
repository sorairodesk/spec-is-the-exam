"""教授の画面（一覧 /ui/roster、1人分 /ui/roster/{id}、Points /ui/points/{id}）のテスト。

v2 は materials/ の実ファイルの rubric を使う。AI の提案は保存済みの再生だけで、API は呼ばない。
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

from n1.api.app import Config, make_app
from n1.api.deps import COOKIE_NAME, sign_session
from n1.api.testing import Client
from n1.core import manifest
from n1.grading import grade, points as points_mod, quiz, review, written
from n1.web import services as svc

from l6_helpers import form_post, hidden_value


def _load_l5_helpers():
    path = Path(__file__).resolve().parents[2] / "l5" / "l5_helpers.py"
    spec = importlib.util.spec_from_file_location("l5_helpers_for_prof", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


L5 = _load_l5_helpers()
SECRET = b"k" * 32
V2_ITEM = "staff/rubric-internal-v2.json"
PROPOSAL_ITEM = "grading/proposals/stack_rationale-dev-1.json"
ANSWER_FILE = L5.MATERIALS / "fixtures" / "dev" / "stack-rationale-1.txt"
ITEM_LABELS = ("Code", "Spec", "Written", "Change", "Slides", "Quick check", "Oral")


def _entries() -> list[dict]:
    keys = ("item_id", "version", "immutable_ref", "sha256", "x_hash_basis", "visibility")
    by_id = {e["item_id"]: e for e in L5.asset_entries()}
    for e in L5.read_json("MANIFEST-ASSETS.json")["entries"]:
        if e["item_id"] in (V2_ITEM, PROPOSAL_ITEM):
            by_id[e["item_id"]] = {k: e[k] for k in keys if k in e}
    return list(by_id.values())


class V2Base(L5.TempDirTest):
    with_attempt = True

    def setUp(self):
        super().setUp()
        config = Config(data_dir=self.tmp / "data", secret=SECRET)
        config.grading_machine_inputs = L5.stub_machine_inputs
        config.quiz_machine_scorer = L5.stub_machine_scorer
        config.materials_resolver = manifest.GitResolver(L5.REPO_ROOT, L5.head_commit())
        self.app = make_app(config)
        self.conn = self.app.ctx.connect()
        self.addCleanup(self.conn.close)
        c = self.conn
        c.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('p1','Prof','professor','demo')")
        c.execute("INSERT INTO courses(course_id, title, class_size_frozen) VALUES ('c1','C',1)")
        c.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','p1','professor')")
        c.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('s1','Student One','student','demo')")
        c.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','s1','student')")
        body = manifest.build(entries=_entries(), rules=L5.RULES, m9=L5.M9, grading=L5.GRADING, runner=L5.RUNNER)
        manifest.register(c, exam_version_id="ev1", course_id="c1", manifest=body, selected_card="C2")
        manifest.approve(c, "ev1", "p1", resolver=manifest.GitResolver(L5.REPO_ROOT, L5.head_commit()),
                         required_items=L5.L5_ITEMS, required_prefixes=L5.L5_PREFIXES)
        self.n = 0
        if self.with_attempt:
            L5.add_frozen_attempt(c, "a1", "s1")
            c.execute("UPDATE attempts SET state='DRAFT', revision=1 WHERE attempt_id='a1'")
            written.submit_answer(c, "a1", "stack_rationale", {"body": ANSWER_FILE.read_text(encoding="utf-8")},
                                  actor_id="s1", request_id="w1", expected_revision=1)
            c.execute("UPDATE attempts SET state='FROZEN', revision=2 WHERE attempt_id='a1'")
            L5.setup_oral_pending(c, "a1", "s1")
        svc.install(self.app.ctx, svc.Services.detect())

    def client(self, user_id: str) -> Client:
        c = Client(self.app)
        c.cookies[COOKIE_NAME] = sign_session(SECRET, user_id)
        return c

    def rid(self) -> str:
        self.n += 1
        return f"ui-prof-{self.n}"

    def get(self, user_id: str, path: str):
        return self.client(user_id).get(path)

    def post(self, path: str, fields: dict, user_id: str = "p1", revision: str = "6"):
        data = {"request_id": self.rid(), "revision": revision}
        data.update(fields)
        return form_post(self.client(user_id), path, data)


class RosterTest(V2Base):
    def test_roster_lists_student_with_clickable_row_and_links(self):
        r = self.get("p1", "/ui/roster")
        self.assertEqual(r.status, 200, r.text)
        for text in ("Students", "Student One", "/ui/roster/a1", "Schedule", 'href="/ui/schedule"', "/ui/points/ev1",
                     "No.", "Before", "After", "Total", "row-anchor", "&gt;"):
            self.assertIn(text, r.text)

    def test_header_sort_links_and_sort_params(self):
        text = self.get("p1", "/ui/roster").text
        for key in ("no", "name", "before", "after", "total"):
            self.assertIn(f"/ui/roster?sort={key}&amp;dir=", text)
        for query in ("sort=total&dir=desc", "sort=name&dir=asc", "sort=bogus"):
            self.assertEqual(self.get("p1", "/ui/roster?" + query).status, 200)

    def test_pending_oral_attempt_is_flagged_with_check(self):
        text = self.get("p1", "/ui/roster").text
        self.assertIn("row-link flagged", text)
        self.assertIn("Check", text)

    def test_student_cannot_open_roster_or_review(self):
        self.assertEqual(self.get("s1", "/ui/roster").status, 403)
        self.assertEqual(self.get("s1", "/ui/roster/a1").status, 403)


class ReviewTest(V2Base):
    def test_review_shows_items_proposal_and_blocks_ready(self):
        r = self.get("p1", "/ui/roster/a1")
        self.assertEqual(r.status, 200, r.text)
        for text in ITEM_LABELS + ("Before", "After", "Total", "AI claim check (not scored)",
                                   "AI gives each verdict. The program checks that the quoted lines exist in the code. You decide the points.", "Why this stack", "Design intent"):
            self.assertIn(text, r.text)
        self.assertRegex(r.text, r"<button[^>]*disabled>Mark ready")
        self.assertIn("Still to decide", r.text)

    def test_proposal_never_becomes_a_score(self):
        view = review.review_view(self.conn, "a1", machine_inputs=L5.stub_machine_inputs,
                                  resolver=manifest.GitResolver(L5.REPO_ROOT, L5.head_commit()))
        item = next(i for i in view["items"] if i["item_id"] == "stack_rationale")
        self.assertIsNotNone(item["proposal"])
        self.assertTrue(item["points"].get("pending"))
        self.assertIn("p1_judgment.stack_rationale", " ".join(view["missing"]))

    def test_decision_buttons_post_and_mark_chosen(self):
        r = self.post("/ui/roster/a1/decision/stack_rationale", {"choice": "right"})
        self.assertEqual(r.status, 303, r.text)
        page = self.get("p1", "/ui/roster/a1").text
        self.assertIn("is-chosen", page)
        self.assertIn("✓ Right", page)

    def test_bad_choice_and_unknown_field_are_rejected(self):
        self.assertGreaterEqual(self.post("/ui/roster/a1/decision/stack_rationale", {"choice": "great"}).status, 400)
        self.assertGreaterEqual(self.post("/ui/roster/a1/presentation", {"field": "nope", "choice": "right"}).status, 400)

    def test_server_409_is_shown_as_error_page(self):
        r = self.post("/ui/roster/a1/finalize", {})
        self.assertEqual(r.status, 409, r.text)
        self.assertIn("409", r.text)
        r = self.post("/ui/roster/a1/ready", {})
        self.assertEqual(r.status, 409, r.text)

    def test_full_flow_through_screens_to_final(self):
        post = self.post
        self.assertEqual(post("/ui/roster/a1/decision/stack_rationale", {"choice": "right"}).status, 303)
        self.assertEqual(post("/ui/roster/a1/decision/design_intent", {"choice": "partly"}).status, 303)
        self.assertEqual(post("/ui/roster/a1/presentation", {"field": "craft", "choice": "right"}).status, 303)
        self.assertEqual(post("/ui/roster/a1/presentation", {"field": "delivery", "choice": "partly"}).status, 303)
        for q in ("q1", "q2"):
            body = L5.oral_body("a1", q, parts={"score": {"num": 5, "den": 2}})
            fields = {"question_id": q, "clause_id": body["clause_id"], "question_variant_id": body["question_variant_id"],
                      "target_spec_sha": body["target_spec_sha"], "target_code_sha": body["target_code_sha"],
                      "target_student_test_sha": body["target_student_test_sha"], "memo": "ok", "mode": "in_person",
                      "part_score": "5/2"}
            self.assertEqual(post("/ui/roster/a1/oral", fields).status, 303)
        # Q4 と教授の枠（口頭以外の機械の枠・仕様の再判定）は L5 の道で入れる
        for slot, a in ((1, 1), (2, 0)):
            quiz.record_q4(self.conn, f"quiz-a1-{slot}", {"q4_a": a, "q4_b": {"num": 1, "den": 2}}, scored_by="p1",
                           request_id=f"q4-{slot}", expected_revision=6, machine_scorer=L5.stub_machine_scorer)
        grade.record_professor_inputs(self.conn, "a1", {"p2_revision.spec_revision": {"num": 5, "den": 2},
                                                        "p2_turn_decision": 5}, actor_id="p1", request_id="pi-1",
                                      expected_revision=6)
        page = self.get("p1", "/ui/roster/a1").text
        self.assertNotRegex(page, r"<button[^>]*disabled>Mark ready")
        self.assertEqual(post("/ui/roster/a1/ready", {}).status, 303)
        self.assertEqual(L5.state_of(self.conn, "a1"), ("READY", 7))
        page = self.get("p1", "/ui/roster/a1").text
        # M9 の分類が無いうちは、READY でも Finalize を押せない（理由つき）
        self.assertRegex(page, r"<button[^>]*disabled>Finalize")
        # M8・M9 の行が無いうちは L5 が 409 にし、画面はエラー画面で見せる
        r = post("/ui/roster/a1/finalize", {}, revision="7")
        self.assertEqual(r.status, 409, r.text)
        L5.add_day4_rows(self.conn, "a1")
        self.assertNotRegex(self.get("p1", "/ui/roster/a1").text, r"<button[^>]*disabled>Finalize")
        r = post("/ui/roster/a1/finalize", {}, revision="7")
        self.assertEqual(r.status, 303, r.text)
        self.assertEqual(L5.state_of(self.conn, "a1"), ("FINAL", 8))
        self.assertIn("Finalized", self.get("p1", "/ui/roster/a1").text)


class InputsThroughScreensTest(V2Base):
    """旧画面に行かなくても、1人分の画面だけで READY にできる（Spec revision・Turn decision・Q4・M9）。"""

    def _score_everything_else(self):
        post = self.post
        post("/ui/roster/a1/decision/stack_rationale", {"choice": "right"})
        post("/ui/roster/a1/decision/design_intent", {"choice": "partly"})
        post("/ui/roster/a1/presentation", {"field": "craft", "choice": "right"})
        post("/ui/roster/a1/presentation", {"field": "delivery", "choice": "partly"})
        for q in ("q1", "q2"):
            body = L5.oral_body("a1", q, parts={"score": {"num": 5, "den": 2}})
            post("/ui/roster/a1/oral", {
                "question_id": q, "clause_id": body["clause_id"], "question_variant_id": body["question_variant_id"],
                "target_spec_sha": body["target_spec_sha"], "target_code_sha": body["target_code_sha"],
                "target_student_test_sha": body["target_student_test_sha"], "memo": "ok", "mode": "in_person",
                "part_score": "5/2"})

    def test_page_shows_inputs_with_v2_levels_and_quick_check_form(self):
        text = self.get("p1", "/ui/roster/a1").text
        for needle in ("Your scores", "Spec revision", "Turn decision", "Quick check answers", "Q4 part a", "Q4 part b",
                       'name="p2_revision.spec_revision"', 'name="p2_turn_decision"', "/ui/roster/a1/inputs"):
            self.assertIn(needle, text)
        turn = re.search(r'<select class="input" name="p2_turn_decision"[^>]*>(.*?)</select>', text, re.S).group(1)
        self.assertEqual(re.findall(r'<option value="([^"]*)"', turn), ["", "0", "5/2", "5"])  # v2 は 0・2.5・5

    def test_old_record_page_uses_v2_fields_and_levels(self):
        text = self.get("p1", "/ui/attempts/a1").text
        self.assertNotIn("reason and alternative", text)
        self.assertNotIn("cost and responsibility", text)
        turn = re.search(r'<select class="input" name="p2_turn_decision"[^>]*>(.*?)</select>', text, re.S).group(1)
        self.assertEqual(re.findall(r'<option value="([^"]*)"', turn), ["", "0", "5/2", "5"])
        self.assertEqual(self.post("/ui/attempts/a1/professor_inputs", {"p2_turn_decision": "5"}).status, 303)

    def test_v2_turn_decision_ten_is_rejected_by_l5(self):
        r = self.post("/ui/roster/a1/inputs", {"p2_turn_decision": "10"})
        self.assertEqual(r.status, 422, r.text)

    def test_empty_input_is_rejected(self):
        self.assertGreaterEqual(self.post("/ui/roster/a1/inputs", {}).status, 400)

    def test_ready_with_screens_only(self):
        self._score_everything_else()
        post = self.post
        self.assertEqual(post("/ui/roster/a1/inputs", {"p2_revision.spec_revision": "5/2", "p2_turn_decision": "5"}).status, 303)
        for slot in (1, 2):
            r = post(f"/ui/roster/a1/quizzes/quiz-a1-{slot}/q4", {"q4_a": "1", "q4_b": "1/2"})
            self.assertEqual(r.status, 303, r.text)
        page = self.get("p1", "/ui/roster/a1").text
        self.assertIn("Q4 scored", page)
        self.assertIn('<option value="5/2" selected>2.5', page)  # 選んだ値が戻る
        self.assertIn('<option value="1/2" selected>0.5', page)
        self.assertNotRegex(page, r"<button[^>]*disabled>Mark ready")
        self.assertEqual(post("/ui/roster/a1/ready", {}).status, 303)
        self.assertEqual(L5.state_of(self.conn, "a1"), ("READY", 7))

    def test_q4_of_another_attempt_is_not_found(self):
        self.assertEqual(self.post("/ui/roster/a1/quizzes/nope/q4", {"q4_a": "1", "q4_b": "1"}).status, 404)

    def test_m9_section_in_ready_state_with_roster_back_link(self):
        self._score_everything_else()
        self.post("/ui/roster/a1/inputs", {"p2_revision.spec_revision": "5/2", "p2_turn_decision": "5"})
        for slot in (1, 2):
            self.post(f"/ui/roster/a1/quizzes/quiz-a1-{slot}/q4", {"q4_a": "1", "q4_b": "1/2"})
        self.post("/ui/roster/a1/ready", {})
        page = self.get("p1", "/ui/roster/a1").text
        for needle in ("Reading sample", "Run a reading sample before you finalize.", "Run reading sample",
                       'name="back" value="/ui/roster/a1"', "/ui/exam_versions/ev1/m9/batches"):
            self.assertIn(needle, page)

    def test_m9_back_goes_to_one_person_screen_only_for_safe_paths(self):
        self._score_everything_else()
        fields = {"cutoff_jst": "2026-01-01T00:00:00+09:00", "back": "https://evil.example/"}
        r = self.post("/ui/exam_versions/ev1/m9/batches", fields, revision="0")
        self.assertEqual(r.status, 303, r.text)
        location = {k.lower(): v for k, v in r.headers}.get("location")
        self.assertEqual(location, "/ui/")
        fields["back"] = "/ui/roster/a1"
        r = self.post("/ui/exam_versions/ev1/m9/batches", fields, revision="1")
        self.assertEqual(r.status, 303, r.text)
        self.assertEqual({k.lower(): v for k, v in r.headers}.get("location"), "/ui/roster/a1")


class PointsTest(V2Base):
    with_attempt = False

    def values(self, **over) -> dict:
        v = {"behavior": "20", "spec": "15", "written": "20", "change": "15", "quick_check": "10", "slides": "10", "oral": "10"}
        v.update(over)
        return v

    def form(self, **over) -> dict:
        page = self.get("p1", "/ui/points/ev1").text
        return {"versions": hidden_value(page, "versions"), **self.values(**over)}

    def test_points_page_lists_seven_items(self):
        r = self.get("p1", "/ui/points/ev1")
        self.assertEqual(r.status, 200, r.text)
        for label in ITEM_LABELS:
            self.assertIn(label, r.text)
        self.assertIn("/ 100", r.text)
        self.assertEqual(self.get("s1", "/ui/points/ev1").status, 403)

    def test_save_valid_points_then_reload(self):
        r = form_post(self.client("p1"), "/ui/points/ev1", self.form(behavior="25", slides="5"))
        self.assertEqual(r.status, 303, r.text)
        view = points_mod.points_view(self.conn, "ev1", manifest.GitResolver(L5.REPO_ROOT, L5.head_commit()))
        self.assertEqual(view["points"]["behavior"], 25)
        self.assertEqual(view["versions"], 1)
        self.assertIn('value="25"', self.get("p1", "/ui/points/ev1").text)

    def test_total_not_100_is_422_and_keeps_values(self):
        r = form_post(self.client("p1"), "/ui/points/ev1", self.form(behavior="30"))
        self.assertEqual(r.status, 422, r.text)
        self.assertIn("Not saved", r.text)
        self.assertIn('value="30"', r.text)
        self.assertEqual(points_mod.points_view(self.conn, "ev1")["versions"], 0)

    def test_non_integer_is_rejected(self):
        r = form_post(self.client("p1"), "/ui/points/ev1", self.form(spec="abc"))
        self.assertGreaterEqual(r.status, 400)
        self.assertIn("Not saved", r.text)

    def test_stale_version_count_is_409(self):
        fields = self.form(behavior="25", slides="5")
        self.assertEqual(form_post(self.client("p1"), "/ui/points/ev1", fields).status, 303)
        r = form_post(self.client("p1"), "/ui/points/ev1", fields)  # versions=0 のまま再送
        self.assertEqual(r.status, 409, r.text)


class PublishedPointsTest(V2Base):
    def test_locked_after_publication(self):
        page = self.get("p1", "/ui/points/ev1").text
        self.assertIn("Locked", page)
        # 第2回レビュー：押せない保存ボタンは出さず、数字だけを見せる
        self.assertNotIn("Save points", page)
        self.assertIn("Published \u00b7 Read-only", page)
        self.assertNotRegex(page, r'<input[^>]*type="number"')
        fields = {"versions": "0", "behavior": "25", "spec": "15", "written": "20", "change": "15",
                  "quick_check": "10", "slides": "5", "oral": "10"}
        r = form_post(self.client("p1"), "/ui/points/ev1", fields)
        self.assertEqual(r.status, 409, r.text)


class V1ExamTest(L5.TempDirTest):
    """v1 の rubric の試験は、今までどおり動く（1人分は全記録へ案内する）。"""

    def setUp(self):
        super().setUp()
        config = Config(data_dir=self.tmp / "data", secret=SECRET)
        config.grading_machine_inputs = L5.stub_machine_inputs
        config.quiz_machine_scorer = L5.stub_machine_scorer
        self.app = make_app(config)
        self.conn = self.app.ctx.connect()
        self.addCleanup(self.conn.close)
        L5.seed_course(self.conn)
        L5.add_frozen_attempt(self.conn, "a1", "s1")
        svc.install(self.app.ctx, svc.Services.detect())

    def get(self, user_id: str, path: str):
        c = Client(self.app)
        c.cookies[COOKIE_NAME] = sign_session(SECRET, user_id)
        return c.get(path)

    def test_roster_review_and_points_for_v1(self):
        r = self.get("p1", "/ui/roster")
        self.assertEqual(r.status, 200, r.text)
        self.assertIn("/ui/roster/a1", r.text)
        r = self.get("p1", "/ui/roster/a1")
        self.assertEqual(r.status, 200, r.text)
        self.assertIn("Open full record", r.text)
        r = self.get("p1", "/ui/points/ev1")
        self.assertEqual(r.status, 200, r.text)
        self.assertIn("fixed points", r.text)

    def test_professor_home_links_to_roster_and_points(self):
        home = self.get("p1", "/ui/").text
        self.assertIn("/ui/roster?exam=ev1", home)
        self.assertIn("/ui/points/ev1", home)
