"""multipart/form-data の受け取りと本文の上限（interfaces §9.8 の「HTTP の本文（L1）」）。"""

import hashlib
import unittest

from n1.api import multipart
from n1.api.app import Config, make_app
from n1.api.router import Part, Request, Response, Router
from n1.api.testing import Client, encode_multipart
from n1.contracts import InvalidRequest
from helpers import TempDirTest

MiB = 1 << 20


def _echo_router() -> Router:
    router = Router()

    @router.post("/mp")
    def echo(req: Request) -> Response:
        parts = req.multipart()
        return Response.json({"parts": [
            {"name": p.name, "filename": p.filename, "content_type": p.content_type,
             "size": len(p.data), "sha256": hashlib.sha256(p.data).hexdigest()}
            for p in parts
        ]})

    @router.post("/size")
    def size(req: Request) -> Response:
        return Response.json({"size": len(req.body)})

    return router


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class MultipartHttpTest(TempDirTest):
    def make(self, **kw) -> Client:
        app = make_app(Config(data_dir=self.tmp / "d", secret=b"k" * 32, routers=[], demo_enabled=False, **kw))
        app.routers.append(_echo_router())
        return Client(app)

    def test_default_max_body_is_12_mib(self):
        self.assertEqual(Config(data_dir=self.tmp).max_body_bytes, 12 * MiB)

    def test_multiple_files_same_name_in_order_with_relative_paths(self):
        """同じ name の複数のファイル（webkitdirectory）を送られた順に返し、filename の相対パスを残す。"""
        files = [
            ("files", "proj/library_submission.py", "text/x-python", "from pkg.helpers import f\n"),
            ("files", "proj/pkg/__init__.py", "text/x-python", b""),
            ("files", "proj/pkg/helpers.py", "text/x-python", "def f():\n    return 1\n"),
            ("files", "proj/tests/test_a.py", None, "def test_a():\n    pass\n"),
            ("files", "proj/data.bin", "application/octet-stream", bytes(range(256)) * 4),
        ]
        fields = [("mode", None, None, "folder"), *files, ("note", None, None, "日本語の欄")]
        r = self.make().post("/mp", multipart=fields)
        self.assertEqual(r.status, 200, r.text)
        got = r.json()["parts"]
        self.assertEqual([p["name"] for p in got], ["mode", "files", "files", "files", "files", "files", "note"])
        self.assertEqual([p["filename"] for p in got],
                         [None, "proj/library_submission.py", "proj/pkg/__init__.py", "proj/pkg/helpers.py",
                          "proj/tests/test_a.py", "proj/data.bin", None])
        self.assertEqual(got[1]["content_type"], "text/x-python")
        self.assertIsNone(got[4]["content_type"])
        for p, (_, _, _, data) in zip(got, fields):
            raw = data.encode("utf-8") if isinstance(data, str) else data
            self.assertEqual((p["size"], p["sha256"]), (len(raw), _sha(raw)))

    def test_binary_data_with_crlf_and_dashes_is_kept_exactly(self):
        data = b"\r\n--not-the-boundary\r\n\r\n\x00\xff--\r\n"
        parts = multipart.parse(*_body([("zip", "a.zip", "application/zip", data)]))
        self.assertEqual(parts, [Part("zip", "a.zip", "application/zip", data)])

    def test_windows_path_and_japanese_filename_are_kept(self):
        parts = multipart.parse(*_body([("f", "課題\\sub\\a.py", None, "x"), ("f", "フォルダ/b.py", None, "y")]))
        self.assertEqual([p.filename for p in parts], ["課題\\sub\\a.py", "フォルダ/b.py"])

    def test_body_at_limit_is_accepted_and_over_limit_is_422(self):
        limit = 4096
        client = self.make(max_body_bytes=limit)
        self.assertEqual(client.post("/size", body=b"x" * limit).json(), {"size": limit})
        self.assertEqual(client.post("/size", body=b"x" * (limit + 1)).status, 422)
        # multipart でも同じ（本文全体の長さで判定する）
        body, ctype = _body([("f", "a.py", None, b"")])
        pad = limit - len(body)
        body, ctype = _body([("f", "a.py", None, b"a" * pad)])
        self.assertEqual(len(body), limit)
        ok = client.post("/mp", body=body, headers={"Content-Type": ctype})
        self.assertEqual(ok.status, 200, ok.text)
        self.assertEqual(ok.json()["parts"][0]["size"], pad)
        body, ctype = _body([("f", "a.py", None, b"a" * (pad + 1))])
        self.assertEqual(client.post("/mp", body=body, headers={"Content-Type": ctype}).status, 422)

    def test_default_limit_exactly_12_mib(self):
        client = self.make()
        self.assertEqual(client.post("/size", body=b"x" * (12 * MiB)).json(), {"size": 12 * MiB})
        self.assertEqual(client.post("/size", body=b"x" * (12 * MiB + 1)).status, 422)

    def test_missing_boundary_and_wrong_type_are_422(self):
        client = self.make()
        body, _ = _body([("f", "a.py", None, "x")])
        for ctype in [None, "multipart/form-data", "multipart/form-data; boundary=",
                      "application/json", "multipart/mixed; boundary=abc",
                      "multipart/form-data; boundary=" + "a" * 71]:
            headers = {"Content-Type": ctype} if ctype else {}
            r = client.post("/mp", body=body, headers=headers)
            self.assertEqual(r.status, 422, ctype)
            self.assertEqual(r.json()["error"]["code"], "invalid_request")

    def test_broken_bodies_are_422(self):
        good, ctype = _body([("f", "a.py", "text/plain", "x"), ("g", None, None, "y")], boundary="B0UND")
        self.assertEqual(len(multipart.parse(good, ctype)), 2)
        broken = {
            "空": b"",
            "boundary がない": b"hello world",
            "終わりの boundary がない": good[: good.rindex(b"--B0UND--")],
            "途中で切れた": good[: len(good) // 2],
            "見出しの終わりがない": b"--B0UND\r\nContent-Disposition: form-data; name=\"f\"",
            "Content-Disposition がない": b"--B0UND\r\nContent-Type: text/plain\r\n\r\nx\r\n--B0UND--\r\n",
            "name がない": b"--B0UND\r\nContent-Disposition: form-data; filename=\"a\"\r\n\r\nx\r\n--B0UND--\r\n",
            "form-data でない": b"--B0UND\r\nContent-Disposition: attachment; name=\"f\"\r\n\r\nx\r\n--B0UND--\r\n",
            "引用符が閉じない": b"--B0UND\r\nContent-Disposition: form-data; name=\"f\r\n\r\nx\r\n--B0UND--\r\n",
            "見出しの行が壊れた": b"--B0UND\r\nno colon here\r\n\r\nx\r\n--B0UND--\r\n",
            "見出しが UTF-8 でない": b"--B0UND\r\nContent-Disposition: form-data; name=\"\xff\"\r\n\r\nx\r\n--B0UND--\r\n",
            "区切りの後ろが改行でない": b"--B0UNDjunk\r\nContent-Disposition: form-data; name=\"f\"\r\n\r\nx\r\n--B0UND--\r\n",
            "LF だけの区切り": good.replace(b"\r\n", b"\n"),
        }
        client = self.make()
        for label, body in broken.items():
            with self.subTest(label):
                with self.assertRaises(InvalidRequest):
                    multipart.parse(body, ctype)
                r = client.post("/mp", body=body, headers={"Content-Type": ctype})
                self.assertEqual(r.status, 422, label)

    def test_review_28_closing_delimiter_and_quoted_param_are_checked(self):
        ctype = "multipart/form-data; boundary=B"
        head = b"--B\r\nContent-Disposition: form-data; name=\"f\"\r\n\r\nx"
        for label, body in {
            "終端の後ろに付記": head + b"\r\n--B--junk",
            "終端の後ろに空白と付記": head + b"\r\n--B--  junk\r\n",
            "引用符の直後に別の引数": b"--B\r\nContent-Disposition: form-data; name=\"f\"filename=\"a.py\"\r\n\r\nx\r\n--B--\r\n",
            "引用符の後ろに文字": b"--B\r\nContent-Disposition: form-data; name=\"f\"x\r\n\r\nx\r\n--B--\r\n",
        }.items():
            with self.subTest(label):
                with self.assertRaises(InvalidRequest):
                    multipart.parse(body, ctype)
        for label, body in {
            "終端のあとが本文末尾": head + b"\r\n--B--",
            "終端のあとに空白と CRLF": head + b"\r\n--B-- \t\r\n",
            "CRLF のあとの付記": head + b"\r\n--B--\r\njunk",
            "引用符のあとの空白と ;": b"--B\r\nContent-Disposition: form-data; name=\"f\" ; filename=\"a.py\"\r\n\r\nx\r\n--B--\r\n",
        }.items():
            with self.subTest(label):
                self.assertEqual(multipart.parse(body, ctype)[0].name, "f")

    def test_quoted_boundary_preamble_epilogue_and_filename_star(self):
        body = (b"preamble\r\n--a b\r\n"
                b"Content-Disposition: form-data; name=\"f\"; filename*=UTF-8''%E8%AA%B2%E9%A1%8C/a.py\r\n\r\n"
                b"x\r\n--a b--\r\nepilogue")
        parts = multipart.parse(body, 'multipart/form-data; boundary="a b"')
        self.assertEqual(parts, [Part("f", "課題/a.py", None, b"x")])

    def test_empty_file_and_empty_form(self):
        self.assertEqual(multipart.parse(b"--B\r\nContent-Disposition: form-data; name=\"f\"; filename=\"\"\r\n\r\n\r\n--B--\r\n",
                                         "multipart/form-data; boundary=B"),
                         [Part("f", "", None, b"")])
        self.assertEqual(multipart.parse(b"--B--\r\n", "multipart/form-data; boundary=B"), [])

    def test_json_api_unchanged(self):
        router = Router()

        @router.post("/j")
        def j(req: Request) -> Response:
            return Response.json(req.json())

        client = self.make()
        client.app.routers.append(router)
        self.assertEqual(client.post("/j", json_body={"a": 1}).json(), {"a": 1})
        self.assertEqual(client.post("/j", json_body={"a": 1.5}).status, 422)
        # JSON の本文を multipart として読むと 422
        self.assertEqual(client.post("/mp", json_body={"a": 1}).status, 422)


def _body(fields, boundary=None):
    return encode_multipart(fields, boundary=boundary)


if __name__ == "__main__":
    unittest.main()
