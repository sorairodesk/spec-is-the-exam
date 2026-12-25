"""L5 が返す「未判定」の理由（日本語の文字列）を、英語の画面に出せる文言にする。

L5 の理由は鍵のない文字列なので、既知の形だけを正規表現で置き換える。知らない形は
- ASCII だけならそのまま、
- 日本語を含むなら汎用の文言に置き換える（原文は出さない）。
L5 の文言を変えたときは、ここの表を合わせる（tests/l6/prof/test_prof_reasons.py が L5 の文言で確かめる）。
"""

from __future__ import annotations

import re
from typing import Any

from n1.api.render import escape as e
from n1.web.strings import t

SUB_LABELS = {
    "p1_judgment.stack_rationale": "prof_written_stack_rationale",
    "p1_judgment.design_intent": "prof_written_design_intent",
    "p1_judgment.reason_alternative": "pf_reason_alternative",
    "p1_judgment.cost_responsibility": "pf_cost_responsibility",
    "p2_revision.spec_revision": "pf_spec_revision",
    "p2_turn_decision": "pf_turn_decision",
    "p2_presentation.craft": "prof_slides_craft",
    "p2_presentation.delivery": "prof_slides_delivery",
}
_JA = re.compile(r"[　-ヿ㐀-鿿＀-￯]")


def _label(key: str) -> str:
    return t(SUB_LABELS[key]) if key in SUB_LABELS else key


# (パターン, 文言の鍵, 文言に渡す値を取り出す関数)
_WHOLE = (
    (re.compile(r"^口頭 (q\d) が未記録$"), "prof_why_oral_missing", lambda m: {"q": m[1]}),
    (re.compile(r"^口頭 (q\d) の記録が今の版と合わない$"), "prof_why_oral_stale", lambda m: {"q": m[1]}),
    (re.compile(r"^口頭 (q\d)（.*）$", re.S), "prof_why_oral_check", lambda m: {"q": m[1]}),
    (re.compile(r"^口頭の対象が決まらない"), "prof_why_oral_target", lambda m: {}),
    (re.compile(r"^Quiz (\d) がない$"), "prof_why_quiz_none", lambda m: {"n": m[1]}),
    (re.compile(r"^Quiz (\d) の回答がない$"), "prof_why_quiz_no_answer", lambda m: {"n": m[1]}),
    (re.compile(r"^Quiz (\d) が未採点$"), "prof_why_quiz_unscored", lambda m: {"n": m[1]}),
    (re.compile(r"^(\S+) が未判定(?:（教授の判定がない）)?$"), "prof_why_undecided", lambda m: {"what": _label(m[1])}),
    (re.compile(r"^(\S+) が未採点$"), "prof_why_unscored", lambda m: {"what": _label(m[1])}),
    (re.compile(r"^(\S+) が未入力$"), "prof_why_unentered", lambda m: {"what": _label(m[1])}),
    (re.compile(r"^(\S+) の記録がない$"), "prof_why_no_record", lambda m: {"what": _label(m[1])}),
    (re.compile(r"^(\S+) の分母が0$"), "prof_why_zero", lambda m: {"what": _label(m[1])}),
    (re.compile(r"^影響予測がない$"), "prof_why_no_prediction", lambda m: {}),
    (re.compile(r"^(\S+) が見つからない$"), "prof_why_not_found", lambda m: {"what": _label(m[1])}),
)
_QUIZ_PREFIX = re.compile(r"^Quiz (\d): (.*)$", re.S)
_QUIZ_PART = re.compile(r"^(Q\d) が未採点$")


def _one(raw: str) -> str | None:
    for pattern, key, pick in _WHOLE:
        m = pattern.match(raw)
        if m:
            return t(key, **pick(m))
    return None


def reason_known(raw: str) -> bool:
    return _translate(raw) is not None


def _single(raw: str) -> str | None:
    """「、」でつながっていない 1 件（または 1 つの Quiz の複数の Q）を訳す。"""
    one = _one(raw)
    if one is not None:
        return one
    m = _QUIZ_PREFIX.match(raw)
    if m:
        parts = []
        for piece in m[2].split("、"):
            pm = _QUIZ_PART.match(piece)
            if pm is None:
                return None
            parts.append(t("prof_why_quiz_part", part=pm[1]))
        return t("prof_why_quiz_parts", n=m[1], parts=", ".join(dict.fromkeys(parts)))
    return None


def _groups(raw: str) -> list[str]:
    """「、」で分け、`Quiz n:` で始まる塊の後ろの Q だけの断片は、その塊に戻す。"""
    groups: list[str] = []
    for piece in raw.split("、"):
        if groups and _QUIZ_PREFIX.match(groups[-1]) and _QUIZ_PART.match(piece):
            groups[-1] += "、" + piece
        else:
            groups.append(piece)
    return groups


def _translate(raw: str) -> str | None:
    one = _single(raw)
    if one is not None:
        return one
    if "、" in raw:  # total() が理由を「、」でつないだもの（Quiz が複数でもよい）
        pieces = [_single(p) for p in _groups(raw)]
        if all(p is not None for p in pieces):
            return "; ".join(dict.fromkeys(p for p in pieces if p))
    return None


def reason_text(raw: Any) -> str:
    """理由の文字列を英語にする。知らない日本語は汎用の文言にする。"""
    text = str(raw if raw is not None else "")
    translated = _translate(text)
    if translated is not None:
        return translated
    return t("prof_why_other") if _JA.search(text) else text


def score_label(score: Any) -> str:
    """L5 の score_json を文字にする。未判定の理由だけ英語にする（点の文字は L5 の display）。"""
    if isinstance(score, dict) and score.get("pending"):
        reason = reason_text(score.get("reason")) if score.get("reason") else t("score_no_reason")
        return t("score_pending", reason=reason)
    from n1.web.pages.student_quiz import score_text

    return score_text(score)


def score_chip(score: Any) -> str:
    """一覧の表に出す点。未判定は Pending の札だけにし、理由は title に置く。"""
    if isinstance(score, dict) and score.get("pending"):
        reason = reason_text(score.get("reason")) if score.get("reason") else t("score_no_reason")
        return f'<span class="no-score" title="{e(reason)}" aria-label="{e(t("common_pending"))}">{e(t("prof_none"))}</span>'
    if not isinstance(score, dict):
        return e(t("prof_none"))
    return e(score_label(score))
