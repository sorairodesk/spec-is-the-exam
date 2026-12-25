"""L6 提出：学生の 1（Submit your repo）・2（It runs）・5（Submit again）段階目。

GitHub の取得は偽の intake で行い、ネットワークを使わない。スライドの PDF は L3 の実物（証拠の Git）に置く。
学生コードは文字列・バイト列として渡すだけで、読み込みも実行もしない。
"""

import dataclasses
import json
import unittest
from unittest import mock

from n1.api.ui import submit_steps
from n1.contracts import AttemptState
from n1.core import attempts
from n1.web import services as svc
from n1.web.pages import submit_steps as pages
from l6_helpers import StubChange, UiTest, form_post, forms_to, hidden_fields, hidden_value, stub_freeze
from test_ui_day3 import StubQuizFlow
import test_ui_intake as intake_tests

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


class Fixture(UiTest):
    """学生の Attempt を作り、偽の intake と freeze を差し込む。"""

    def setUp(self):
        super().setUp()
        self.intake = intake_tests.FakeIntake()
        self.freeze = intake_tests.RecordingFreeze(stub_freeze)
        self.flow = StubQuizFlow()
        self.change = StubChange()
        self.freeze_p2 = intake_tests.RecordingFreeze(self.flow.freeze_p2)
        svc.install(self.app.ctx, svc.Services(
            spec=svc.SpecGateSlot(freeze=self.freeze, freeze_p2=self.freeze_p2),
            change=svc.ChangeSlot(release=self.change.release, card_for_attempt=self.change.card_for_attempt,
                                  submit_prediction=self.change.submit_prediction),
            intake=intake_tests.intake_slot(self.intake),
        ))
        self.student = self.login("student")
        self.aid = self.student_attempt(self.student)
        self.student_id = self.student.get("/demo/switch?role=student").json()["user_id"]
        self.assertEqual(self.save_draft(self.student, self.aid).status, 303)

    def conn(self):
        conn = self.app.ctx.connect()
        self.addCleanup(conn.close)
        return conn

    def to_frozen(self):
        stub_freeze(self.conn(), self.aid, actor_id=self.student_id, request_id="fz", expected_revision=1)

    def to_revising(self, *, ticket: bool = True):
        self.to_frozen()
        conn = self.conn()
        att = attempts.get_attempt(conn, self.aid)
        prof = conn.execute("SELECT user_id FROM enrollments WHERE course_id=? AND role='professor'",
                            (att.course_id,)).fetchone()[0]
        self.change.release(conn, att.exam_version_id, prof)
        self.change.submit_prediction(conn, self.aid, change_set=["A2"], keep_set=["A8"], reasons={"change": "期間"},
                                      actor_id=self.student_id, request_id="pr", expected_revision=3)
        if ticket:
            self.change.add_ticket(conn, self.aid, self.student_id)
        self.assertEqual(attempts.get_attempt(conn, self.aid).state, AttemptState.REVISING)

    def fields(self, path: str, **over) -> dict:
        page = self.student.get(path).text
        fields = {"request_id": hidden_value(page, "request_id"), "revision": hidden_value(page, "revision")}
        fields.update(over)
        return fields


class RepoStepTest(Fixture):
    def test_form_has_url_branch_folder_zip_deadline_and_stage(self):
        page = self.student.get(f"/ui/attempts/{self.aid}/submit").text
        self.assertIn("Submit your repo", page)
        self.assertIn("Deadline", page)
        self.assertIn('name="github_url"', page)
        self.assertIn('name="github_ref" value="main"', page)
        self.assertIn('name="folder"', page)
        self.assertIn('name="zip"', page)
        self.assertIn('enctype="multipart/form-data"', page)
        self.assertIn(f'action="/ui/attempts/{self.aid}/freeze"', page)
        self.assertEqual(hidden_value(page, "next"), "runs")
        self.assertIn("Step 1 of 8", page)
        self.assertEqual(page.count('<li class="stage'), 8)

    def test_github_submission_goes_to_intake_then_runs_page(self):
        path = f"/ui/attempts/{self.aid}/submit"
        r = intake_tests.multipart_post(
            self.student, f"/ui/attempts/{self.aid}/freeze",
            self.fields(path, next="runs", github_url="https://github.com/owner/repo", github_ref="main"))
        self.assertEqual(r.status, 303, r.text[:300])
        self.assertEqual(dict(r.headers).get("Location"), f"/ui/attempts/{self.aid}/runs")
        self.assertEqual(self.intake.calls, [("github", "https://github.com/owner/repo", "main")])
        self.assertEqual(attempts.get_attempt(self.conn(), self.aid).state, AttemptState.FROZEN)

    def test_stored_artifact_button_follows_the_form_and_goes_to_the_runs_page(self):
        page = self.student.get(f"/ui/attempts/{self.aid}/submit").text
        main, demo = forms_to(page, f"/ui/attempts/{self.aid}/freeze")
        fields = hidden_fields(demo)
        self.assertEqual((fields["use_stored_artifact"], fields["next"]), ("1", "runs"))
        self.assertNotEqual(fields["request_id"], hidden_fields(main)["request_id"])
        r = form_post(self.student, f"/ui/attempts/{self.aid}/freeze", fields)
        self.assertEqual(r.status, 303, r.text[:300])
        self.assertEqual(dict(r.headers).get("Location"), f"/ui/attempts/{self.aid}/runs")
        self.assertEqual(self.freeze.calls, [{"use_stored_artifact": True}])

    def test_unknown_next_is_ignored(self):
        path = f"/ui/attempts/{self.aid}/submit"
        r = intake_tests.multipart_post(
            self.student, f"/ui/attempts/{self.aid}/freeze",
            self.fields(path, next="//evil.example/x", github_url="https://github.com/owner/repo", github_ref="main"))
        self.assertEqual(r.status, 200, r.text[:300])  # 今までどおり、取り込み結果つきの詳細画面
        self.assertIn("Import result (Part 1)", r.text)

    def test_after_submission_form_is_replaced_by_link_to_result(self):
        self.to_frozen()
        page = self.student.get(f"/ui/attempts/{self.aid}/submit").text
        self.assertNotIn('name="github_url"', page)
        self.assertIn("Submitted", page)
        self.assertIn(f'/ui/attempts/{self.aid}/runs', page)

    def test_not_connected_is_shown_without_freeze(self):
        svc.install(self.app.ctx, svc.Services(intake=intake_tests.intake_slot(self.intake)))
        page = self.student.get(f"/ui/attempts/{self.aid}/submit").text
        self.assertIn("Not connected", page)
        self.assertNotIn('name="github_url"', page)

    def test_upload_not_connected_hides_files_and_keeps_urlencoded(self):
        svc.install(self.app.ctx, svc.Services(
            spec=svc.SpecGateSlot(freeze=self.freeze), intake=intake_tests.intake_slot(self.intake, upload=False)))
        page = self.student.get(f"/ui/attempts/{self.aid}/submit").text
        self.assertNotIn("multipart/form-data", page)
        self.assertNotIn('name="folder"', page)
        self.assertIn('name="github_url"', page)

    def test_professor_cannot_open_student_form(self):
        prof = self.login("professor")
        self.assertEqual(prof.get(f"/ui/attempts/{self.aid}/submit").status, 403)

    def test_old_form_links_to_step_view(self):
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        self.assertIn(f'href="/ui/attempts/{self.aid}/submit"', page)


class RunsStepTest(Fixture):
    def test_before_submission_nothing_is_claimed(self):
        page = self.student.get(f"/ui/attempts/{self.aid}/runs").text
        self.assertIn("Not submitted yet", page)
        self.assertNotIn("Checked", page)
        self.assertIn("Step 2 of 8", page)

    def test_without_source_everything_is_not_checked(self):
        self.to_frozen()
        page = self.student.get(f"/ui/attempts/{self.aid}/runs").text
        for label in ("Branch main", "just setup", "just run", "Contract run"):
            self.assertIn(label, page)
        self.assertNotIn(">Checked<", page)
        self.assertNotIn(">Failed<", page)
        # 必須の確認は契約の実行だけ（出どころが分からないので他は「Not applicable」へ）。未実行のまま 0 件通過と出す
        self.assertIn("0 of 1 required checks passed", page)
        self.assertEqual(page.count(">Not checked<"), 1)
        self.assertIn("Not applicable at this stage", page)
        self.assertIn("Fake run, not executed", page)  # スタブの契約 Run は runner=fake

    def test_github_main_is_checked_and_sha_shown_but_just_stays_not_checked(self):
        self.to_frozen()
        source = {"kind": "github", "repo": "owner/repo", "ref": "main", "commit_sha": "c" * 40}
        with mock.patch.object(submit_steps, "p1_source", return_value=source):
            page = self.student.get(f"/ui/attempts/{self.aid}/runs").text
        self.assertIn("c" * 40, page)
        self.assertEqual(page.count(">Checked<"), 1)  # Branch main だけ
        self.assertIn(">Not checked<", page)

    def test_github_other_branch_is_failed(self):
        self.to_frozen()
        source = {"kind": "github", "repo": "owner/repo", "ref": "dev", "commit_sha": "c" * 40}
        with mock.patch.object(submit_steps, "p1_source", return_value=source):
            page = self.student.get(f"/ui/attempts/{self.aid}/runs").text
        self.assertIn("Branch dev was submitted, not main", page)
        self.assertNotIn(">Checked<", page)

    def _runs_page_with(self, source):
        self.to_frozen()
        with mock.patch.object(submit_steps, "p1_source", return_value=source):
            return self.student.get(f"/ui/attempts/{self.aid}/runs").text

    def test_justfile_found_with_both_recipes(self):
        page = self._runs_page_with({"kind": "folder", "justfile": True, "recipes": {"setup": True, "run": True}})
        self.assertIn("recipe setup", page)
        self.assertIn(">Found<", page)
        self.assertEqual(page.count(">Defined (static)<"), 2)
        self.assertNotIn(">Missing<", page)
        self.assertNotIn(">Checked<", page)  # just setup・just run は実行していない
        # 必須は契約の実行・justfile・recipe 2 件の 4 件。契約の実行が未実行なので 3 件通過
        self.assertIn("3 of 4 required checks passed", page)
        self.assertEqual(page.count(">Not checked<"), 1)

    def test_justfile_not_found_and_recipe_missing(self):
        page = self._runs_page_with({"kind": "zip", "justfile": False, "recipes": {"setup": False, "run": False}})
        self.assertIn(">Not found<", page)
        self.assertEqual(page.count(">Missing<"), 2)
        self.assertNotIn(">Defined (static)<", page)
        page = self._runs_page_with({"kind": "zip", "justfile": True, "recipes": {"setup": True, "run": False}})
        self.assertIn(">Found<", page)
        self.assertEqual(page.count(">Defined (static)<"), 1)
        self.assertEqual(page.count(">Missing<"), 1)

    def test_justfile_not_inspected_is_not_checked(self):
        page = self._runs_page_with({"kind": "folder", "justfile": True, "recipes": None})
        self.assertIn(">Found<", page)
        self.assertNotIn(">Defined (static)<", page)
        self.assertNotIn(">Missing<", page)
        page = self._runs_page_with({"kind": "github", "ref": "main"})  # 結果の鍵がない
        self.assertNotIn(">Found<", page)
        self.assertNotIn(">Not found<", page)

    def test_failed_and_pending_required_checks_are_never_hidden_under_not_applicable(self):
        page = self._runs_page_with({"kind": "zip", "justfile": False, "recipes": {"setup": True, "run": False}})
        shown, _, hidden = page.partition("Not applicable at this stage")
        self.assertIn("1 of 4 required checks passed", page)
        for text in (">Not found<", ">Missing<", "Contract run"):
            self.assertIn(text, shown)
            self.assertNotIn(text, hidden)
        self.assertIn("Setup command (just setup)", hidden)
        self.assertIn("Branch main", hidden)  # zip 提出には当てはまらない

    def test_headline_is_green_only_when_every_required_check_passed(self):
        rows = pages.required_checks(pages.runs_facts({"kind": "github", "ref": "main"}, {
            "status": "ok", "result_json": json.dumps({"runner": "podman"})}))
        self.assertIn("2 of 2 required checks passed", pages.runs_headline(rows))
        self.assertIn("chip-ok", pages.runs_headline(rows))
        failed = pages.required_checks(pages.runs_facts({"kind": "github", "ref": "dev"}, None))
        self.assertIn("chip-bad", pages.runs_headline(failed))
        pending = pages.required_checks(pages.runs_facts(None, None))
        self.assertIn("chip-warn", pages.runs_headline(pending))

    def test_facts_pure_function(self):
        ok = {"status": "ok", "result_json": json.dumps({"runner": "podman"})}
        infra = {"status": "infra_error", "result_json": "{}"}
        fake = {"status": "ok", "result_json": json.dumps({"runner": "fake"})}
        self.assertEqual(pages.runs_facts({"kind": "zip"}, ok)["branch"], pages.NOT_CHECKED)
        self.assertEqual(pages.runs_facts(None, ok)["contract"], pages.CHECKED)
        self.assertEqual(pages.runs_facts(None, infra)["contract"], pages.FAILED)
        self.assertEqual(pages.runs_facts(None, fake)["contract"], pages.NOT_CHECKED)
        self.assertEqual(pages.runs_facts(None, None)["contract"], pages.NOT_CHECKED)
        self.assertEqual(pages.runs_facts("junk", None)["commit"], "")


class AgainStepTest(Fixture):
    def path(self) -> str:
        return f"/ui/attempts/{self.aid}/again"

    def upload(self, data: bytes, name: str = "slides.pdf", **over):
        fields = over if "request_id" in over else self.fields(self.path(), **over)
        return intake_tests.multipart_post(self.student, f"/ui/attempts/{self.aid}/slides", fields,
                                           [("slides", name, data)])

    def test_closed_while_authoring(self):
        page = self.student.get(self.path()).text
        self.assertIn("Submit again", page)
        self.assertIn("Deadline", page)
        self.assertIn("Step 5 of 8", page)
        self.assertNotIn('name="slides"', page)
        self.assertNotIn("/freeze_p2", page)
        self.assertGreaterEqual(page.count("Not open yet") + page.count("Closed"), 2)

    def test_frozen_opens_slides_but_not_code(self):
        self.to_frozen()
        page = self.student.get(self.path()).text
        self.assertIn('name="slides"', page)
        self.assertIn('enctype="multipart/form-data"', page)
        self.assertNotIn("/freeze_p2", page)
        self.assertIn("No slides yet", page)

    def test_slides_upload_is_stored_and_shown(self):
        self.to_frozen()
        r = self.upload(PDF)
        self.assertEqual(r.status, 303, r.text[:300])
        self.assertEqual(dict(r.headers).get("Location"), self.path())
        page = self.student.get(self.path()).text
        import hashlib
        self.assertIn(hashlib.sha256(PDF).hexdigest(), page)
        self.assertIn(f"{len(PDF)} bytes", page)
        self.assertEqual(self.student.get(f"/attempts/{self.aid}/slides").body, PDF)  # L3 の取り出し口と同じ中身

    def test_non_pdf_is_422_and_nothing_is_stored(self):
        self.to_frozen()
        r = self.upload(b"not a pdf")
        self.assertEqual(r.status, 422, r.text[:200])
        self.assertIn("No slides yet", self.student.get(self.path()).text)

    def test_missing_file_is_422(self):
        self.to_frozen()
        fields = self.fields(self.path())
        r = intake_tests.multipart_post(self.student, f"/ui/attempts/{self.aid}/slides", fields, [])
        self.assertEqual(r.status, 422, r.text[:200])

    def test_upload_before_p1_freeze_is_409(self):
        r = self.upload(PDF, request_id="ui-" + "b" * 32, revision="1")
        self.assertEqual(r.status, 409, r.text[:200])

    def test_professor_cannot_upload(self):
        self.to_frozen()
        prof = self.login("professor")
        r = intake_tests.multipart_post(prof, f"/ui/attempts/{self.aid}/slides",
                                        {"request_id": "ui-" + "a" * 32, "revision": "3"}, [("slides", "s.pdf", PDF)])
        self.assertEqual(r.status, 403, r.text[:200])

    def test_slides_module_missing_shows_not_connected(self):
        self.to_frozen()
        svc.install(self.app.ctx, dataclasses.replace(svc.for_ctx(self.app.ctx), slides=svc.SlidesSlot()))
        page = self.student.get(self.path()).text
        self.assertIn("Slides upload: Not connected", page)
        r = self.upload(PDF, request_id="ui-" + "c" * 32, revision="3")
        self.assertEqual(r.status, 503, r.text[:200])

    def test_revising_opens_code_resubmission_with_main_default(self):
        self.to_revising()
        page = self.student.get(self.path()).text
        self.assertIn(f'action="/ui/attempts/{self.aid}/freeze_p2"', page)
        self.assertEqual(hidden_value(page, "next"), "again")
        self.assertIn('name="github_ref" value="main"', page)
        self.assertIn('name="slides"', page)  # REVISING でもスライドは出せる

    def test_p2_github_resubmission_redirects_back_here(self):
        self.to_revising()
        r = intake_tests.multipart_post(
            self.student, f"/ui/attempts/{self.aid}/freeze_p2",
            self.fields(self.path(), next="again", github_url="https://github.com/owner/repo", github_ref="main"))
        self.assertEqual(r.status, 303, r.text[:300])
        self.assertEqual(dict(r.headers).get("Location"), self.path())
        self.assertEqual(self.intake.calls, [("github", "https://github.com/owner/repo", "main")])
        self.assertEqual(self.freeze_p2.calls[0]["code_files"], {"library_submission.py": intake_tests.CODE})

    def test_p2_stored_artifact_button_returns_here(self):
        self.to_revising()
        main, demo = forms_to(self.student.get(self.path()).text, f"/ui/attempts/{self.aid}/freeze_p2")
        fields = hidden_fields(demo)
        self.assertEqual((fields["use_stored_artifact"], fields["next"]), ("1", "again"))
        self.assertNotEqual(fields["request_id"], hidden_fields(main)["request_id"])
        r = form_post(self.student, f"/ui/attempts/{self.aid}/freeze_p2", fields)
        self.assertEqual(r.status, 303, r.text[:300])
        self.assertEqual(dict(r.headers).get("Location"), self.path())
        self.assertEqual(self.freeze_p2.calls, [{"use_stored_artifact": True}])

    def test_code_shows_submitted_once_p2_snapshot_exists(self):
        self.to_revising()
        self.assertNotIn("Submitted", self.student.get(self.path()).text)
        conn = self.conn()
        conn.execute("INSERT INTO snapshots(snapshot_id, attempt_id, phase, git_ref) VALUES ('sn-p2', ?, 'P2', 'ref')",
                     (self.aid,))
        conn.commit()
        page = self.student.get(self.path()).text
        self.assertIn("Submitted", page)
        self.assertNotIn(f'action="/ui/attempts/{self.aid}/freeze_p2"', page)

    def test_old_p2_form_links_to_step_view(self):
        self.to_revising()
        self.assertIn(f'href="/ui/attempts/{self.aid}/again"', self.student.get(f"/ui/attempts/{self.aid}").text)


class PrerequisitesTest(Fixture):
    """L5 は凍結後に記述と判断を受け付けない。1 段階目で、提出の前に書けること。"""

    def path(self) -> str:
        return f"/ui/attempts/{self.aid}/submit"

    def decision(self, **over):
        fields = self.fields(self.path(), reason="R1 を満たすため、期間を定数にする", rejected_alternative="毎回計算する",
                             cost="変更時に定数を直す")
        fields.update(over)
        return form_post(self.student, f"/ui/attempts/{self.aid}/decision", fields)

    def test_step_one_offers_stack_link_and_decision_form_before_submit(self):
        page = self.student.get(self.path()).text
        self.assertIn(f'href="/ui/attempts/{self.aid}/stack"', page)
        self.assertIn(f'action="/ui/attempts/{self.aid}/decision"', page)
        self.assertIn("Not written yet", page)
        self.assertLess(page.index("/decision"), page.index("/freeze"))

    def test_decision_is_recorded_and_returns_to_step_one(self):
        r = self.decision()
        self.assertEqual(r.status, 303, r.text[:300])
        self.assertEqual(dict(r.headers).get("Location"), self.path())
        row = self.conn().execute("SELECT phase, reason FROM decisions WHERE attempt_id=?", (self.aid,)).fetchall()
        self.assertEqual([(x["phase"], x["reason"]) for x in row], [("P1", "R1 を満たすため、期間を定数にする")])
        self.assertIn("1 recorded", self.student.get(self.path()).text)

    def test_decision_without_requirement_reference_is_422(self):
        r = self.decision(reason="なんとなく")
        self.assertEqual(r.status, 422, r.text[:300])
        self.assertEqual(self.conn().execute("SELECT COUNT(*) FROM decisions").fetchone()[0], 0)

    def test_decision_after_freeze_is_409(self):
        fields = self.fields(self.path())
        self.to_frozen()
        r = form_post(self.student, f"/ui/attempts/{self.aid}/decision",
                      {**fields, "reason": "R1 のため", "rejected_alternative": "別案", "cost": "手間"})
        self.assertEqual(r.status, 409, r.text[:300])

    def test_professor_cannot_record_a_decision(self):
        prof = self.login("professor")
        r = form_post(prof, f"/ui/attempts/{self.aid}/decision",
                      {"request_id": "ui-" + "d" * 32, "revision": "1", "reason": "R1", "rejected_alternative": "x",
                       "cost": "y"})
        self.assertEqual(r.status, 403, r.text[:300])

    def test_frozen_step_one_has_no_prerequisite_forms_and_stack_is_locked(self):
        self.to_frozen()
        page = self.student.get(self.path()).text
        self.assertNotIn("/decision", page)
        locked = self.student.get(f"/ui/attempts/{self.aid}/stack").text
        self.assertIn("Locked. The answer can only be written before the code is submitted. Write it in step 1 first.", locked)
        self.assertNotIn("<textarea", locked)


class SpecOnStepFiveTest(Fixture):
    def setUp(self):
        super().setUp()
        self.saved = []

        def save_spec(conn, attempt_id, spec_json, *, actor_id, request_id, expected_revision):
            self.saved.append(spec_json)

        def latest_spec(conn, attempt_id):
            return {"fields": {"purpose": "貸出を管理する"}, "io_defs": [{"id": "IO1"}],
                    "revision": {"parent_spec_sha": "abc", "note": "期間を変える"}}

        current = svc.for_ctx(self.app.ctx)
        svc.install(self.app.ctx, dataclasses.replace(current, spec=dataclasses.replace(
            current.spec, save_spec=save_spec, latest_spec=latest_spec)))

    def path(self) -> str:
        return f"/ui/attempts/{self.aid}/again"

    def test_revising_shows_spec_form_filled_with_saved_tables(self):
        self.to_revising()
        page = self.student.get(self.path()).text
        self.assertIn(f'action="/ui/attempts/{self.aid}/spec"', page)
        self.assertEqual(hidden_value(page, "next"), "again")
        self.assertIn("貸出を管理する", page)
        self.assertIn("IO1", page)  # 表を空で送って消さない
        self.assertNotIn('name="parent_spec_sha"', page)  # 親はサーバーが決める（interfaces §9.14）

    def test_saving_from_step_five_returns_to_step_five(self):
        self.to_revising()
        fields = self.fields(self.path(), next="again", purpose="新しい目的", io="", classes="", acceptance="",
                             tradeoffs="", io_defs="", classes_def="", terms="", requirements="",
                             acceptance_criteria="", trace="", out_of_scope="", tradeoff_items="",
                             revision_note="21 日", parent_spec_sha="abc")
        r = form_post(self.student, f"/ui/attempts/{self.aid}/spec", fields)
        self.assertEqual(r.status, 303, r.text[:300])
        self.assertEqual(dict(r.headers).get("Location"), self.path())
        self.assertEqual(self.saved[0]["fields"]["purpose"], "新しい目的")

    def test_p2_parent_is_the_frozen_p1_spec_sha_whatever_the_form_says(self):
        """#50：P1 の親が null でも、学生の入力でもなく、凍結した P1 の spec_sha が P2 の親になる。"""
        self.to_revising()
        for forged in ("", "abc", "9" * 64):
            fields = self.fields(self.path(), next="again", purpose="p", io="", classes="", acceptance="", tradeoffs="",
                                 io_defs="", classes_def="", terms="", requirements="", acceptance_criteria="",
                                 trace="", out_of_scope="", tradeoff_items="", revision_note="21 日", parent_spec_sha=forged)
            self.assertEqual(form_post(self.student, f"/ui/attempts/{self.aid}/spec", fields).status, 303)
        self.assertEqual([x["revision"]["parent_spec_sha"] for x in self.saved], ["1" * 64] * 3)
        self.assertEqual([x["revision"]["note"] for x in self.saved], ["21 日"] * 3)

    def test_draft_spec_has_no_parent(self):
        from n1.api.ui import student_spec
        self.assertIsNone(student_spec.spec_from_form({"revision_note": ["x"], "parent_spec_sha": ["abc"]})["revision"]["parent_spec_sha"])

    def test_spec_form_is_hidden_before_revising(self):
        self.to_frozen()
        self.assertNotIn("/spec", self.student.get(self.path()).text)


class PredictionRedirectTest(Fixture):
    def test_prediction_goes_to_the_change_ticket_before_step_five(self):
        self.to_frozen()
        conn = self.conn()
        att = attempts.get_attempt(conn, self.aid)
        prof = conn.execute("SELECT user_id FROM enrollments WHERE course_id=? AND role='professor'",
                            (att.course_id,)).fetchone()[0]
        self.change.release(conn, att.exam_version_id, prof)
        fields = self.fields(f"/ui/attempts/{self.aid}/change", choice_A2="change", choice_A8="keep",
                             choice_A9="keep", reason_A2="R3 の期間が変わる")
        r = form_post(self.student, f"/ui/attempts/{self.aid}/prediction", fields)
        self.assertEqual(r.status, 303, r.text[:300])
        self.assertEqual(dict(r.headers).get("Location"), f"/ui/attempts/{self.aid}/ticket")

    def test_step_five_without_ticket_asks_for_the_ticket_first(self):
        self.to_revising(ticket=False)
        page = self.student.get(f"/ui/attempts/{self.aid}/again").text
        self.assertIn(f'href="/ui/attempts/{self.aid}/ticket"', page)
        self.assertNotIn(f'action="/ui/attempts/{self.aid}/freeze_p2"', page)
        self.assertIn('name="slides"', page)

    def test_step_five_with_ticket_opens_code_resubmission(self):
        self.to_revising(ticket=True)
        page = self.student.get(f"/ui/attempts/{self.aid}/again").text
        self.assertNotIn(f'href="/ui/attempts/{self.aid}/ticket"', page)
        self.assertIn(f'action="/ui/attempts/{self.aid}/freeze_p2"', page)


if __name__ == "__main__":
    unittest.main()
