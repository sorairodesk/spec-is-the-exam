"""L6：P1・P2 の提出画面から、フォルダ・ZIP のアップロードと GitHub で提出する（interfaces §9.8）。

L1 の Request.multipart と L3 の intake（from_entries・from_zip・from_github・IntakeError）は並行して
作られているため、ここでは仕様の形の偽の実装を差し込んで、UI の受け渡しと画面を確かめる。
学生コードはバイト列・文字列として渡すだけで、読み込みも実行もしない。ネットワークも使わない。
"""

import re
import sys
import types
import unittest
from collections import namedtuple
from unittest import mock

from n1.api.router import Request
from n1.contracts import AttemptState
from n1.core import attempts
from n1.web import services as svc
from n1.web import views
from l6_helpers import StubChange, UiTest, form_post, hidden_value, stub_freeze
from test_ui_day3 import StubQuizFlow

Part = namedtuple("Part", "name filename content_type data")
BOUNDARY = "n1-test-boundary-5c1e"
CODE = "class LoanPolicy:\n    days = 14\n"
TEST = "def test_days():\n    assert True\n"


# ---------------------------------------------------------------- multipart の本文（送る側と、偽の L1 の読み取り）

def multipart_body(fields: dict, files: list[tuple[str, str, bytes]]) -> bytes:
    """fields（name -> 文字列）と files（name, filename, data）を multipart/form-data の本文にする。"""
    out = []
    for name, value in fields.items():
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
        self.assertIn("同時に使える提出方法は 1 つだけ", page)

    def test_form_without_intake_stays_urlencoded_and_shows_not_connected(self):
        svc.install(self.app.ctx, svc.Services(spec=svc.SpecGateSlot(freeze=self.freeze)))
        page = self.student.get(f"/ui/attempts/{self.aid}").text
        self.assertNotIn("multipart/form-data", page)
        self.assertNotIn('name="folder"', page)
        self.assertNotIn('name="github_url"', page)
        self.assertIn("アップロードの取り込み（L1・L3）：未接続", page)
        self.assertIn("GitHub からの取り込み（L3）：未接続", page)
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
        self.assertIn("取り込みの結果（Part 1）", r.text)
        for path in ("pkg/helpers.py", "tests/test_loan.py", "README.md", ".git/config"):
            self.assertIn(path, r.text)
        self.assertIn("フォルダのアップロード", r.text)
        self.assertIn("取り込まなかったもの（2 件）", r.text)
        self.assertNotIn("X = 1", r.text)  # 本文は出さない

    def test_zip_upload_is_passed_to_from_zip(self):
        r = self.post([("zip", "proj.zip", b"PK-zip-bytes"), ("folder", "", b"")])
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual(self.intake.calls, [("zip", b"PK-zip-bytes")])
        self.assertEqual(self.freeze.calls[0]["source"], {"kind": "zip", "sha256": "a" * 64})
        self.assertIn("a" * 64, r.text)
        self.assertIn("ZIP のアップロード", r.text)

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

    def test_empty_multipart_submission_falls_back_to_saved_generation(self):
        r = self.post([("folder", "", b""), ("zip", "", b"")])
        self.assertEqual(r.status, 303, r.text)
        self.assertEqual(self.freeze.calls, [{}])
        self.assertEqual(self.intake.calls, [])

    def test_two_methods_at_once_are_422(self):
        folder = ("folder", "proj/library_submission.py", CODE.encode())
        zipf = ("zip", "proj.zip", b"PK")
        cases = {
            "貼り付け・フォルダ": dict(files=[folder], code=CODE, test_body_1=TEST),
            "フォルダ・ZIP": dict(files=[folder, zipf]),
            "ZIP・GitHub": dict(files=[zipf], github_url="https://github.com/owner/repo", github_ref="main"),
            "貼り付け・GitHub": dict(files=[], code=CODE, test_body_1=TEST, github_url="https://github.com/o/r"),
        }
        for label, case in cases.items():
            with self.subTest(label):
                r = self.post(**case)
                self.assertEqual(r.status, 422, r.text[:300])
                self.assertIn("同時に使える提出方法は 1 つだけ", r.text)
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
        for over, message in ((dict(github_url="https://github.com/owner/repo"), "ブランチ・タグ・コミットがない"),
                              (dict(github_ref="main"), "リポジトリの URL がない")):
            with self.subTest(message):
                r = self.post(**over)
                self.assertEqual(r.status, 422, r.text[:300])
                self.assertIn(message, r.text)
        self.assertEqual(self.intake.calls, [])

    def test_unknown_file_field_and_two_zips_are_422(self):
        r = self.post([("other", "x.py", b"x")])
        self.assertEqual(r.status, 422)
        self.assertIn("想定していないファイルの欄", r.text)
        r = self.post([("zip", "a.zip", b"PK"), ("zip", "b.zip", b"PK")])
        self.assertEqual(r.status, 422)
        self.assertIn("ZIP は 1 つだけ", r.text)
        self.assertEqual(self.freeze.calls, [])

    def test_multipart_without_l1_reader_is_503(self):
        self.install(upload=False)
        r = self.post([("folder", "proj/library_submission.py", CODE.encode())])
        self.assertEqual(r.status, 503, r.text[:300])
        self.assertIn("未接続", r.text)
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
                     'name="github_ref"', "改訂を提出して Part 2 を凍結する"):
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
        self.assertIn("取り込みの結果（Part 2）", r.text)
        self.assertIn("pkg/helpers.py", r.text)
        self.assertEqual(self.student.get(f"/attempts/{self.aid}").json()["attempt"]["state"], "PREDICTING")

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
        self.assertIn("出題準備保留", r.text)
        self.assertIn("c" * 40, r.text)


# ---------------------------------------------------------------- 自動検出

class IntakeDetectTest(unittest.TestCase):
    def test_detect_picks_intake_module_and_request_multipart(self):
        fake = types.ModuleType("n1.specgate.intake")
        fake.IntakeError = FakeIntakeError
        fake.from_entries = lambda entries, *, source=None: None
        fake.from_zip = lambda data: None
        fake.from_github = lambda url, ref, *, fetch=None: None
        with mock.patch.dict(sys.modules, {"n1.specgate.intake": fake}), \
                mock.patch.object(Request, "multipart", create=True, new=lambda self: ["parts"]):
            slot = svc.Services.detect().intake
        self.assertIs(slot.from_entries, fake.from_entries)
        self.assertIs(slot.from_zip, fake.from_zip)
        self.assertIs(slot.from_github, fake.from_github)
        self.assertIs(slot.error, FakeIntakeError)
        self.assertTrue(slot.upload_connected)
        self.assertTrue(slot.github_connected)
        probe = Request("POST", "/", {}, {}, {}, b"")
        with mock.patch.object(Request, "multipart", create=True, new=lambda self: ["parts"]):
            self.assertEqual(slot.multipart(probe), ["parts"])

    def test_detect_without_intake_is_not_connected(self):
        with mock.patch.dict(sys.modules, {"n1.specgate.intake": None}):
            slot = svc.Services.detect().intake
        self.assertIsNone(slot.from_entries)
        self.assertIsNone(slot.error)
        self.assertFalse(slot.github_connected)
        if not hasattr(Request, "multipart"):
            self.assertIsNone(slot.multipart)
            self.assertFalse(slot.upload_connected)


if __name__ == "__main__":
    unittest.main()
