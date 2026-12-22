"""標準ライブラリだけのルーター。各層の routes_*.py は `router = Router()` を公開する。"""

from __future__ import annotations

import http
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import parse_qs

from n1.api import multipart
from n1.api.multipart import Part
from n1.contracts import InvalidRequest


def _reject_float(text: str):
    raise InvalidRequest("JSON に小数は使えない（整数か {num, den}）")


def _reject_constant(text: str):
    raise InvalidRequest("JSON に NaN/Infinity は使えない")


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, list[str]]
    headers: dict[str, str]  # キーは小文字
    cookies: dict[str, str]
    body: bytes
    ctx: Any = None  # AppContext（n1.api.deps）
    path_params: dict[str, str] = field(default_factory=dict)
    cache: dict[str, Any] = field(default_factory=dict)

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())

    def query_one(self, name: str) -> str | None:
        values = self.query.get(name)
        return values[0] if values else None

    def json(self) -> Any:
        if not self.body:
            raise InvalidRequest("本文が空")
        try:
            return json.loads(
                self.body.decode("utf-8"), parse_float=_reject_float, parse_constant=_reject_constant
            )
        # ValueError: 4,300 桁を超える整数など（JSONDecodeError も ValueError の一種）
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise InvalidRequest("本文が JSON として読めない") from exc

    def multipart(self) -> list[Part]:
        """multipart/form-data の本文を Part の列で返す（interfaces §9.8）。boundary の欠落・壊れた本文は 422。"""
        if "multipart" not in self.cache:
            self.cache["multipart"] = multipart.parse(self.body, self.header("content-type"))
        return list(self.cache["multipart"])


@dataclass
class Response:
    status: int = 200
    body: bytes = b""
    content_type: str = "application/json; charset=utf-8"
    headers: list[tuple[str, str]] = field(default_factory=list)

    @staticmethod
    def json(obj: Any, status: int = 200, headers: list[tuple[str, str]] | None = None) -> "Response":
        from n1.core import canonical

        return Response(status, canonical.dumps(obj), "application/json; charset=utf-8", list(headers or []))

    @staticmethod
    def html(text: str, status: int = 200, headers: list[tuple[str, str]] | None = None) -> "Response":
        return Response(status, text.encode("utf-8"), "text/html; charset=utf-8", list(headers or []))

    @staticmethod
    def redirect(location: str, status: int = 303) -> "Response":
        return Response(status, b"", "text/plain; charset=utf-8", [("Location", location)])

    def status_line(self) -> str:
        try:
            return f"{self.status} {http.HTTPStatus(self.status).phrase}"
        except ValueError:
            return f"{self.status} Unknown"


Handler = Callable[[Request], Response]
_PARAM = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _compile(pattern: str) -> re.Pattern:
    out, last = "", 0
    for m in _PARAM.finditer(pattern):
        out += re.escape(pattern[last:m.start()]) + f"(?P<{m.group(1)}>[^/]+)"
        last = m.end()
    out += re.escape(pattern[last:])
    return re.compile("^" + out + "$")


class Router:
    def __init__(self) -> None:
        self.routes: list[tuple[str, re.Pattern, Handler]] = []

    def add(self, method: str, pattern: str, handler: Handler) -> Handler:
        self.routes.append((method.upper(), _compile(pattern), handler))
        return handler

    def _decorator(self, method: str, pattern: str):
        def wrap(handler: Handler) -> Handler:
            return self.add(method, pattern, handler)

        return wrap

    def get(self, pattern: str):
        return self._decorator("GET", pattern)

    def post(self, pattern: str):
        return self._decorator("POST", pattern)

    def put(self, pattern: str):
        return self._decorator("PUT", pattern)

    def delete(self, pattern: str):
        return self._decorator("DELETE", pattern)

    def resolve(self, method: str, path: str):
        """(handler, params) / ("method", 許可メソッド集合) / None を返す。"""
        allowed: set[str] = set()
        for route_method, regex, handler in self.routes:
            match = regex.match(path)
            if not match:
                continue
            if route_method == method:
                return handler, match.groupdict()
            allowed.add(route_method)
        return ("method", allowed) if allowed else None


def parse_query(qs: str) -> dict[str, list[str]]:
    return parse_qs(qs, keep_blank_values=True)


def parse_cookies(header: str | None) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for part in (header or "").split(";"):
        if "=" in part:
            name, _, value = part.strip().partition("=")
            cookies.setdefault(name, value)
    return cookies
