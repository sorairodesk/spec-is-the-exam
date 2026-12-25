"""L6 最小 UI の受け入れテスト（Day 2）。"""

import contextlib
import importlib.util
import inspect
import json
import sys
import unittest
from unittest import mock

from n1.api import deps
from n1.api.testing import Client
from n1.core import canonical
from n1.web import services as svc
from l6_helpers import (
    SECRET_MARKER,
    StubChange,
    StubGate,
    StubGenerate,
    StubProvider,
    UiTest,
    form_post,
    hidden_value,
    stub_freeze,
)


def is_html(resp) -> bool:
    return (resp.header("Content-Type") or "").startswith("text/html")


class LoginAndListTest(UiTest):
    def test_root_and_anonymous_home_show_two_entrances(self):
        root = Client(self.app).get("/")
        self.assertEqual((root.status, root.header("Location")), (303, "/ui/"))
        page = Client(self.app).get("/ui/")
        self.assertEqual(page.status, 200)
        self.assertTrue(is_html(page))
        self.assertIn("Log in as a student", page.text)
        self.assertIn("Log in as a professor", page.text)

    def test_student_login_and_attempt_list(self):
        student = self.login("student")
        self.assertIn(deps.COOKIE_NAME, student.cookies)
        page = student.get("/ui/")
        self.assertEqual(page.status, 200)
        self.assertIn("<h1>Your exam</h1>", page.text)
        aid = self.student_attempt(student)
        self.assertIn(f'href="/ui/attempts/{aid}"', page.text)
        self.assertIn("Before first draft", page.text)

    def test_professor_login_lists_course_attempts_and_release_slot(self):
        prof = self.login("professor")
        page = prof.get("/ui/").text
        # 第2回レビュー：見出しは Exams、学生の表は Students の画面だけに置く（Exams からは「Review students」で進む）
        self.assertIn("<h1>Exams</h1>", page)
        self.assertIn("Review students", page)
        self.assertNotIn("Demo Student", page)
        self.assertIn("Demo Student", prof.get("/ui/roster").text)
        self.assertIn("Releasing the change card: Not connected", page)

    def test_switch_roles_inside_own_course(self):
        client = self.login("student")
        aid = self.student_attempt(client)
        r = form_post(client, "/ui/switch", {"role": "professor"})
        self.assertEqual(r.status, 303)
        page = client.get("/ui/").text
        self.assertIn("<h1>Exams</h1>", page)
        self.assertIn(aid, client.get("/ui/roster").text)
        form_post(client, "/ui/switch", {"role": "student"})
        self.assertIn("<h1>Your exam</h1>", client.get("/ui/").text)

    def test_switch_without_login_is_401_page(self):
        r = form_post(Client(self.app), "/ui/switch", {"role": "professor"})
        self.assertEqual(r.status, 401)
        self.assertTrue(is_html(r))
        self.assertIn('href="/ui/login"', r.text)

    def test_bad_role_is_422_page(self):
        r = form_post(Client(self.app), "/ui/login", {"role": "admin"})
        self.assertEqual(r.status, 422)
        self.assertTrue(is_html(r))

    def test_logout_clears_cookie(self):
        client = self.login("student")
        r = form_post(client, "/ui/logout", {})
        self.assertEqual(r.status, 303)
        self.assertIn("Max-Age=0", r.header("Set-Cookie"))
        self.assertIn("Log in as a student", client.get("/ui/").text)

    def test_static_css_and_no_external_resources(self):
        css = Client(self.app).get("/ui/static/app.css")
        self.assertEqual(css.status, 200)
        self.assertTrue(css.header("Content-Type").startswith("text/css"))
        client = self.login("student")
        aid = self.student_attempt(client)
        for path in ("/ui/", f"/ui/attempts/{aid}", "/ui/login"):
            text = client.get(path).text
            self.assertNotIn("<script", text)
            self.assertNotIn("http://", text)
            self.assertNotIn("https://", text)


class DraftTest(UiTest):
    def setUp(self):
        super().setUp()
        self.student = self.login("student")
        self.aid = self.student_attempt(self.student)

    def test_draft_page_has_form_with_revision_and_request_id(self):
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        self.assertIn("Write the first draft", page)
        self.assertEqual(hidden_value(page, "revision"), "0")
        self.assertTrue(hidden_value(page, "request_id").startswith("ui-"))
        self.assertIn('aria-current="step"', page)
        self.assertIn("before first draft (current)", page)

    def test_save_draft_moves_to_authoring_and_shows_snapshot(self):
        r = self.save_draft(self.student, self.aid)
        self.assertEqual(r.status, 303, r.text)
        self.assertEqual(r.header("Location"), f"/ui/attempts/{self.aid}")
        api = self.student.get(f"/attempts/{self.aid}").json()
        self.assertEqual(api["attempt"]["state"], "AUTHORING")
        expected_doc = {"schema": "n1.spec/v1", "fields": {"purpose": "貸出期間を管理する", "io": "", "classes": "", "acceptance": "", "tradeoffs": ""}}
        self.assertEqual(api["snapshots"][0]["spec_sha"], canonical.sha256(expected_doc))
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        self.assertIn("authoring (Part 1) (current)", page)
        self.assertIn("First draft", page)
        self.assertIn(api["snapshots"][0]["spec_sha"][:12], page)
        self.assertIn("貸出期間を管理する", page)  # 初稿の本文が編集欄・並列表示に出る

    def test_double_submit_is_idempotent_and_new_request_is_409(self):
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        fields = {"request_id": hidden_value(page, "request_id"), "revision": "0", "purpose": "目的", "io": "", "classes": "", "acceptance": "", "tradeoffs": ""}
        self.assertEqual(form_post(self.student, f"/ui/attempts/{self.aid}/draft", fields).status, 303)
        self.assertEqual(form_post(self.student, f"/ui/attempts/{self.aid}/draft", fields).status, 303)
        again = form_post(self.student, f"/ui/attempts/{self.aid}/draft", {**fields, "request_id": "ui-other"})
        self.assertEqual(again.status, 409)
        self.assertTrue(is_html(again))
        self.assertIn("This action is not possible in the current state", again.text)
        stale = form_post(self.student, f"/ui/attempts/{self.aid}/draft", {**fields, "request_id": "ui-third", "revision": "1"})
        self.assertEqual(stale.status, 409)

    def test_empty_draft_is_422_page(self):
        r = self.save_draft(self.student, self.aid, purpose="   ")
        self.assertEqual(r.status, 422)
        self.assertTrue(is_html(r))
        self.assertIn("The input was not accepted", r.text)

    def test_missing_request_id_is_422(self):
        r = form_post(self.student, f"/ui/attempts/{self.aid}/draft", {"revision": "0", "purpose": "x"})
        self.assertEqual(r.status, 422)

    def test_html_is_escaped(self):
        self.save_draft(self.student, self.aid, purpose='<script>alert(1)</script>"&')
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)

    def test_unauthenticated_403_404_pages(self):
        anon = Client(self.app).get(f"/ui/attempts/{self.aid}")
        self.assertEqual(anon.status, 401)
        self.assertTrue(is_html(anon))
        self.assertIn("Login required", anon.text)
        other = self.login("student")
        denied = other.get(f"/ui/attempts/{self.aid}")
        self.assertEqual(denied.status, 403)
        self.assertTrue(is_html(denied))
        self.assertIn("You do not have permission for this action", denied.text)
        other_draft = self.save_draft(self.student, self.aid)  # 本人は保存できる
        self.assertEqual(other_draft.status, 303)
        post_denied = form_post(other, f"/ui/attempts/{self.aid}/draft", {"request_id": "ui-x", "revision": "1", "purpose": "乗っ取り"})
        self.assertEqual(post_denied.status, 403)
        other_prof = self.login("professor")  # 別の合成コースの教授
        self.assertEqual(other_prof.get(f"/ui/attempts/{self.aid}").status, 403)
        missing = self.student.get("/ui/attempts/a_nope")
        self.assertEqual(missing.status, 404)
        self.assertTrue(is_html(missing))

    def test_professor_sees_draft_but_cannot_save_it(self):
        form_post(self.student, "/ui/switch", {"role": "professor"})
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        self.assertIn("The student has not saved a first draft yet", page)
        self.assertNotIn("Save first draft", page)
        r = form_post(self.student, f"/ui/attempts/{self.aid}/draft", {"request_id": "ui-p", "revision": "0", "purpose": "教授が書く"})
        self.assertEqual(r.status, 403)


class NotConnectedTest(UiTest):
    def setUp(self):
        super().setUp()
        self.student = self.login("student")
        self.aid = self.student_attempt(self.student)
        self.assertEqual(self.save_draft(self.student, self.aid).status, 303)

    def test_authoring_page_shows_not_connected_slots(self):
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        for label in ("Format gate: Not connected", "Saving the spec: Not connected", "Code generation: Not connected", "Part 1 submission: Not connected"):
            self.assertIn(label, page)
        self.assertIn("replay of a stored artifact", page)  # 生成方式の表示欄は未接続でも出す

    def test_posting_to_unconnected_service_is_503_page(self):
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        fields = {"request_id": hidden_value(page, "request_id"), "revision": hidden_value(page, "revision"), "purpose": "目的"}
        for action in ("gate", "spec", "generate", "freeze"):
            r = form_post(self.student, f"/ui/attempts/{self.aid}/{action}", fields)
            self.assertEqual(r.status, 503, action)
            self.assertTrue(is_html(r))
            self.assertIn("Not connected", r.text)

    def test_auto_detect_without_modules_is_not_connected(self):
        # L3・L4・L5 の有無に依らず「モジュールがないとき」を作る（None を置くと import が ModuleNotFoundError になる）
        absent = {name: None for name in ("n1.specgate", "n1.generation", "n1.change", "n1.mutation",
                                          "n1.grading", "n1.grading.oral", "n1.grading.quiz", "n1.grading.grade",
                                          "n1.grading.m9", "n1.grading.m8", "n1.grading.readings",
                                          "n1.grading.machine")}
        with mock.patch.dict(sys.modules, absent):
            detected = svc.Services.detect()
        self.assertFalse(detected.spec.gate_connected)
        self.assertIsNone(detected.spec.generate)
        self.assertIsNone(detected.spec.freeze_p2)
        self.assertIsNone(detected.generation.provider)
        for name in ("release", "record_view", "card_for_attempt", "submit_prediction"):
            self.assertIsNone(getattr(detected.change, name), name)
        for name in svc.QUIZ_NAMES:
            self.assertIsNone(getattr(detected.quiz, name), name)
        for names in svc.GRADING_SOURCES.values():
            for name in names:
                self.assertIsNone(getattr(detected.grading, name), name)

    @unittest.skipUnless(importlib.util.find_spec("n1.specgate") is not None, "L3（n1.specgate）がまだない")
    def test_auto_detect_binds_real_l3_generate(self):
        import n1.specgate as spec_mod

        detected = svc.Services.detect()
        self.assertIs(detected.spec.generate, spec_mod.generate)
        # UI が渡すキーワード引数を L3 の generate が受け付ける
        params = inspect.signature(spec_mod.generate).parameters
        for kw in ("actor_id", "request_id", "spec_json", "expected_revision", "provider"):
            self.assertIn(kw, params)

    @unittest.skipUnless(importlib.util.find_spec("n1.change") is not None, "L4（n1.change）がまだない")
    def test_auto_detect_binds_real_l4(self):
        import n1.change as change_mod

        detected = svc.Services.detect()
        for name in ("release", "record_view", "card_for_attempt", "submit_prediction"):
            self.assertIs(getattr(detected.change, name), getattr(change_mod, name), name)
        # UI が渡すキーワード引数を L4 の submit_prediction が受け付ける
        params = inspect.signature(change_mod.submit_prediction).parameters
        for kw in ("change_set", "keep_set", "reasons", "actor_id", "request_id", "expected_revision", "none_change", "none_keep"):
            self.assertIn(kw, params)


class FlowWithStubsTest(UiTest):
    """DRAFT〜REVISING を、L3・L4 のスタブをつないで画面から通す。"""

    def setUp(self):
        super().setUp()
        self.gate = StubGate()
        self.provider = StubProvider()
        self.generate = StubGenerate()
        self.change = StubChange()
        self.saved_specs = []
        svc.install(self.app.ctx, svc.Services(
            spec=svc.SpecGateSlot(parse=self.gate.parse, run_gate=self.gate.run_gate, save_spec=self._save_spec, freeze=stub_freeze,
                                  generate=self.generate),
            generation=svc.GenerationSlot(provider=self.provider),
            change=svc.ChangeSlot(release=self.change.release, record_view=self.change.record_view,
                                  card_for_attempt=self.change.card_for_attempt, submit_prediction=self.change.submit_prediction,
                                  submit_ticket=self.change.submit_ticket, get_ticket=self.change.get_ticket),
        ))
        self.student = self.login("student")
        self.aid = self.student_attempt(self.student)
        self.assertEqual(self.save_draft(self.student, self.aid).status, 303)

    def _save_spec(self, conn, attempt_id, spec_json, *, actor_id, request_id, expected_revision):
        self.saved_specs.append(spec_json)

    def editor_fields(self, **over):
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        fields = {
            "request_id": hidden_value(page, "request_id"), "revision": hidden_value(page, "revision"),
            "purpose": "R3 の期限を管理する", "io": "borrow(state, copy_id, borrower_id, on)", "classes": "LoanPolicy",
            "acceptance": "", "tradeoffs": "画面に直書きしない",
            "requirements": json.dumps([{"id": "R3", "text": "期限", "stability": "volatile", "ops": ["borrow"]}]),
            "acceptance_criteria": "", "io_defs": "", "terms": "", "classes_def": "", "trace": "",
            "out_of_scope": json.dumps(["予約"]), "tradeoff_items": "", "revision_note": "", "parent_spec_sha": "",
        }
        fields.update(over)
        return fields

    def test_gate_result_is_format_not_grade_and_filtered(self):
        r = form_post(self.student, f"/ui/attempts/{self.aid}/gate", self.editor_fields())
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual(self.gate.calls, [{"phase": "P1", "ruleset_version": "F-2026.12.22-1", "dictionary_version": "D-2026.12.22-1"}])
        self.assertIn("Format gate, not a grade.", r.text)
        for text in ("F01", "F06", "△ flag", "－ N/A", "fields.purpose", "曖昧語「適切」", "観測できる値にする"):
            self.assertIn(text, r.text)
        self.assertNotIn(SECRET_MARKER, r.text)
        self.assertNotIn("Format completeness", r.text)  # 学生には率を出さない（総合評点に見えるため）
        self.assertIn("R3 の期限を管理する", r.text)  # 送った内容が編集欄に残る
        api = self.student.get(f"/attempts/{self.aid}").json()
        self.assertEqual(api["attempt"]["revision"], 1)  # 照会では状態を変えない

    def test_bad_table_json_is_422(self):
        r = form_post(self.student, f"/ui/attempts/{self.aid}/gate", self.editor_fields(requirements="{not json"))
        self.assertEqual(r.status, 422)
        r = form_post(self.student, f"/ui/attempts/{self.aid}/gate", self.editor_fields(requirements='{"id": "R1"}'))
        self.assertEqual(r.status, 422)
        r = form_post(self.student, f"/ui/attempts/{self.aid}/gate", self.editor_fields(requirements='[{"w": 1.5}]'))
        self.assertEqual(r.status, 422)

    def test_save_spec_passes_structured_spec(self):
        r = form_post(self.student, f"/ui/attempts/{self.aid}/spec", self.editor_fields())
        self.assertEqual(r.status, 303, r.text)
        spec = self.saved_specs[0]
        self.assertEqual(spec["schema"], "n1.spec/v1")
        self.assertEqual(set(spec["fields"]), {"purpose", "io", "classes", "acceptance", "tradeoffs"})
        self.assertEqual(spec["requirements"][0]["id"], "R3")
        self.assertEqual(spec["out_of_scope"], ["予約"])
        self.assertEqual(spec["acceptance_criteria"], [])

    def test_generation_is_shown_as_replay(self):
        fields = self.editor_fields()
        r = form_post(self.student, f"/ui/attempts/{self.aid}/generate", fields)
        self.assertEqual(r.status, 200, r.text)
        # L3 の generate に、フォームの仕様・revision・request_id と差し込み口の provider を渡す
        call = self.generate.calls[0]
        self.assertEqual(call["expected_revision"], 1)
        self.assertEqual(call["request_id"], fields["request_id"])
        self.assertIs(call["provider"], self.provider)
        self.assertEqual(call["spec_json"]["fields"]["purpose"], "R3 の期限を管理する")
        self.assertEqual(self.provider.calls[0]["phase"], "P1")
        self.assertIn("⟲ Replay of a stored artifact", r.text)
        self.assertIn("a" * 64, r.text)
        self.assertIn("library_submission.py", r.text)
        self.assertIn("5" * 64, r.text)  # meta の spec_sha
        self.assertIn("Recorded artifacts", r.text)

    def test_generation_guard_state_and_owner(self):
        other = self.login("student")
        other_aid = self.student_attempt(other)
        page = other.get(f"/ui/attempts/{other_aid}").text
        r = form_post(other, f"/ui/attempts/{other_aid}/generate", {"request_id": hidden_value(page, "request_id"), "revision": "0", "purpose": "x"})
        self.assertEqual(r.status, 409)  # DRAFT では生成できない（M2）
        form_post(self.student, "/ui/switch", {"role": "professor"})
        r = form_post(self.student, f"/ui/attempts/{self.aid}/generate", {"request_id": "ui-prof", "revision": "1", "purpose": "x"})
        self.assertEqual(r.status, 403)
        self.assertEqual(self.generate.calls, [])
        self.assertEqual(self.provider.calls, [])

    def test_full_flow_draft_to_revising(self):
        # AUTHORING -> FROZEN（L3 スタブ）
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        r = form_post(self.student, f"/ui/attempts/{self.aid}/freeze",
                      {"request_id": hidden_value(page, "request_id"), "revision": hidden_value(page, "revision"),
                       "use_stored_artifact": "1"})
        self.assertEqual(r.status, 303, r.text)
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        self.assertIn("frozen (Part 1 submitted) (current)", page)
        self.assertIn("Wait until the professor releases the change card", page)
        self.assertNotIn("C2", page)  # 公開前に選定カードを学生に出さない
        self.assertEqual(self.student.get(f"/ui/attempts/{self.aid}/change").status, 409)

        # 学生は公開できない
        ev =self.student.get(f"/attempts/{self.aid}").json()["attempt"]["exam_version_id"]
        self.assertEqual(form_post(self.student, f"/ui/exam_versions/{ev}/release", {}).status, 403)

        # 教授が公開（L4 スタブ）
        form_post(self.student, "/ui/switch", {"role": "professor"})
        prof_home = self.student.get("/ui/").text
        self.assertIn("Release change card C2 to the class", prof_home)
        release_fields = {"request_id": hidden_value(prof_home, "request_id"), "revision": hidden_value(prof_home, "revision")}
        self.assertEqual(release_fields["revision"], "0")  # If-Match はReleasedの件数（未公開なので 0）
        self.assertEqual(form_post(self.student, f"/ui/exam_versions/{ev}/release", release_fields).status, 303)
        call = self.change.releases[0]
        self.assertEqual(call["expected_release_count"], 0)
        self.assertEqual(call["idempotency"], (f"change_release:{ev}", release_fields["request_id"], call["idempotency"][2]))
        self.assertIn("Released", self.student.get("/ui/").text)
        prof_change = self.student.get(f"/ui/attempts/{self.aid}/change")
        self.assertEqual(prof_change.status, 200)
        self.assertEqual(self.change.views, [])  # 教授の閲覧は学生の初回閲覧に数えない

        # 学生がカードを読み、予測を出す
        form_post(self.student, "/ui/switch", {"role": "student"})
        card = self.student.get(f"/ui/attempts/{self.aid}/change")
        self.assertEqual(card.status, 200)
        self.assertEqual(self.change.views, [self.aid])
        for text in ("Changing the standard loan period", "from 14 days to 21 days", "2026-12-22", "A2", "A8", "A9"):
            self.assertIn(text, card.text)
        self.assertIn("C2", card.text)  # 公開後はカード ID を見せる（L4 の学生向け項目）
        self.assertIn("At least one reason is required", card.text)
        # 予測の確定前は変更票の案・推奨の印を出さない
        for hidden in (SECRET_MARKER, "affected_acs", "keep_acs", "recommended", "eligibility", "定数を1か所で変える",
                       "Recommended", "staff_until_release"):
            self.assertNotIn(hidden, card.text)

        rid = hidden_value(card.text, "request_id")
        rev = hidden_value(card.text, "revision")
        missing_none = form_post(self.student, f"/ui/attempts/{self.aid}/prediction",
                                 {"request_id": rid, "revision": rev, "choice_A2": "change"})
        self.assertEqual(missing_none.status, 422)  # 維持が空で「なし」を明示していない
        unknown = form_post(self.student, f"/ui/attempts/{self.aid}/prediction",
                            {"request_id": rid, "revision": rev, "choice_A2": "change", "choice_A99": "keep"})
        self.assertEqual(unknown.status, 422)
        both = form_post(self.student, f"/ui/attempts/{self.aid}/prediction",
                         [("request_id", rid), ("revision", rev), ("choice_A2", "change"), ("choice_A2", "keep")])
        self.assertEqual(both.status, 422)
        no_reason = form_post(self.student, f"/ui/attempts/{self.aid}/prediction", {
            "request_id": rid, "revision": rev, "choice_A2": "change", "choice_A8": "keep", "reason_A2": "   ",
        })
        self.assertEqual(no_reason.status, 422)  # 理由が空白だけ
        self.assertIn("Write at least one reason", no_reason.text)
        self.assertEqual(self.change.predictions, [])

        ok = form_post(self.student, f"/ui/attempts/{self.aid}/prediction", {
            "request_id": rid, "revision": rev, "choice_A2": "change", "choice_A8": "keep", "choice_A9": "keep",
            "reason_A2": "R3 の期間が変わる", "reason_keep": "", "reason_change": "",
        })
        self.assertEqual(ok.status, 303, ok.text)
        self.assertEqual(self.change.predictions[0], {"change_set": ["A2"], "keep_set": ["A8", "A9"], "reasons": {"A2": "R3 の期間が変わる"},
                                                      "none_change": False, "none_keep": False})

        # 予測の確定後でも、変更票の前は対応案と推奨を見せない（interfaces §9.10）
        card = self.student.get(f"/ui/attempts/{self.aid}/change")
        self.assertEqual(card.status, 200)
        for text in ("O1", "定数を1か所で変える", "Recommended", "既存の期限の保存に頼る"):
            self.assertNotIn(text, card.text)
        self.assertNotIn(SECRET_MARKER, card.text)

        # 変更票を画面から確定すると、対応案と推奨が見える
        ticket_page = self.student.get(f"/ui/attempts/{self.aid}/ticket").text
        fields = {"request_id": hidden_value(ticket_page, "request_id"), "revision": hidden_value(ticket_page, "revision"),
                  "variant": "14 日から 21 日", "invariant": "冊数の上限", "affected": "R3 A2", "recommendation": "1",
                  "reason": "R3 の期間だけが変わる", "cost": "設定が増える"}
        for n in (1, 2, 3):
            fields[f"option_title_{n}"] = f"案{n}"
            fields[f"option_cost_{n}"] = f"代償{n}"
        self.assertEqual(form_post(self.student, f"/ui/attempts/{self.aid}/ticket", fields).status, 303)
        card = self.student.get(f"/ui/attempts/{self.aid}/change")
        for text in ("O1", "定数を1か所で変える", "Recommended", "既存の期限の保存に頼る"):
            self.assertIn(text, card.text)
        self.assertNotIn(SECRET_MARKER, card.text)
        self.assertNotIn("Submit the impact prediction", card.text)

        page = self.student.get(f"/ui/attempts/{self.aid}").text
        self.assertIn("revising (Part 2) (current)", page)
        self.assertIn("Submitted impact prediction", page)
        self.assertIn("Revise the spec (Part 2)", page)
        self.assertIn("Part 2 submission: Not connected", page)
        self.assertIn("F13", page)  # 記録済みのゲート結果（P1）
        self.assertNotIn(SECRET_MARKER, page)

        # REVISING のゲートは P2 で走る
        r = form_post(self.student, f"/ui/attempts/{self.aid}/gate", self.editor_fields())
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual(self.gate.calls[-1]["phase"], "P2")

        # CHANGE_OPEN を過ぎたら予測は 409
        again = form_post(self.student, f"/ui/attempts/{self.aid}/prediction",
                          {"request_id": "ui-late", "revision": "4", "choice_A2": "change", "none_keep": "1"})
        self.assertEqual(again.status, 409)

    def _open_change(self) -> tuple[str, str]:
        """凍結（L3 スタブ）と公開（L4 スタブ）を済ませ、学生のカード画面の (request_id, revision) を返す。"""
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        form_post(self.student, f"/ui/attempts/{self.aid}/freeze",
                  {"request_id": hidden_value(page, "request_id"), "revision": hidden_value(page, "revision"),
                   "use_stored_artifact": "1"})
        ev =self.student.get(f"/attempts/{self.aid}").json()["attempt"]["exam_version_id"]
        form_post(self.student, "/ui/switch", {"role": "professor"})
        home = self.student.get("/ui/").text
        fields = {"request_id": hidden_value(home, "request_id"), "revision": hidden_value(home, "revision")}
        self.assertEqual(form_post(self.student, f"/ui/exam_versions/{ev}/release", fields).status, 303)
        form_post(self.student, "/ui/switch", {"role": "student"})
        card = self.student.get(f"/ui/attempts/{self.aid}/change").text
        return hidden_value(card, "request_id"), hidden_value(card, "revision")

    def test_explicit_none_is_passed_to_l4(self):
        rid, rev = self._open_change()
        r = form_post(self.student, f"/ui/attempts/{self.aid}/prediction", {
            "request_id": rid, "revision": rev, "choice_A8": "keep", "none_change": "1",
            "reason_change": "変更カードは R3 だけで、示された AC はどれも変わらない",
        })
        self.assertEqual(r.status, 303, r.text)
        self.assertEqual(self.change.predictions, [{
            "change_set": [], "keep_set": ["A8"], "none_change": True, "none_keep": False,
            "reasons": {"change": "変更カードは R3 だけで、示された AC はどれも変わらない"},
        }])

    def test_none_and_ids_together_and_long_reason_are_422(self):
        rid, rev = self._open_change()
        both = form_post(self.student, f"/ui/attempts/{self.aid}/prediction", {
            "request_id": rid, "revision": rev, "choice_A2": "change", "choice_A8": "keep", "none_keep": "1", "reason_keep": "x",
        })
        self.assertEqual(both.status, 422)
        long = form_post(self.student, f"/ui/attempts/{self.aid}/prediction", {
            "request_id": rid, "revision": rev, "choice_A2": "change", "choice_A8": "keep", "reason_keep": "あ" * 4001,
        })
        self.assertEqual(long.status, 422)
        self.assertEqual(self.change.predictions, [])


@unittest.skipUnless(importlib.util.find_spec("n1.specgate") is not None, "L3（n1.specgate）がまだない")
class RealL3GenerateTest(UiTest):
    """画面から本物の L3 generate を通す。provider だけスタブにする（再生データの有無に依らないため）。"""

    editor_fields = FlowWithStubsTest.editor_fields

    def setUp(self):
        super().setUp()
        from n1.specgate import generate

        self.provider = StubProvider()
        svc.install(self.app.ctx, svc.Services(
            spec=svc.SpecGateSlot(generate=generate),
            generation=svc.GenerationSlot(provider=self.provider),
        ))
        self.student = self.login("student")
        self.aid = self.student_attempt(self.student)
        self.assertEqual(self.save_draft(self.student, self.aid).status, 303)

    def _artifact_rows(self) -> int:
        with contextlib.closing(self.app.ctx.connect()) as conn:
            return conn.execute("SELECT COUNT(*) FROM generation_artifacts WHERE attempt_id=?", (self.aid,)).fetchone()[0]

    def test_generate_records_and_resend_does_not_duplicate(self):
        fields = self.editor_fields()
        r = form_post(self.student, f"/ui/attempts/{self.aid}/generate", fields)
        self.assertEqual(r.status, 200, r.text)
        self.assertIn("⟲ Replay of a stored artifact", r.text)
        self.assertIn("a" * 64, r.text)
        self.assertIn("Recorded artifacts", r.text)
        self.assertEqual(self.provider.calls[0]["phase"], "P1")
        self.assertEqual(self._artifact_rows(), 1)
        self.assertNotIn("This is a resend of the same request", r.text)
        again = form_post(self.student, f"/ui/attempts/{self.aid}/generate", fields)
        self.assertEqual(again.status, 200, again.text)
        self.assertIn("This is a resend of the same request", again.text)
        self.assertEqual(self._artifact_rows(), 1)
        self.assertEqual(len(self.provider.calls), 1)

    def test_stale_revision_and_other_user_are_refused_by_l3_or_ui(self):
        stale = form_post(self.student, f"/ui/attempts/{self.aid}/generate", self.editor_fields(revision="0"))
        self.assertEqual(stale.status, 409, stale.text)
        fields = self.editor_fields()
        form_post(self.student, "/ui/switch", {"role": "professor"})
        prof = form_post(self.student, f"/ui/attempts/{self.aid}/generate", fields)
        self.assertEqual(prof.status, 403)
        self.assertEqual(self._artifact_rows(), 0)
        self.assertEqual(self.provider.calls, [])


class StaffAssetsTest(UiTest):
    """マニフェストの職員用資産・選定カード・配慮情報を学生向け HTML に出さない。"""

    def setUp(self):
        super().setUp()
        manifest = {
            "manifest_schema": "n1.manifest/v1",
            "entries": [
                {"item_id": "staff/rubric-internal.json", "version": "1", "immutable_ref": "git:abc:materials/staff/rubric-internal.json",
                 "sha256": "e" * 64, "visibility": "staff"},
                {"item_id": "public/library_contract.py", "version": "2", "immutable_ref": "git:abc:materials/public/library_contract.py",
                 "sha256": "f" * 64, "visibility": "public"},
            ],
            "rules": {"ruleset_version": "F-2026.12.22-1", "dictionary_version": "D-2026.12.22-1"},
        }
        with contextlib.closing(self.app.ctx.connect()) as conn:
            conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('stu','学生S','student','demo')")
            conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('pro','教授P','professor','demo')")
            conn.execute("INSERT INTO courses(course_id, title, class_size_frozen) VALUES ('crs','講義',1)")
            conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('crs','stu','student')")
            conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('crs','pro','professor')")
            conn.execute(
                "INSERT INTO exam_versions(exam_version_id, course_id, manifest_schema, manifest_sha256, manifest_json, selected_card)"
                " VALUES ('evs','crs','n1.manifest/v1',?,?,'C6')",
                ("9" * 64, json.dumps(manifest)),
            )
            conn.execute(
                "INSERT INTO attempts(attempt_id, course_id, exam_version_id, student_id, state, revision, accommodation_json)"
                " VALUES ('att','crs','evs','stu','DRAFT',0,?)",
                (json.dumps({"extra_minutes": 30, "note": "配慮-非公開-メモ"}, ensure_ascii=False),),
            )
        self.client = Client(self.app)
        self.client.cookies[deps.COOKIE_NAME] = deps.sign_session(self.app.ctx.secret, "stu")

    def test_student_pages_do_not_leak(self):
        for path in ("/ui/", "/ui/attempts/att"):
            r = self.client.get(path)
            self.assertEqual(r.status, 200, path)
            for secret in ("rubric-internal", "staff/", "e" * 64, "9" * 64, "C6", "配慮-非公開-メモ", "extra_minutes"):
                self.assertNotIn(secret, r.text, (path, secret))

    def test_professor_sees_selected_card_but_not_manifest_entries(self):
        prof = Client(self.app)
        prof.cookies[deps.COOKIE_NAME] = deps.sign_session(self.app.ctx.secret, "pro")
        home = prof.get("/ui/").text
        self.assertIn("C6", home)
        self.assertNotIn("rubric-internal", home)
        self.assertNotIn("配慮-非公開-メモ", prof.get("/ui/attempts/att").text)
