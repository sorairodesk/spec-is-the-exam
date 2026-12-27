"""予約の画面の共通の道具（router を持たないので、登録はされない）。"""

from __future__ import annotations

from functools import wraps
from typing import Callable

from n1.api.router import Request, Response
from n1.contracts import N1Error
from n1.web.strings import EN, t


def _message(exc: N1Error) -> str:
    key = "booking_err_" + exc.message.strip().replace(" ", "_")
    return t(key) if key in EN else exc.message


def translated(handler: Callable[[Request], Response]) -> Callable[[Request], Response]:
    """予約の処理が出す短い符号（"slot taken" など）を、画面の英語の文に直して同じ種類の例外で出し直す。"""

    @wraps(handler)
    def wrapped(req: Request) -> Response:
        try:
            return handler(req)
        except N1Error as exc:
            if exc.message and exc.message != exc.code:
                raise type(exc)(_message(exc)) from exc
            raise

    return wrapped
