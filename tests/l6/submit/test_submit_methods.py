"""L6 提出：提出方法の数え方（#43）。欄の既定値 main は、ZIP・フォルダと一緒に届いても方法に数えない。"""

import unittest

from l6_helpers import UiTest, stub_freeze
import test_ui_intake as intake_tests

CODE = intake_tests.CODE


class MethodCountTest(UiTest):
    # P1IntakeTest の用意（偽の intake と freeze、学生の Attempt）をそのまま借りる。テスト本体は借りない
    def setUp(self):
        super().setUp()
        self.intake = intake_tests.FakeIntake()
        self.multipart = intake_tests.FakeMultipart()
        self.freeze = intake_tests.RecordingFreeze(stub_freeze)
        self.install()
        self.student = self.login("student")
        self.aid = self.student_attempt(self.student)
        self.assertEqual(self.save_draft(self.student, self.aid).status, 303)

    install = intake_tests.P1IntakeTest.install
    base_fields = intake_tests.P1IntakeTest.base_fields
    post = intake_tests.P1IntakeTest.post

    def test_zip_with_the_default_branch_field_is_not_a_second_method(self):
        r = self.post([("zip", "proj.zip", b"PK-zip-bytes")], github_ref="main")
        self.assertEqual(r.status, 200, r.text[:300])
        self.assertEqual(self.intake.calls, [("zip", b"PK-zip-bytes")])

    def test_folder_with_the_default_branch_field_is_not_a_second_method(self):
        r = self.post([("folder", "proj/library_submission.py", CODE.encode())], github_ref="main")
        self.assertEqual(r.status, 200, r.text[:300])

    def test_zip_with_a_non_default_branch_is_still_two_methods(self):
        r = self.post([("zip", "proj.zip", b"PK-zip-bytes")], github_ref="release")
        self.assertEqual(r.status, 422, r.text[:300])
        self.assertIn("Only one submission method", r.text)

    def test_branch_alone_without_url_is_still_refused(self):
        # フォームの既定値の main だけは、どの方法も使っていない提出（interfaces §9.19）
        r = self.post(github_ref="main")
        self.assertEqual(r.status, 422, r.text[:300])
        self.assertIn("Nothing to submit.", r.text)


if __name__ == "__main__":
    unittest.main()
