"""L6：Part 1 の提出フォームからコードとテストを渡す（Day 3 の追加）。

学生コードは文字列として L3 に渡すだけで、ここでは読み込みも実行もしない。
"""

import inspect
import unittest
from unittest import mock

from n1.web import services as svc
from n1.web import views
from l6_helpers import (
    StubChange,
    StubGate,
    StubGenerate,
    StubProvider,
    UiTest,
    form_post,
    forms_to,
    hidden_fields,
    hidden_value,
    stub_freeze,
)
import test_ui  # FlowWithStubsTest をこのモジュールの名前に入れない（テストが二重に集まるため）

CODE = "class LoanPolicy:\n    days = 14\n"
TEST = "def test_days():\n    assert True\n"


class RecordingFreeze:
    """stub_freeze の前に、UI が渡したキーワード引数を記録する。"""

    def __init__(self):
        self.calls = []

    def __call__(self, conn, attempt_id, *, actor_id, request_id, expected_revision, **files):
        self.calls.append(files)
        return stub_freeze(conn, attempt_id, actor_id=actor_id, request_id=request_id,
                           expected_revision=expected_revision)


class SubmissionFormTest(UiTest):
    def setUp(self):
        super().setUp()
        self.freeze = RecordingFreeze()
        self.gate = StubGate()
        svc.install(self.app.ctx, svc.Services(
            spec=svc.SpecGateSlot(parse=self.gate.parse, run_gate=self.gate.run_gate, save_spec=lambda *a, **k: None,
                                  freeze=self.freeze, generate=StubGenerate()),
            generation=svc.GenerationSlot(provider=StubProvider()),
            change=svc.ChangeSlot(release=StubChange().release),
        ))
        self.student = self.login("student")
        self.aid = self.student_attempt(self.student)
        self.assertEqual(self.save_draft(self.student, self.aid).status, 303)

    def fields(self, **over):
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        fields = {"request_id": hidden_value(page, "request_id"), "revision": hidden_value(page, "revision"),
                  "code": CODE, "test_name_1": views.DEFAULT_TEST_FILE, "test_body_1": TEST,
                  "test_name_2": "", "test_body_2": "", "test_name_3": "", "test_body_3": ""}
        fields.update(over)
        return fields

    def post(self, **over):
        return form_post(self.student, f"/ui/attempts/{self.aid}/freeze", self.fields(**over))

    def state(self) -> str:
        return self.student.get(f"/attempts/{self.aid}").json()["attempt"]["state"]

    def test_form_has_code_and_test_fields(self):
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        self.assertIn('name="code"', page)
        for i in range(1, views.SUBMISSION_TEST_SLOTS + 1):
            self.assertIn(f'name="test_name_{i}"', page)
            self.assertIn(f'name="test_body_{i}"', page)
        self.assertIn(f'value="{views.DEFAULT_TEST_FILE}"', page)
        self.assertIn(views.SUBMISSION_CODE_FILE, page)
        self.assertIn(f"Up to {views.MAX_SUBMISSION_FILE_BYTES // 1024} KiB per file", page)
        self.assertIn(f"{views.MAX_SUBMISSION_TOTAL_BYTES // 1024} KiB in total", page)

    def test_code_and_tests_are_passed_to_l3(self):
        r = self.post(test_name_2="test_more.py", test_body_2="def test_more():\r\n    assert 1\r\n")
        self.assertEqual(r.status, 303, r.text)
        self.assertEqual(self.freeze.calls, [{
            "code_files": {"library_submission.py": CODE},
            "test_files": {"test_library_submission.py": TEST, "test_more.py": "def test_more():\n    assert 1\n"},
        }])
        self.assertEqual(self.state(), "FROZEN")

    def test_blank_code_and_tests_are_422_and_do_not_freeze(self):
        r = self.post(code="", test_body_1="  \n")
        self.assertEqual(r.status, 422, r.text[:300])
        self.assertIn("Nothing to submit. Paste your code, upload a folder or ZIP, or enter a GitHub repository.", r.text)
        self.assertEqual(self.freeze.calls, [])
        self.assertEqual(self.state(), "AUTHORING")

    def demo_forms(self):
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        forms = forms_to(page, f"/ui/attempts/{self.aid}/freeze")
        self.assertEqual(len(forms), 2)
        return forms

    def test_stored_artifact_button_is_a_separate_form_after_the_submission_form(self):
        main, demo = self.demo_forms()
        self.assertIn('name="code"', main)
        self.assertNotIn("use_stored_artifact", main)
        fields = hidden_fields(demo)
        self.assertEqual(set(fields), {"request_id", "revision", "use_stored_artifact"})
        self.assertEqual(fields["use_stored_artifact"], "1")
        self.assertNotEqual(fields["request_id"], hidden_fields(main)["request_id"])
        self.assertIn(">Demo: use the stored artifact</button>", demo)
        self.assertIn('class="btn"', demo)
        self.assertNotIn("advance", demo)

    def test_stored_artifact_button_passes_the_flag_to_l3(self):
        _, demo = self.demo_forms()
        r = form_post(self.student, f"/ui/attempts/{self.aid}/freeze", hidden_fields(demo))
        self.assertEqual(r.status, 303, r.text[:300])
        self.assertEqual(self.freeze.calls, [{"use_stored_artifact": True}])
        self.assertEqual(self.state(), "FROZEN")

    def test_bad_stored_artifact_flag_is_422(self):
        blank = dict(code="", test_body_1="")
        cases = {
            "zero": dict(blank, use_stored_artifact="0"),
            "word": dict(blank, use_stored_artifact="true"),
            "space": dict(blank, use_stored_artifact=" 1"),
            "duplicated": dict(blank, use_stored_artifact=["1", "1"]),
            "duplicated with empty": dict(blank, use_stored_artifact=["", "1"]),
            "with pasted code": dict(use_stored_artifact="1"),
        }
        for label, over in cases.items():
            with self.subTest(label):
                r = self.post(**over)
                self.assertEqual(r.status, 422, r.text[:300])
        self.assertEqual(self.freeze.calls, [])
        self.assertEqual(self.state(), "AUTHORING")

    def test_repeated_single_value_fields_are_422(self):
        cases = {
            "code after empty": dict(use_stored_artifact="1", code=["", "print(1)"], test_body_1=""),
            "code same value": dict(code=[CODE, CODE]),
            "code with empty": dict(code=[CODE, ""]),
            "test body": dict(use_stored_artifact="1", code="", test_body_1=["", TEST]),
            "test name": dict(test_name_1=[views.DEFAULT_TEST_FILE, "test_other.py"]),
            "unused test slot": dict(test_body_3=["", ""]),
            "github url": dict(use_stored_artifact="1", code="", test_body_1="",
                               github_url=["", "https://github.com/owner/repo"]),
            "github ref": dict(github_ref=["main", "main"]),
            "stored flag": dict(code="", test_body_1="", use_stored_artifact=["1", ""]),
        }
        for label, over in cases.items():
            with self.subTest(label):
                r = self.post(**over)
                self.assertEqual(r.status, 422, r.text[:300])
                self.assertIn("was sent more than once", r.text)
        self.assertEqual(self.freeze.calls, [])
        self.assertEqual(self.state(), "AUTHORING")

    def test_empty_stored_artifact_flag_counts_as_absent(self):
        r = self.post(use_stored_artifact="")
        self.assertEqual(r.status, 303, r.text[:300])
        self.assertEqual(list(self.freeze.calls[0]), ["code_files", "test_files"])

    def test_invalid_submissions_are_422_pages_and_do_not_freeze(self):
        big = "x" * (views.MAX_SUBMISSION_FILE_BYTES + 1)
        near = "#" * (views.MAX_SUBMISSION_FILE_BYTES - 10)
        cases = {
            "The tests are empty": dict(test_body_1=""),
            "Tests alone cannot be submitted": dict(code=" \n"),
            "A test file name must be test_": dict(test_name_1="library_submission.py"),
            "A test file name must be test_ followed by letters": dict(test_name_1="../test_x.py"),
            "Test file 2 has no name": dict(test_body_2=TEST),
            "Test file names are duplicated": dict(test_name_2=views.DEFAULT_TEST_FILE, test_body_2=TEST),
            "NUL character": dict(code="a = 1\x00\n"),
            "library_submission.py is too large": dict(code=big),
            "together are too large": dict(code=near, test_body_1=near, test_name_2="test_b.py", test_body_2=near,
                              test_name_3="test_c.py", test_body_3=near),
        }
        for message, over in cases.items():
            with self.subTest(message):
                r = self.post(**over)
                self.assertEqual(r.status, 422, r.text[:300])
                self.assertTrue((r.header("Content-Type") or "").startswith("text/html"))
                self.assertIn(message, r.text)
        self.assertEqual(self.freeze.calls, [])
        self.assertEqual(self.state(), "AUTHORING")

    def test_professor_cannot_submit(self):
        form_post(self.student, "/ui/switch", {"role": "professor"})
        r = form_post(self.student, f"/ui/attempts/{self.aid}/freeze",
                      {"request_id": "ui-prof", "revision": "1", "code": CODE, "test_body_1": TEST,
                       "test_name_1": views.DEFAULT_TEST_FILE})
        self.assertEqual(r.status, 403)
        self.assertEqual(self.freeze.calls, [])

    def test_submission_is_html_escaped_and_not_echoed(self):
        r = self.post(code="</textarea><script>alert(1)</script>", test_name_1="<b>")
        self.assertEqual(r.status, 422)
        self.assertNotIn("<b>", r.text)
        self.assertNotIn("<script>alert(1)</script>", r.text)


class RealL3FreezeArgumentsTest(UiTest):
    """本物の L3 の freeze（UI 向けの形）が、UI の code_files・test_files をそのまま P1 の凍結へ渡す。

    契約実行（学生コードを動かす部分）を避けるため、L3 の freeze_p1 だけを記録用に差し替える。
    """

    editor_fields = test_ui.FlowWithStubsTest.editor_fields

    def setUp(self):
        super().setUp()
        from n1.specgate import freeze, save_spec

        svc.install(self.app.ctx, svc.Services(spec=svc.SpecGateSlot(save_spec=save_spec, freeze=freeze)))
        self.student = self.login("student")
        self.aid = self.student_attempt(self.student)
        self.assertEqual(self.save_draft(self.student, self.aid).status, 303)

    def test_real_freeze_signature_accepts_files(self):
        from n1.specgate import freeze

        params = inspect.signature(freeze).parameters
        for kw in ("actor_id", "request_id", "expected_revision", "code_files", "test_files"):
            self.assertIn(kw, params)

    def test_real_freeze_accepts_use_stored_artifact(self):
        from n1.specgate import freeze, freeze_p2

        for func in (freeze, freeze_p2):
            self.assertIn("use_stored_artifact", inspect.signature(func).parameters, func.__name__)

    def test_real_freeze_receives_the_stored_artifact_button(self):
        r = form_post(self.student, f"/ui/attempts/{self.aid}/spec", self.editor_fields())
        self.assertEqual(r.status, 303, r.text)
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        demo = forms_to(page, f"/ui/attempts/{self.aid}/freeze")[1]
        with mock.patch("n1.specgate.service.freeze_p1") as freeze_p1:
            freeze_p1.return_value = ({}, False)
            r = form_post(self.student, f"/ui/attempts/{self.aid}/freeze", hidden_fields(demo))
        self.assertEqual(r.status, 303, r.text[:300])
        freeze_p1.assert_called_once()

    def test_real_freeze_forwards_files_with_tests_required(self):
        r = form_post(self.student, f"/ui/attempts/{self.aid}/spec", self.editor_fields())
        self.assertEqual(r.status, 303, r.text)
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        fields = {"request_id": hidden_value(page, "request_id"), "revision": hidden_value(page, "revision"),
                  "code": CODE, "test_name_1": views.DEFAULT_TEST_FILE, "test_body_1": TEST}
        with mock.patch("n1.specgate.service.freeze_p1") as freeze_p1:
            freeze_p1.return_value = ({}, False)
            r = form_post(self.student, f"/ui/attempts/{self.aid}/freeze", fields)
        self.assertEqual(r.status, 303, r.text)
        kwargs = freeze_p1.call_args.kwargs
        self.assertEqual(kwargs["code_files"], {"library_submission.py": CODE})
        self.assertEqual(kwargs["test_files"], {"test_library_submission.py": TEST})
        self.assertTrue(kwargs["require_tests"])
        self.assertEqual(kwargs["request_id"], fields["request_id"])


if __name__ == "__main__":
    unittest.main()
