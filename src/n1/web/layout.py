"""ページの枠（L6）。左の欄、ヘッダー、ユーザー欄、通知、学生の段階の線を 1 か所で作る。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Collection, Mapping

from n1.web.render import Raw, escape as e, render_file
from n1.web.components import STUDENT_STAGES, hidden, stage_bar
from n1.web.strings import DEFAULT_LANG, t

TEMPLATES = Path(__file__).resolve().parent / "templates"
STATIC = Path(__file__).resolve().parent / "static"


def user_bar(user: Any, can_switch: bool = True) -> Raw:
    """can_switch：名前を押すと、切り替えとログアウトが開く。ロール切り替えは、デモの利用者（auth_kind が demo）にだけ出す。Google でログインした人には出さない。"""
    if user is None:
        return Raw(f'<span class="user"><a href="/ui/login">{e(t("common_log_in"))}</a></span>')
    is_prof = user.role == "professor"
    role_label = t("common_role_professor") if is_prof else t("common_role_student")
    other = "student" if is_prof else "professor"
    switch_label = t("common_switch_to_student") if is_prof else t("common_switch_to_professor")
    switch = (f'<form class="inline" method="post" action="/ui/switch">{hidden("role", other)}'
              f'<button type="submit" class="btn">{e(switch_label)}</button></form>') if can_switch else ""
    return Raw(
        '<details class="user user-menu">'
        f'<summary><span class="user-name">{e(user.display_name)} ({e(role_label)})</span></summary>'
        f'<div class="user-menu-body">{switch}'
        f'<form class="inline" method="post" action="/ui/logout"><button type="submit" class="btn">{e(t("common_log_out"))}</button></form></div>'
        '</details>'
    )


BRAND = Raw('<a class="brand" href="/ui/">The Spec Is the Exam</a>')
# 教授の左の欄：(文言の鍵, URL, この前置きで始まる画面も「今いる場所」とする)
PROFESSOR_NAV = (("nav_exams", "/ui/", ("/ui/exams", "/ui/points"), "exams"), ("nav_students", "/ui/roster", "/ui/roster", "students"),
                 ("nav_schedule", "/ui/schedule", "/ui/schedule", None))


def _nav_link(label: str, href: str | None, *, on: bool = False, cls: str = "", num: str = "", count: Any = None) -> str:
    css = "nav-link" + (f" {cls}" if cls else "") + (" on" if on else "") + ("" if href else " locked")
    badge = f'<span class="nav-num" aria-hidden="true">{e(num)}</span>' if num else ""
    aria = ' aria-current="page"' if on else ""
    tally = f'<span class="nav-count">{e(count)}</span>' if count is not None else ""
    body = f"{badge}<span>{e(label)}</span>{tally}"
    return f'<a class="{css}" href="{e(href)}"{aria}>{body}</a>' if href else f'<span class="{css}"{aria}>{body}</span>'


def _is_done(i: int, stage: int | None, done: Collection[int] | None) -> bool:
    """done があれば本当に終わった段階だけ。なければ従来どおり「今の番号より前」。"""
    if done is not None:
        return i in done
    return bool(stage) and i < stage


def side_nav(user: Any, path: str, stage: int | None, links: Mapping[int, str] | None,
             counts: Mapping[str, int] | None = None, done: Collection[int] | None = None) -> Raw:
    """左の欄。教授は 3 つの画面、学生はホームと 8 段階。開けない段階は文字だけにする（判定は stage_links）。"""
    if user is None:
        return Raw("")
    if user.role == "professor":
        items = [_nav_link(t(key), href, on=path == href or path.startswith(prefix), count=(counts or {}).get(kind))
                 for key, href, prefix, kind in PROFESSOR_NAV]
    else:
        items = [_nav_link(t("nav_home"), "/ui/", on=path == "/ui/")]
        if stage or links:
            items.append(f'<p class="nav-heading">{e(t("nav_steps"))}</p>')
            for i in range(1, STUDENT_STAGES + 1):
                cls = "nav-stage" + (" done" if _is_done(i, stage, done) else "")
                items.append(_nav_link(t(f"stage_name_{i}"), (links or {}).get(i), on=i == stage, cls=cls, num=str(i)))
    return Raw(f'<nav class="deck-nav" aria-label="{e(t("nav_label"))}">{BRAND}{"".join(items)}</nav>')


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
           stage_links: Mapping[int, str] | None = None, can_switch: bool = True, path: str = "",
           nav_counts: Mapping[str, int] | None = None,
           done: Collection[int] | None = None) -> str:
    """ページ全体の HTML。stage は学生の画面の段階（1〜8）。指定すると上に 8 本の線を置く。

    stage_links（{段階: URL}）があれば、開ける段の線と、左の欄の項目をリンクにする。
    done（終わった段階の番号）があれば、完了印はそれだけに付ける。なければ「今の番号より前」を完了とする。
    path は今の画面の URL のパス。左の欄で今いる場所を示すために使う。
    """
    return render_file(
        TEMPLATES / "base.html",
        lang=DEFAULT_LANG,
        title=title,
        demo_note=t("common_demo_note"),
        part_css=part_css_links(),
        stage=stage_bar(stage, links=stage_links, done=done) if stage else Raw(""),
        app_class="app" if user is not None else "app no-nav",
        nav=side_nav(user, path, stage, stage_links, nav_counts, done),
        brand=BRAND if user is None else Raw(""),
        user_bar=user_bar(user, can_switch),
        notice=Raw(f'<p class="notice" role="status">{e(notice)}</p>') if notice else Raw(""),
        main=main,
    )
