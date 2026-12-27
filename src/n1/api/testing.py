"""WSGI 関数を直接呼ぶテスト用クライアント（cookie を保持する）。"""

from __future__ import annotations

import io
import json
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit


@dataclass
class TestResponse:
    status: int
    headers: list[tuple[str, str]]
    body: bytes

    __test__ = False

    def header(self, name: str) -> str | None:
        for key, value in self.headers:
            if key.lower() == name.lower():
                return value
        return None

    @property
    def text(self) -> str:
        return self.body.decode("utf-8")

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))


# multipart の1部分：(name, filename, content_type, data)。filename が None ならファイルでない欄。
# data が str なら UTF-8 にする。filename はフォルダの相対パス（"src/pkg/a.py"）でもよい。
MultipartField = tuple[str, "str | None", "str | None", "bytes | str"]


def encode_multipart(fields: list[MultipartField], boundary: str | None = None) -> tuple[bytes, str]:
    """ブラウザと同じ形（RFC 7578、CRLF 区切り）の本文と Content-Type を返す。並びは渡した順のまま。"""
    boundary = boundary or "n1test" + secrets.token_hex(12)
    out = bytearray()
    for name, filename, content_type, data in fields:
        if isinstance(data, str):
            data = data.encode("utf-8")
        out += b"--" + boundary.encode("ascii") + b"\r\n"
        disposition = f'Content-Disposition: form-data; name="{_quote(name)}"'
        if filename is not None:
            disposition += f'; filename="{_quote(filename)}"'
        out += disposition.encode("utf-8") + b"\r\n"
        if content_type is not None:
            out += f"Content-Type: {content_type}".encode("utf-8") + b"\r\n"
        out += b"\r\n" + data + b"\r\n"
    out += b"--" + boundary.encode("ascii") + b"--\r\n"
    return bytes(out), f"multipart/form-data; boundary={boundary}"


def _quote(value: str) -> str:
    # ブラウザ（HTML の仕様）と同じく、引用符と改行だけを百分率符号化する
    return value.replace("\r", "%0D").replace("\n", "%0A").replace('"', "%22")


class Client:
    __test__ = False

    def __init__(self, app):
        self.app = app
        self.cookies: dict[str, str] = {}

    def request(self, method: str, path: str, *, json_body: Any = None, body: bytes | None = None,
                headers: dict[str, str] | None = None,
                multipart: list[MultipartField] | None = None) -> TestResponse:
        split = urlsplit(path)
        content_type = None
        if json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            content_type = "application/json"
        if multipart is not None:
            if json_body is not None or body is not None:
                raise ValueError("multipart と json_body・body は同時に渡せない")
            body, content_type = encode_multipart(multipart)
        body = body or b""
        environ = {
            "REQUEST_METHOD": method.upper(),
            "PATH_INFO": split.path,
            "QUERY_STRING": split.query,
            "CONTENT_LENGTH": str(len(body)),
            "wsgi.input": io.BytesIO(body),
            "SERVER_NAME": "testserver",
            "SERVER_PORT": "80",
            "wsgi.url_scheme": "http",
        }
        if content_type is not None:
            environ["CONTENT_TYPE"] = content_type
        if self.cookies:
            environ["HTTP_COOKIE"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        for key, value in (headers or {}).items():
            environ["HTTP_" + key.upper().replace("-", "_")] = value

        captured: dict[str, Any] = {}

        def start_response(status, response_headers, exc_info=None):
            captured["status"] = int(status.split(" ", 1)[0])
            captured["headers"] = list(response_headers)

        chunks = self.app(environ, start_response)
        data = b"".join(chunks)
        for key, value in captured["headers"]:
            if key.lower() == "set-cookie":
                name, _, rest = value.partition("=")
                self.cookies[name] = rest.split(";", 1)[0]
        return TestResponse(captured["status"], captured["headers"], data)

    def get(self, path: str, **kw) -> TestResponse:
        return self.request("GET", path, **kw)

    def post(self, path: str, **kw) -> TestResponse:
        return self.request("POST", path, **kw)

    def put(self, path: str, **kw) -> TestResponse:
        return self.request("PUT", path, **kw)

    def delete(self, path: str, **kw) -> TestResponse:
        return self.request("DELETE", path, **kw)
