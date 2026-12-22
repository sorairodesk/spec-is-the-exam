"""string.Template を包んだ小さなレンダラ（自動エスケープ付き）。

テンプレートは `$name` / `${name}` を使う。値は既定で HTML エスケープする。
信頼できる HTML 断片だけ Raw で包む。リストなどは呼び出し側で Raw に組み立てる。
"""

from __future__ import annotations

import html
from pathlib import Path
from string import Template
from typing import Any


class Raw(str):
    """エスケープしない HTML 断片。"""


def escape(value: Any) -> str:
    if isinstance(value, Raw):
        return str(value)
    return html.escape("" if value is None else str(value), quote=True)


def render(template: str, **context: Any) -> str:
    return Template(template).substitute({k: escape(v) for k, v in context.items()})


def render_file(path: str | Path, **context: Any) -> str:
    return render(Path(path).read_text(encoding="utf-8"), **context)


def join_raw(parts: list[str], sep: str = "") -> Raw:
    """既にエスケープ済みの断片を連結する。"""
    return Raw(sep.join(parts))
