"""L6：P1・P2 の提出画面から、フォルダ・ZIP uploadと GitHub で提出する（interfaces §9.8）。

UI の受け渡しと画面の細部は、仕様の形の偽の intake と、本文の形を固定した偽の multipart の読み取りで
確かめる。RealMultipartTest は L1 の実物の Request.multipart を、RealIntakeTest は自動検出した L1・L3 の
実物（multipart、intake、freeze）を通す。
学生コードはバイト列・文字列として渡すだけで、読み込みも実行もしない。ネットワークも使わない。
"""

import hashlib
import io
import json
import re
import sys
import types
import unittest
import zipfile
from collections import namedtuple
from unittest import mock

from n1.api.router import Request
from n1.contracts import AttemptState
from n1.core import attempts
from n1.web import services as svc
from n1.web import views
from l6_helpers import StubChange, UiTest, form_post, forms_to, hidden_fields, hidden_value, stub_freeze
from test_ui_day3 import StubQuizFlow
import test_ui  # FlowWithStubsTest をこのモジュールの名前に入れない（テストが二重に集まるため）

Part = namedtuple("Part", "name filename content_type data")
BOUNDARY = "n1-test-boundary-5c1e"
CODE = "class LoanPolicy:\n    days = 14\n"
TEST = "def test_days():\n    assert True\n"


# ---------------------------------------------------------------- multipart の本文（送る側と、偽の L1 の読み取り）

REPEATED_FIELDS = {
    "code after empty": dict(use_stored_artifact="1", code=["", "print(1)"]),
    "code same value": dict(code=[CODE, CODE], test_body_1=TEST),
    "test body": dict(use_stored_artifact="1", test_body_1=["", TEST]),
    "test name": dict(code=CODE, test_body_1=TEST, test_name_1=["test_a.py", ""]),
    "github url": dict(use_stored_artifact="1", github_url=["", "https://github.com/owner/repo"]),
    "github ref": dict(github_url="https://github.com/owner/repo", github_ref=["main", "v1"]),
    "stored flag": dict(use_stored_artifact=["", "1"]),
}


def multipart_body(fields: dict, files: list[tuple[str, str, bytes]]) -> bytes:
    """fields（name -> 文字列。同じ欄を繰り返すときは文字列の一覧）と files（name, filename, data）を
    multipart/form-data の本文にする。"""
    out = []
    for name, value in ((n, v) for n, vs in fields.items() for v in (vs if isinstance(vs, list) else [vs])):
        out.append(f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'.encode() + value.encode("utf-8") + b"\r\n")
    for name, filename, data in files:
        out.append((f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                    'Content-Type: application/octet-stream\r\n\r\n').encode("utf-8") + data + b"\r\n")
    out.append(f"--{BOUNDARY}--\r\n".encode())
    return b"".join(out)


def multipart_post(client, path: str, fields: dict, files: list[tuple[str, str, bytes]] = ()):
    return client.post(path, body=multipart_body(fields, list(files)),
                       headers={"Content-Type": f"multipart/form-data; boundary={BOUNDARY}"})


class FakeMultipart:
    """L1 の Request.multipart() の代わり（§9.8 の Part の形）。テストの本文の形だけを読む。"""

    def __init__(self):
        self.calls = 0

    def __call__(self, req) -> list:
        self.calls += 1
        parts = []
        for chunk in req.body.split(f"--{BOUNDARY}".encode())[1:]:
            if chunk.startswith(b"--"):
                break
            head, _, data = chunk[2:].partition(b"\r\n\r\n")
            head_text = head.decode("utf-8")
            name = re.search(r'name="([^"]*)"', head_text).group(1)
            filename = re.search(r'filename="([^"]*)"', head_text)
            parts.append(Part(name, filename.group(1) if filename else None, None, data[:-2]))
        return parts


class FakeIntakeError(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class FakeIntake:
    """L3 の intake の代わり。呼ばれた引数を記録し、§9.8 の Submission の形を返す。"""

    def __init__(self):
        self.calls = []

    def from_entries(self, entries, *, source=None):
        self.calls.append(("entries", list(entries), source))
        paths = [p for p, _ in entries]
        if any(p.endswith("bad.py") for p in paths):
            raise FakeIntakeError("<b>bad.py</b> は UTF-8 ではない")
        return {"code_files": {"library_submission.py": CODE, "pkg/helpers.py": "X = 1\n"},
                "test_files": {"tests/test_loan.py": TEST},
                "source": source, "skipped": ["README.md", ".git/config"]}

    def from_zip(self, data):
        self.calls.append(("zip", data))
        if data == b"bomb":
            raise FakeIntakeError("展開後の合計が 16 MiB を超える")
        return {"code_files": {"library_submission.py": CODE}, "test_files": {"test_library_submission.py": TEST},
                "source": {"kind": "zip", "sha256": "a" * 64}, "skipped": []}

    def from_github(self, url, ref):
        self.calls.append(("github", url, ref))
        if "private" in url:
            raise FakeIntakeError("リポジトリが見つからないか、公開されていない")
        return {"code_files": {"library_submission.py": CODE}, "test_files": {"tests/test_x.py": TEST},
                "source": {"kind": "github", "repo": "owner/repo", "ref": ref, "commit_sha": "c" * 40,
                           "zip_sha256": "d" * 64},
                "skipped": ["docs/notes.txt"]}


def intake_slot(intake: FakeIntake, multipart=None, *, upload=True, github=True) -> svc.IntakeSlot:
    return svc.IntakeSlot(
        multipart=(multipart or FakeMultipart()) if upload else None,
        from_entries=intake.from_entries if upload else None,
        from_zip=intake.from_zip if upload else None,
        from_github=intake.from_github if github else None,
        error=FakeIntakeError,
    )


class RecordingFreeze:
    def __init__(self, inner):
        self.inner = inner
        self.calls = []

    def __call__(self, conn, attempt_id, *, actor_id, request_id, expected_revision, **files):
        self.calls.append(files)
        return self.inner(conn, attempt_id, actor_id=actor_id, request_id=request_id, expected_revision=expected_revision)


# ---------------------------------------------------------------- Part 1

class P1IntakeTest(UiTest):
    def setUp(self):
        super().setUp()
        self.intake = FakeIntake()
        self.multipart = FakeMultipart()
        self.freeze = RecordingFreeze(stub_freeze)
        self.install()
        self.student = self.login("student")
        self.aid = self.student_attempt(self.student)
        self.assertEqual(self.save_draft(self.student, self.aid).status, 303)

    def install(self, **slot_options):
        svc.install(self.app.ctx, svc.Services(
            spec=svc.SpecGateSlot(freeze=self.freeze),
            intake=intake_slot(self.intake, self.multipart, **slot_options),
        ))

    def base_fields(self, **over) -> dict:
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        fields = {"request_id": hidden_value(page, "request_id"), "revision": hidden_value(page, "revision"),
                  "code": "", "test_name_1": views.DEFAULT_TEST_FILE, "test_body_1": "",
                  "github_url": "", "github_ref": ""}
        fields.update(over)
        return fields

    def post(self, files=(), **over):
        return multipart_post(self.student, f"/ui/attempts/{self.aid}/freeze", self.base_fields(**over), list(files))

    def state(self) -> str:
        return self.student.get(f"/attempts/{self.aid}").json()["attempt"]["state"]

    def test_form_offers_three_methods_with_multipart(self):
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        form = page[page.index('action="/ui/attempts/' + self.aid + '/freeze"') - 40:]
        self.assertIn('enctype="multipart/form-data"', form[:200])
        self.assertIn('name="folder" multiple webkitdirectory', page)
        self.assertIn('name="zip" accept=".zip', page)
        self.assertIn('name="github_url"', page)
        self.assertIn('name="github_ref"', page)
        self.assertIn('name="code"', page)
        self.assertIn("Only one submission method can be used at a time", page)

    def test_form_without_intake_stays_urlencoded_and_shows_not_connected(self):
        svc.install(self.app.ctx, svc.Services(spec=svc.SpecGateSlot(freeze=self.freeze)))
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        self.assertNotIn("multipart/form-data", page)
        self.assertNotIn('name="folder"', page)
        self.assertNotIn('name="github_url"', page)
        self.assertIn("Upload intake: Not connected", page)
        self.assertIn("Fetching from GitHub: Not connected", page)
        self.assertIn('name="code"', page)

    def test_folder_upload_is_passed_to_from_entries_and_freeze(self):
        files = [("folder", "proj/library_submission.py", CODE.encode()),
                 ("folder", "proj/pkg/helpers.py", b"X = 1\n"),
                 ("folder", "proj/tests/test_loan.py", TEST.encode()),
                 ("zip", "", b"")]  # 選ばなかった ZIP の欄も空の part として届く
        r = self.post(files)
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual(self.intake.calls, [("entries", [
            ("proj/library_submission.py", CODE.encode()), ("proj/pkg/helpers.py", b"X = 1\n"),
            ("proj/tests/test_loan.py", TEST.encode())], {"kind": "folder"})])
        self.assertEqual(self.freeze.calls, [{
            "code_files": {"library_submission.py": CODE, "pkg/helpers.py": "X = 1\n"},
            "test_files": {"tests/test_loan.py": TEST},
            "source": {"kind": "folder"},
        }])
        self.assertEqual(self.state(), "FROZEN")
        self.assertIn("Import result (Part 1)", r.text)
        for path in ("pkg/helpers.py", "tests/test_loan.py", "README.md", ".git/config"):
            self.assertIn(path, r.text)
        self.assertIn("Folder upload", r.text)
        self.assertIn("Not imported (2 files)", r.text)
        self.assertNotIn("X = 1", r.text)  # 本文は出さない

    def test_zip_upload_is_passed_to_from_zip(self):
        r = self.post([("zip", "proj.zip", b"PK-zip-bytes"), ("folder", "", b"")])
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual(self.intake.calls, [("zip", b"PK-zip-bytes")])
        self.assertEqual(self.freeze.calls[0]["source"], {"kind": "zip", "sha256": "a" * 64})
        self.assertIn("a" * 64, r.text)
        self.assertIn("ZIP upload", r.text)

    def test_github_is_passed_to_from_github_and_sha_is_shown(self):
        r = self.post(github_url=" https://github.com/owner/repo ", github_ref="main")
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual(self.intake.calls, [("github", "https://github.com/owner/repo", "main")])
        self.assertEqual(self.freeze.calls[0]["source"]["commit_sha"], "c" * 40)
        self.assertEqual(self.freeze.calls[0]["test_files"], {"tests/test_x.py": TEST})
        for text in ("owner/repo", "c" * 40, "d" * 64, "docs/notes.txt", "tests/test_x.py"):
            self.assertIn(text, r.text)

    def test_github_works_with_urlencoded_form_when_upload_is_not_connected(self):
        self.install(upload=False)
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        self.assertNotIn("multipart/form-data", page)
        self.assertIn('name="github_url"', page)
        r = form_post(self.student, f"/ui/attempts/{self.aid}/freeze",
                      self.base_fields(github_url="https://github.com/owner/repo", github_ref="v1"))
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual(self.intake.calls, [("github", "https://github.com/owner/repo", "v1")])

    def test_paste_through_multipart_keeps_paste_behaviour(self):
        r = self.post([("folder", "", b""), ("zip", "", b"")], code="a = 1\r\n", test_body_1=TEST)
        self.assertEqual(r.status, 303, r.text)
        self.assertEqual(self.freeze.calls, [{"code_files": {"library_submission.py": "a = 1\n"},
                                              "test_files": {"test_library_submission.py": TEST}}])
        self.assertEqual(self.intake.calls, [])

    def test_empty_multipart_submission_is_422(self):
        for over in ({}, dict(github_ref="main")):  # main は欄の既定値なので、何も選んでいないのと同じ
            with self.subTest(over):
                r = self.post([("folder", "", b""), ("zip", "", b"")], **over)
                self.assertEqual(r.status, 422, r.text[:300])
                self.assertIn("Nothing to submit", r.text)
        self.assertEqual(self.freeze.calls, [])
        self.assertEqual(self.intake.calls, [])
        self.assertEqual(self.state(), "AUTHORING")

    def test_stored_artifact_cannot_be_combined_with_a_method(self):
        cases = {
            "folder": dict(files=[("folder", "proj/library_submission.py", CODE.encode())]),
            "zip": dict(files=[("zip", "a.zip", b"PK")]),
            "github": dict(files=[], github_url="https://github.com/owner/repo", github_ref="main"),
        }
        for label, case in cases.items():
            with self.subTest(label):
                r = self.post(use_stored_artifact="1", **case)
                self.assertEqual(r.status, 422, r.text[:300])
                self.assertIn("cannot be combined", r.text)
        self.assertEqual(self.intake.calls, [])
        self.assertEqual(self.freeze.calls, [])

    def test_repeated_single_value_fields_are_422(self):
        for send in (multipart_post, form_post):
            for label, over in REPEATED_FIELDS.items():
                with self.subTest(label, send=send.__name__):
                    r = send(self.student, f"/ui/attempts/{self.aid}/freeze", self.base_fields(**over))
                    self.assertEqual(r.status, 422, r.text[:300])
                    self.assertIn("was sent more than once", r.text)
        self.assertEqual(self.intake.calls, [])
        self.assertEqual(self.freeze.calls, [])
        self.assertEqual(self.state(), "AUTHORING")

    def test_two_methods_at_once_are_422(self):
        folder = ("folder", "proj/library_submission.py", CODE.encode())
        zipf = ("zip", "proj.zip", b"PK")
        cases = {
            "Paste / Folder": dict(files=[folder], code=CODE, test_body_1=TEST),
            "Folder / ZIP": dict(files=[folder, zipf]),
            "ZIP / GitHub": dict(files=[zipf], github_url="https://github.com/owner/repo", github_ref="main"),
            "Paste / GitHub": dict(files=[], code=CODE, test_body_1=TEST, github_url="https://github.com/o/r"),
        }
        for label, case in cases.items():
            with self.subTest(label):
                r = self.post(**case)
                self.assertEqual(r.status, 422, r.text[:300])
                self.assertIn("Only one submission method can be used at a time", r.text)
                self.assertIn(label, r.text)
        self.assertEqual(self.intake.calls, [])
        self.assertEqual(self.freeze.calls, [])
        self.assertEqual(self.state(), "AUTHORING")

    def test_intake_error_is_422_with_escaped_reason(self):
        cases = [
            ([("folder", "proj/bad.py", b"\xff")], {}, "bad.py</b> は UTF-8 ではない"),
            ([("zip", "a.zip", b"bomb")], {}, "展開後の合計が 16 MiB を超える"),
            ([], {"github_url": "https://github.com/owner/private", "github_ref": "main"}, "公開されていない"),
        ]
        for files, over, reason in cases:
            with self.subTest(reason):
                r = self.post(files, **over)
                self.assertEqual(r.status, 422, r.text[:300])
                self.assertTrue((r.header("Content-Type") or "").startswith("text/html"))
                self.assertIn(views.e(reason), r.text)
                self.assertNotIn("<b>bad.py", r.text)
        self.assertEqual(self.freeze.calls, [])
        self.assertEqual(self.state(), "AUTHORING")

    def test_github_needs_url_and_ref(self):
        for over, message in ((dict(github_url="https://github.com/owner/repo"), "branch, tag or commit is missing"),
                              (dict(github_ref="v1"), "repository URL is missing")):
            with self.subTest(message):
                r = self.post(**over)
                self.assertEqual(r.status, 422, r.text[:300])
                self.assertIn(message, r.text)
        self.assertEqual(self.intake.calls, [])

    def test_unknown_file_field_and_two_zips_are_422(self):
        r = self.post([("other", "x.py", b"x")])
        self.assertEqual(r.status, 422)
        self.assertIn("Unexpected file field", r.text)
        r = self.post([("zip", "a.zip", b"PK"), ("zip", "b.zip", b"PK")])
        self.assertEqual(r.status, 422)
        self.assertIn("Choose only one ZIP", r.text)
        self.assertEqual(self.freeze.calls, [])

    def test_multipart_without_l1_reader_is_503(self):
        self.install(upload=False)
        r = self.post([("folder", "proj/library_submission.py", CODE.encode())])
        self.assertEqual(r.status, 503, r.text[:300])
        self.assertIn("Not connected", r.text)
        self.assertEqual(self.freeze.calls, [])

    def test_upload_without_from_entries_is_503(self):
        svc.install(self.app.ctx, svc.Services(
            spec=svc.SpecGateSlot(freeze=self.freeze),
            intake=svc.IntakeSlot(multipart=self.multipart, error=FakeIntakeError),
        ))
        r = self.post([("folder", "proj/library_submission.py", CODE.encode())])
        self.assertEqual(r.status, 503, r.text[:300])
        self.assertEqual(self.freeze.calls, [])

    def test_professor_cannot_submit_upload(self):
        form_post(self.student, "/ui/switch", {"role": "professor"})
        r = multipart_post(self.student, f"/ui/attempts/{self.aid}/freeze",
                           {"request_id": "ui-prof", "revision": "1"},
                           [("folder", "proj/library_submission.py", CODE.encode())])
        self.assertEqual(r.status, 403, r.text[:300])
        self.assertEqual(self.intake.calls, [])
        self.assertEqual(self.freeze.calls, [])


# ---------------------------------------------------------------- Part 2

class P2IntakeTest(UiTest):
    def setUp(self):
        super().setUp()
        self.flow = StubQuizFlow()
        self.change = StubChange()
        self.intake = FakeIntake()
        self.freeze_p2 = RecordingFreeze(self.flow.freeze_p2)
        svc.install(self.app.ctx, svc.Services(
            spec=svc.SpecGateSlot(freeze=stub_freeze, freeze_p2=self.freeze_p2),
            change=svc.ChangeSlot(release=self.change.release, card_for_attempt=self.change.card_for_attempt,
                                  submit_prediction=self.change.submit_prediction),
            intake=intake_slot(self.intake),
        ))
        self.student = self.login("student")
        self.aid = self.student_attempt(self.student)
        student_id = self.student.get("/demo/switch?role=student").json()["user_id"]
        self.assertEqual(self.save_draft(self.student, self.aid).status, 303)
        conn = self.app.ctx.connect()
        self.addCleanup(conn.close)
        stub_freeze(conn, self.aid, actor_id=student_id, request_id="fz", expected_revision=1)
        att = attempts.get_attempt(conn, self.aid)
        prof = conn.execute("SELECT user_id FROM enrollments WHERE course_id=? AND role='professor'", (att.course_id,)).fetchone()[0]
        self.change.release(conn, att.exam_version_id, prof)
        self.change.submit_prediction(conn, self.aid, change_set=["A2"], keep_set=["A8"], reasons={"change": "期間"},
                                      actor_id=student_id, request_id="pr", expected_revision=3)
        self.change.add_ticket(conn, self.aid, student_id)
        self.assertEqual(attempts.get_attempt(conn, self.aid).state, AttemptState.REVISING)

    def fields(self, **over) -> dict:
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        fields = {"request_id": hidden_value(page, "request_id"), "revision": hidden_value(page, "revision"),
                  "code": "", "test_name_1": views.DEFAULT_TEST_FILE, "test_body_1": "",
                  "github_url": "", "github_ref": ""}
        fields.update(over)
        return fields

    def test_p2_form_has_paste_upload_and_github(self):
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        start = page.index(f'action="/ui/attempts/{self.aid}/freeze_p2"')
        form = page[start:page.index("</form>", start)]
        self.assertIn('enctype="multipart/form-data"', form)
        for name in ('name="code"', 'name="test_body_1"', 'name="folder"', 'name="zip"', 'name="github_url"',
                     'name="github_ref"', "Submit the revision and freeze Part 2"):
            self.assertIn(name, form)

    def test_p2_paste_is_passed_to_freeze_p2(self):
        r = form_post(self.student, f"/ui/attempts/{self.aid}/freeze_p2", self.fields(code=CODE, test_body_1=TEST))
        self.assertEqual(r.status, 303, r.text)
        self.assertEqual(self.freeze_p2.calls, [{"code_files": {"library_submission.py": CODE},
                                                 "test_files": {"test_library_submission.py": TEST}}])

    def test_p2_folder_upload_shows_result(self):
        r = multipart_post(self.student, f"/ui/attempts/{self.aid}/freeze_p2", self.fields(),
                           [("folder", "rev/library_submission.py", CODE.encode()), ("zip", "", b"")])
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual(self.freeze_p2.calls[0]["source"], {"kind": "folder"})
        self.assertIn("Import result (Part 2)", r.text)
        self.assertIn("pkg/helpers.py", r.text)
        self.assertEqual(self.student.get(f"/attempts/{self.aid}").json()["attempt"]["state"], "PREDICTING")

    def test_p2_empty_submission_is_422(self):
        r = multipart_post(self.student, f"/ui/attempts/{self.aid}/freeze_p2", self.fields(),
                           [("folder", "", b""), ("zip", "", b"")])
        self.assertEqual(r.status, 422, r.text[:300])
        self.assertIn("Nothing to submit", r.text)
        self.assertEqual(self.freeze_p2.calls, [])

    def test_p2_stored_artifact_button_passes_the_flag(self):
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        main, demo = forms_to(page, f"/ui/attempts/{self.aid}/freeze_p2")
        self.assertNotIn("use_stored_artifact", main)
        fields = hidden_fields(demo)
        self.assertEqual(fields["use_stored_artifact"], "1")
        self.assertNotEqual(fields["request_id"], hidden_fields(main)["request_id"])
        r = form_post(self.student, f"/ui/attempts/{self.aid}/freeze_p2", fields)
        self.assertEqual(r.status, 303, r.text[:300])
        self.assertEqual(self.freeze_p2.calls, [{"use_stored_artifact": True}])

    def test_p2_repeated_single_value_fields_are_422(self):
        for send in (multipart_post, form_post):
            for label, over in REPEATED_FIELDS.items():
                with self.subTest(label, send=send.__name__):
                    r = send(self.student, f"/ui/attempts/{self.aid}/freeze_p2", self.fields(**over))
                    self.assertEqual(r.status, 422, r.text[:300])
                    self.assertIn("was sent more than once", r.text)
        self.assertEqual(self.freeze_p2.calls, [])
        self.assertEqual(self.student.get(f"/attempts/{self.aid}").json()["attempt"]["state"], "REVISING")

    def test_p2_two_methods_are_422(self):
        r = multipart_post(self.student, f"/ui/attempts/{self.aid}/freeze_p2",
                           self.fields(github_url="https://github.com/owner/repo", github_ref="main"),
                           [("zip", "a.zip", b"PK")])
        self.assertEqual(r.status, 422, r.text[:300])
        self.assertEqual(self.freeze_p2.calls, [])

    def test_p2_pending_with_upload_shows_notice_and_result(self):
        def pending(conn, attempt_id, *, actor_id, request_id, expected_revision):
            return attempts.get_attempt(conn, attempt_id)  # 出題の準備が保留（REVISING のまま）

        self.freeze_p2.inner = pending
        r = multipart_post(self.student, f"/ui/attempts/{self.aid}/freeze_p2",
                           self.fields(github_url="https://github.com/owner/repo", github_ref="main"))
        self.assertEqual(r.status, 200, r.text)
        self.assertIn("Quiz preparation on hold", r.text)
        self.assertIn("c" * 40, r.text)


# ---------------------------------------------------------------- 自動検出

def fake_intake_module() -> types.ModuleType:
    fake = types.ModuleType("n1.specgate.intake")
    fake.IntakeError = FakeIntakeError
    fake.from_entries = lambda entries, *, source=None: None
    fake.from_zip = lambda data: None
    fake.from_github = lambda url, ref, *, fetch=None: None
    return fake


class IntakeDetectTest(unittest.TestCase):
    def test_detect_picks_intake_module_and_real_request_multipart(self):
        fake = fake_intake_module()
        with mock.patch.dict(sys.modules, {"n1.specgate.intake": fake}):
            slot = svc.Services.detect().intake
        self.assertIs(slot.from_entries, fake.from_entries)
        self.assertIs(slot.from_zip, fake.from_zip)
        self.assertIs(slot.from_github, fake.from_github)
        self.assertIs(slot.error, FakeIntakeError)
        self.assertTrue(slot.upload_connected)
        self.assertTrue(slot.github_connected)
        # L1 の実物の Request.multipart がつながる
        body = multipart_body({"code": "x"}, [("folder", "proj/pkg/a.py", b"A = 1\n")])
        probe = Request("POST", "/", {}, {"content-type": f"multipart/form-data; boundary={BOUNDARY}"}, {}, body)
        parts = slot.multipart(probe)
        self.assertEqual([(p.name, p.filename, p.data) for p in parts],
                         [("code", None, b"x"), ("folder", "proj/pkg/a.py", b"A = 1\n")])

    def test_detect_without_intake_keeps_l1_reader_but_upload_is_not_connected(self):
        with mock.patch.dict(sys.modules, {"n1.specgate.intake": None}):
            slot = svc.Services.detect().intake
        self.assertIsNone(slot.from_entries)
        self.assertIsNone(slot.error)
        self.assertIsNotNone(slot.multipart)  # L1 の multipart は入っている
        self.assertFalse(slot.upload_connected)
        self.assertFalse(slot.github_connected)


# ---------------------------------------------------------------- 実物の L1 multipart を通す

class RealMultipartTest(UiTest):
    """偽の読み取りではなく、L1 の Request.multipart とテストクライアントの multipart= で送る。"""

    def setUp(self):
        super().setUp()
        self.intake = FakeIntake()
        self.freeze = RecordingFreeze(stub_freeze)
        svc.install(self.app.ctx, svc.Services(
            spec=svc.SpecGateSlot(freeze=self.freeze),
            intake=intake_slot(self.intake, multipart=lambda req: req.multipart()),
        ))
        self.student = self.login("student")
        self.aid = self.student_attempt(self.student)
        self.assertEqual(self.save_draft(self.student, self.aid).status, 303)

    def send(self, fields: dict, files: list):
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        base = {"request_id": hidden_value(page, "request_id"), "revision": hidden_value(page, "revision")}
        base.update(fields)
        parts = [(k, None, None, v.encode("utf-8")) for k, v in base.items()]
        parts += [(name, filename, "text/x-python", data) for name, filename, data in files]
        return self.student.request("POST", f"/ui/attempts/{self.aid}/freeze", multipart=parts)

    def test_folder_with_subfolders_reaches_from_entries_with_relative_paths(self):
        files = [("folder", "proj/library_submission.py", CODE.encode()),
                 ("folder", "proj/pkg/helpers.py", b"X = 1\n"),
                 ("folder", "proj/tests/test_loan.py", TEST.encode()),
                 ("zip", "", b"")]
        r = self.send({"code": "", "test_body_1": "", "github_url": "", "github_ref": ""}, files)
        self.assertEqual(r.status, 200, r.text[:500])
        self.assertEqual(self.intake.calls, [("entries", [
            ("proj/library_submission.py", CODE.encode()), ("proj/pkg/helpers.py", b"X = 1\n"),
            ("proj/tests/test_loan.py", TEST.encode())], {"kind": "folder"})])
        self.assertEqual(self.freeze.calls[0]["source"], {"kind": "folder"})

    def test_paste_through_real_multipart_keeps_crlf_normalisation(self):
        r = self.send({"code": "a = 1\r\n", "test_body_1": TEST, "test_name_1": views.DEFAULT_TEST_FILE}, [])
        self.assertEqual(r.status, 303, r.text[:500])
        self.assertEqual(self.freeze.calls, [{"code_files": {"library_submission.py": "a = 1\n"},
                                              "test_files": {"test_library_submission.py": TEST}}])

    def test_broken_multipart_body_is_422_and_does_not_freeze(self):
        r = self.student.post(f"/ui/attempts/{self.aid}/freeze", body=b"--x\r\nbroken",
                              headers={"Content-Type": "multipart/form-data; boundary=x"})
        self.assertEqual(r.status, 422, r.text[:300])
        self.assertEqual(self.freeze.calls, [])


# ---------------------------------------------------------------- 実物の L3 の intake と freeze をつなぐ

def zip_bytes(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for path, data in files.items():
            zf.writestr(path, data)
    return buf.getvalue()


NO_JUSTFILE = {"justfile": False, "recipes": {"setup": False, "run": False}}  # 本物の intake が足す結果
PROJECT = {
    "proj/library_submission.py": b"from pkg.helpers import X\n",
    "proj/pkg/__init__.py": b"",
    "proj/pkg/helpers.py": b"X = 1\n",
    "proj/tests/test_loan.py": TEST.encode(),
    "proj/README.md": b"# readme\n",
}
EXPECTED_CODE = {"library_submission.py": "from pkg.helpers import X\n", "pkg/__init__.py": "",
                 "pkg/helpers.py": "X = 1\n"}
EXPECTED_TESTS = {"tests/test_loan.py": TEST}


class RealIntakeTest(UiTest):
    """自動検出で L1 の multipart・L3 の intake と freeze をつなぐ。

    学生コードを動かす契約実行を避けるため、L3 の freeze_p1 だけを記録用に差し替える（test_ui_submission と同じ）。
    GitHub はネットワークを使わず、intake の取得口（_default_fetch）を偽の応答に差し替える。
    """

    editor_fields = test_ui.FlowWithStubsTest.editor_fields

    def setUp(self):
        super().setUp()
        from n1.specgate import intake
        self.intake_mod = intake
        detected = svc.Services.detect()
        self.assertTrue(detected.intake.upload_connected)
        self.assertTrue(detected.intake.github_connected)
        self.assertIs(detected.intake.error, intake.IntakeError)
        svc.install(self.app.ctx, detected)
        self.student = self.login("student")
        self.aid = self.student_attempt(self.student)
        self.assertEqual(self.save_draft(self.student, self.aid).status, 303)
        r = form_post(self.student, f"/ui/attempts/{self.aid}/spec", self.editor_fields())
        self.assertEqual(r.status, 303, r.text[:300])

    def send(self, files=(), **fields):
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        self.assertIn('enctype="multipart/form-data"', page)
        base = {"request_id": hidden_value(page, "request_id"), "revision": hidden_value(page, "revision"),
                "code": "", "test_name_1": views.DEFAULT_TEST_FILE, "test_body_1": "",
                "github_url": "", "github_ref": ""}
        base.update(fields)
        parts = [(k, None, None, v.encode("utf-8")) for k, v in base.items()]
        parts += [(name, filename, "application/octet-stream", data) for name, filename, data in files]
        with mock.patch("n1.specgate.service.freeze_p1") as freeze_p1:
            freeze_p1.return_value = ({}, False)
            r = self.student.request("POST", f"/ui/attempts/{self.aid}/freeze", multipart=parts)
        return r, freeze_p1

    def assert_forwarded(self, freeze_p1, source: dict):
        kwargs = freeze_p1.call_args.kwargs
        self.assertEqual(kwargs["code_files"], EXPECTED_CODE)
        self.assertEqual(kwargs["test_files"], EXPECTED_TESTS)
        self.assertEqual(kwargs["source"], source)

    def test_folder_with_subfolders(self):
        files = [("folder", path, data) for path, data in PROJECT.items()] + [("zip", "", b"")]
        r, freeze_p1 = self.send(files)
        self.assertEqual(r.status, 200, r.text[:500])
        self.assert_forwarded(freeze_p1, {"kind": "folder", **NO_JUSTFILE})
        for text in ("pkg/helpers.py", "tests/test_loan.py", "README.md", "Folder upload"):
            self.assertIn(text, r.text)

    def test_zip_with_subfolders(self):
        data = zip_bytes(PROJECT)
        r, freeze_p1 = self.send([("zip", "proj.zip", data), ("folder", "", b"")])
        self.assertEqual(r.status, 200, r.text[:500])
        self.assert_forwarded(freeze_p1, {"kind": "zip", "sha256": hashlib.sha256(data).hexdigest(), **NO_JUSTFILE})
        self.assertIn(hashlib.sha256(data).hexdigest(), r.text)

    def test_github_records_commit_sha(self):
        sha = "ab" * 20
        archive = zip_bytes({f"repo-{sha}/" + path.split("/", 1)[1]: data for path, data in PROJECT.items()})
        urls = []

        def fake_default_fetch(deadline, limit):
            def fetch(url):
                urls.append(url)
                if url.startswith("https://api.github.com/"):
                    return 200, {}, json.dumps({"sha": sha}).encode()
                return 200, {}, archive
            return fetch

        with mock.patch.object(self.intake_mod, "_default_fetch", fake_default_fetch):
            r, freeze_p1 = self.send(github_url="https://github.com/owner/repo", github_ref="main")
        self.assertEqual(r.status, 200, r.text[:500])
        self.assertEqual(urls, ["https://api.github.com/repos/owner/repo/commits/main",
                                f"https://codeload.github.com/owner/repo/zip/{sha}"])
        self.assert_forwarded(freeze_p1, {"kind": "github", "repo": "owner/repo", "ref": "main", "commit_sha": sha,
                                          "zip_sha256": hashlib.sha256(archive).hexdigest(), **NO_JUSTFILE})
        self.assertIn(sha, r.text)

    def test_real_intake_errors_are_422_pages(self):
        cases = [
            ([("folder", "proj/pkg/helpers.py", b"X = 1\n")], {}, "library_submission.py is required at the top level"),
            ([("folder", "proj/../x/library_submission.py", b"")], {}, "is not allowed in a path"),
            ([("zip", "a.zip", b"not a zip")], {}, None),
            ([], {"github_url": "https://gitlab.com/owner/repo", "github_ref": "main"},
             "Use a URL of the form https://github.com/&lt;owner&gt;/&lt;repo&gt;"),
        ]
        for files, fields, reason in cases:
            with self.subTest(reason or files):
                r, freeze_p1 = self.send(files, **fields)
                self.assertEqual(r.status, 422, r.text[:300])
                self.assertTrue((r.header("Content-Type") or "").startswith("text/html"))
                if reason:
                    self.assertIn(reason, r.text)
                freeze_p1.assert_not_called()
        self.assertEqual(self.student.get(f"/attempts/{self.aid}").json()["attempt"]["state"], "AUTHORING")


class PasteLimitTest(unittest.TestCase):
    def test_worst_case_urlencoded_paste_fits_body_limit(self):
        from n1.api.deps import Config
        slots = 1 + views.SUBMISSION_TEST_SLOTS
        # 非 ASCII は 1 バイトが %XX の 3 文字になる。4 欄とも上限まで埋めても本文の上限に収まる
        self.assertLessEqual(slots * views.MAX_SUBMISSION_FILE_BYTES * 3, Config(data_dir="unused").max_body_bytes)
        self.assertLess(views.MAX_SUBMISSION_TOTAL_BYTES, slots * views.MAX_SUBMISSION_FILE_BYTES)


if __name__ == "__main__":
    unittest.main()
