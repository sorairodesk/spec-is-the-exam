"""WSGI 関数を直接呼ぶテスト用クライアント（cookie を保持する）。"""

from __future__ import annotations

import io
import json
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


class Client:
    __test__ = False

    def __init__(self, app):
        self.app = app
        self.cookies: dict[str, str] = {}

    def request(self, method: str, path: str, *, json_body: Any = None, body: bytes | None = None,
                headers: dict[str, str] | None = None) -> TestResponse:
        split = urlsplit(path)
        if json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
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
        if json_body is not None:
            environ["CONTENT_TYPE"] = "application/json"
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
