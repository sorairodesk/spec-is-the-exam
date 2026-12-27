"""例外 → HTTP 応答（401/403/404/409/422）。内部の詳細は外に出さない。"""

from __future__ import annotations

import sys
import traceback

from n1.api.router import Response
from n1.contracts import N1Error


def error_response(exc: BaseException) -> Response:
    if isinstance(exc, N1Error):
        return Response.json({"error": {"code": exc.code, "message": exc.message}}, exc.status)
    traceback.print_exception(exc, file=sys.stderr)
    return Response.json({"error": {"code": "internal", "message": "内部エラー"}}, 500)
