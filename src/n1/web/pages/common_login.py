"""ログイン画面とエラー画面。"""

from __future__ import annotations

from n1.api.render import Raw, escape as e, join_raw
from n1.web.components import advance_button, hidden, link_button
from n1.web.strings import t


def login_page(google_enabled: bool = False, demo_enabled: bool = True) -> Raw:
    # Google のボタンは、サーバーに Google の設定があるときだけ出す。デモのボタンは、デモが有効なときだけ出す
    google = f'<p>{link_button(t("common_login_google"), "/auth/google/start")}</p>' if google_enabled else ""
    demo = (
        f'<p>{e(t("common_login_intro"))}</p>'
        '<div class="side-by-side">'
        f'<form method="post" action="/ui/login"><h2>{e(t("common_login_student_heading"))}</h2>'
        f'{hidden("role", "student")}{advance_button(t("common_login_student"))}</form>'
        f'<form method="post" action="/ui/login"><h2>{e(t("common_login_professor_heading"))}</h2>'
        f'{hidden("role", "professor")}{advance_button(t("common_login_professor"))}</form>'
        '</div>'
    ) if demo_enabled else ""
    return Raw(f'<section class="panel card">{google}{demo}</section>')


ERROR_STATUSES = (401, 403, 404, 409, 422, 503)


def error_title(status: int) -> str:
    return t(f"error_title_{status}") if status in ERROR_STATUSES else t("error_title_default")


def error_body(status: int, code: str, message: str) -> Raw:
    parts = [
        '<section class="panel card" role="alert">',
        f'<p>{e(message)}</p>',
        f'<p class="error-code">HTTP {e(status)} / {e(code)}</p>',
    ]
    if status == 401:
        parts.append(f'<p><a href="/ui/login">{e(t("error_to_login"))}</a></p>')
    elif status == 409:
        parts.append(f'<p>{e(t("error_reload_hint"))}</p>')
    parts.append(f'<p><a href="/ui/">{e(t("error_back_to_list"))}</a></p></section>')
    return join_raw(parts)
