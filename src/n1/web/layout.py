"""ページの枠（L6）。ヘッダー、ユーザー欄、通知、学生の段階の線を 1 か所で作る。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping

from n1.api.render import Raw, escape as e, render_file
from n1.web.components import hidden, stage_bar
from n1.web.strings import DEFAULT_LANG, t

TEMPLATES = Path(__file__).resolve().parent / "templates"
STATIC = Path(__file__).resolve().parent / "static"


def user_bar(user: Any, can_switch: bool = True) -> Raw:
    """can_switch：ロール切り替えは、デモの利用者（auth_kind が demo）にだけ出す。Google でログインした人には出さない。"""
    if user is None:
        return Raw(f'<span class="user"><a href="/ui/login">{e(t("common_log_in"))}</a></span>')
    is_prof = user.role == "professor"
    role_label = t("common_role_professor") if is_prof else t("common_role_student")
    other = "student" if is_prof else "professor"
    switch_label = t("common_switch_to_student") if is_prof else t("common_switch_to_professor")
    switch = (f'<form class="inline" method="post" action="/ui/switch">{hidden("role", other)}'
              f'<button type="submit" class="btn">{e(switch_label)}</button></form>') if can_switch else ""
    return Raw(
        '<span class="user">'
        f'<span>{e(user.display_name)} ({e(role_label)})</span>'
        f'{switch}'
        f'<form class="inline" method="post" action="/ui/logout"><button type="submit" class="btn">{e(t("common_log_out"))}</button></form>'
        '</span>'
    )


PART_CSS_NAME = re.compile(r"^[A-Za-z0-9_-]+$")


def part_css_names() -> list[str]:
    """static/parts/<名前>.css の名前を、名前の順で返す。担当ごとの CSS はここに置く。"""
    folder = STATIC / "parts"
    if folder.is_symlink() or not folder.is_dir():
        return []
    return sorted(p.stem for p in folder.glob("*.css") if PART_CSS_NAME.match(p.stem) and is_servable(p))


def is_servable(path: Path) -> bool:
    """公開してよいのは、フォルダの中の通常のファイルだけ（ディレクトリとシンボリックリンクは拒否）。"""
    try:
        return path.is_file() and not path.is_symlink() and not path.parent.is_symlink()
    except OSError:
        return False


def part_css_links() -> Raw:
    return Raw("".join(f'<link rel="stylesheet" href="/ui/static/parts/{e(name)}.css">\n' for name in part_css_names()))


def layout(title: str, main: Raw, *, user: Any = None, notice: str | None = None, stage: int | None = None,
           stage_links: Mapping[int, str] | None = None, can_switch: bool = True) -> str:
    """ページ全体の HTML。stage は学生の画面の段階（1〜8）。指定すると上に 8 本の線を置く。

    stage_links（{段階: URL}）があれば、開ける段の線をリンクにする。
    """
    return render_file(
        TEMPLATES / "base.html",
        lang=DEFAULT_LANG,
        title=title,
        demo_note=t("common_demo_note"),
        part_css=part_css_links(),
        stage=stage_bar(stage, links=stage_links) if stage else Raw(""),
        user_bar=user_bar(user, can_switch),
        notice=Raw(f'<p class="notice" role="status">{e(notice)}</p>') if notice else Raw(""),
        main=main,
    )
