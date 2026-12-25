"""表示用の小さな整形関数と、画面をまたいで使う定数（L6）。文言そのものは strings.py に置く。"""

from __future__ import annotations

import datetime
import json
from typing import Any

from n1.grading.score import display_half_up
from n1.web.strings import t

JST = datetime.timezone(datetime.timedelta(hours=9), "JST")

STATE_ORDER = ["DRAFT", "AUTHORING", "FROZEN", "CHANGE_OPEN", "REVISING", "PREDICTING", "ORAL_PENDING", "READY", "FINAL"]


def state_label(state: str) -> str:
    """状態名の説明文。未知の状態は空文字。"""
    return t(f"state_{state}") if state in STATE_ORDER else ""


def jst(utc_text: str | None) -> str:
    """UTC の ISO 8601 を JST で表示する（保存は UTC のまま。interfaces 冒頭）。"""
    if not utc_text:
        return "—"
    try:
        value = datetime.datetime.fromisoformat(utc_text.replace("Z", "+00:00"))
    except ValueError:
        return utc_text
    if value.tzinfo is None:
        value = value.replace(tzinfo=datetime.timezone.utc)
    return value.astimezone(JST).strftime("%Y-%m-%d %H:%M JST")


def short(sha: str | None, n: int = 12) -> str:
    return (sha or "")[:n] or "—"


def pretty_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True)


def text_of(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def level_options(levels) -> list[tuple[str, str]]:
    """段階（Fraction）を、フォームの値（"5/2"）と表示（"2.5"）の組にする。"""
    return [(str(x), display_half_up(x).rstrip("0").rstrip(".")) for x in levels]
