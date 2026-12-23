"""他の層が日本語で出す文を、英語の画面に出せる文にする表（L6 の中の1か所）。表示だけに使う。

- 引く対象は、変異クイズの設問（L4 の quiz モジュールの定数と q2_format）、M9 の分類の理由（L5）、
  教授の画面に出る例外の文（L5 grade.py・m9.py、core/attempts.py）。
- 原文の完全一致、または定型の前後一致で引く。当てはまらない文は原文のまま返す（訳を足さない）。
- 保存する値、API の JSON、採点に送る値は原文のまま。ここは HTML に出す直前にだけ使う。
- 学生の画面から職員用の訳（en-staff.json）は読まない。ここの訳は、画面に出る文の意味をそのまま英語にしただけで、
  答えのヒントや新しい情報を足さない。
"""

from __future__ import annotations

import re

from n1.web.display_en import student_text
from n1.web.format import state_label
from n1.web.ja_en_errors import translate

# ---------------------------------------------------------------- 変異クイズの設問

QUIZ_EXACT = {
    "変異版の出力は元版と変わるか": "Does the changed version's output differ from the original's?",
    "変異版の出力は何か": "What does the changed version output?",
    "指定入力に対する結果の根拠となる操作と条件を選べ":
        "Choose the operation and condition that account for the result for the given input.",
    "変異が指定入力にどう働くか、結果と根拠を説明せよ。結果が同じなら、差が出る別入力も示せ":
        "Explain how the change acts on the given input, with the result and the reason. "
        "If the result is the same, also give another input where the outputs would differ.",
    # q2_format の欄の名前
    "指定の手順の戻り値": "Return value of the given step",
    "指定の手順の結果（success か例外の型名）": "Result of the given step (success, or the exception type name)",
    "最後の一覧の件数": "Number of items in the last list",
    "最後の一覧の copy_id を順に": "The copy_id values in the last list, in order",
}
QUIZ_FIELD = re.compile(r"^指定の手順の戻り値の (.+)$", re.S)


def quiz_text(original):
    """学生に見せる設問・欄の名前。学生用の訳（materials/display）を先に、なければこの表、なければ原文。"""
    if not isinstance(original, str) or not original:
        return original
    shown = student_text(original)
    if shown != original:
        return shown
    if original in QUIZ_EXACT:
        return QUIZ_EXACT[original]
    m = QUIZ_FIELD.match(original)
    if m:
        return f"The {m[1]} of the given step's return value"
    return original


# ---------------------------------------------------------------- M9 の分類の理由

_DIAGNOSTICS = {"①": "format vs. prediction gap", "②": "part change"}


def _part_change_na(reason: str) -> str:
    from n1.web.pages.prof_m8 import na_text

    if reason == "理由なし":
        return "No reason was recorded."
    return na_text(reason)


def _waiting(state: str) -> str:
    return state_label(state) or state


_M9_WHOLE = (
    (re.compile(r"^要確認なし$"), lambda m: "Nothing flagged"),
    (re.compile(r"^採点待ち（(.*)）$", re.S), lambda m: f"Waiting for grading ({_waiting(m[1])})"),
    (re.compile(r"^M8 の記録がない$"), lambda m: "No diagnostics recorded"),
    (re.compile(r"^M8 の②を算出できない（(.*)）$", re.S),
     lambda m: f"The part change cannot be computed. {_part_change_na(m[1])}"),
    (re.compile(r"^締切より後に READY になった（次のバッチ）$"),
     lambda m: "Became ready to finalize after the cutoff (next batch)"),
    (re.compile(r"^M8 (.+) が要確認$"),
     lambda m: "Flagged for review: " + ", ".join(_DIAGNOSTICS.get(k, k) for k in m[1].split("・"))),
)


def m9_reason_text(original):
    text = "" if original is None else str(original)
    for pattern, build in _M9_WHOLE:
        m = pattern.match(text)
        if m:
            return build(m)
    return text


# ---------------------------------------------------------------- 教授の画面に出る例外の文

_STATE = r"(\w+)"
_LISTED = (  # 「前置き: 項目、項目」の形。項目は未判定の理由と同じ形なので prof_reasons で訳す
    (re.compile(r"^READY へ進む採点が足りない: (.*)$", re.S), "Grading needed before READY is incomplete: "),
    (re.compile(r"^確定できない（未判定・欠測）: (.*)$", re.S), "Cannot finalize (undecided or missing): "),
    (re.compile(r"^再計算が済んでいない改訂がある。再計算してから確定する: (.*)$", re.S),
     "An amendment has not been recalculated. Recalculate before finalizing: "),
)
_ERROR_WHOLE = (
    (re.compile(rf"^{_STATE} から {_STATE} へは遷移できない$"),
     lambda m: f"Cannot move from \"{_waiting(m[1])}\" to \"{_waiting(m[2])}\""),
    (re.compile(rf"^{_STATE} では成績を取り直せない（READY だけ）$"),
     lambda m: f"The grade can be refreshed only when the attempt is ready to finalize (now: {_waiting(m[1])})"),
    (re.compile(rf"^{_STATE} では教授の枠を採点しない$"),
     lambda m: f"Professor inputs cannot be graded now ({_waiting(m[1])})"),
    (re.compile(r"^M9 の分類（①フラグか②抽選の母集団）に入っていない$"),
     lambda m: "This answer has not been through the reading sample yet"),
    (re.compile(r"^READY のあとに成績が変わった。refresh_ready で M8 を取り直してから確定する$"),
     lambda m: "The grade changed after it was marked ready. Refresh the grade before finalizing"),
    (re.compile(r"^FINAL の後は採点を変えない$"), lambda m: "Grading cannot be changed after FINAL"),
    (re.compile(r"^revision が一致しない（現在 (\d+)）$"), lambda m: f"The revision does not match (current {m[1]})"),
    (re.compile(r"^READY にできるのはコースの教授だけ$"),
     lambda m: "Only the course professor can mark an attempt ready to finalize"),
    (re.compile(r"^確定できるのはコースの教授だけ$"), lambda m: "Only the course professor can finalize"),
    (re.compile(r"^成績を取り直せるのはコースの教授だけ$"), lambda m: "Only the course professor can refresh the grade"),
    (re.compile(r"^教授の枠を採点できるのはコースの教授だけ$"),
     lambda m: "Only the course professor can grade professor inputs"),
    (re.compile(r"^M9 のバッチを作れるのはコースの教授だけ$"),
     lambda m: "Only the course professor can run the reading sample"),
    (re.compile(r"^この Attempt を操作する権限がない$"), lambda m: "You do not have permission to act on this attempt"),
    (re.compile(r"^attempt が見つからない$"), lambda m: "Attempt not found"),
    (re.compile(r"^取り直しの途中で Attempt が変わった$"), lambda m: "The attempt changed while the grade was being refreshed"),
    (re.compile(r"^この試験の rubric にスライドの採点はない$"), lambda m: "This exam's rubric has no slide grading"),
    (re.compile(r"^締切がまだ来ていない$"), lambda m: "The cutoff has not arrived yet"),
    (re.compile(r"^バッチの数が一致しない（現在 (\d+)）$"), lambda m: f"The number of batches does not match (current {m[1]})"),
    (re.compile(r"^締切は前のバッチより後にする（引き直さない）$"),
     lambda m: "The cutoff must be after the previous batch (no redraw)"),
    (re.compile(r"^後続のバッチの締切は 00:00 JST$"), lambda m: "Later batches must have a cutoff of 00:00 JST"),
    # 閲覧・読了の記録（interfaces §9.16）
    (re.compile(r"^閲覧・読了を記録できるのはコースの教授だけ$"),
     lambda m: "Only the course professor can record views and readings"),
    (re.compile(r"^M9 で精読の対象に分類する前と、対象外の答案には読了を記録しない$"),
     lambda m: "Reading cannot be recorded before the reading sample picks this answer, or for an excluded answer"),
    (re.compile(r"^同じ X-Request-Id で本文が異なる$"), lambda m: "The same request ID was used with a different body"),
    (re.compile(r"^同じ X-Request-Id で操作が異なる$"), lambda m: "The same request ID was used for a different action"),
    (re.compile(r"^この X-Request-Id は別の利用者の要求で使われている$"),
     lambda m: "This request ID was used by another user"),
    (re.compile(r"^kind は .* のどれか$"), lambda m: "The kind must be read, prep or oral"),
    (re.compile(r"^minutes は 0〜(\d+) の整数$"), lambda m: f"Minutes must be a whole number from 0 to {m[1]}"),
    (re.compile(r"^read には分数を付けない$"), lambda m: "A read record has no minutes"),
    (re.compile(r"^request_id が必要$"), lambda m: "A request ID is required"),
)


def _internal_names(text: str) -> str:
    """文の中に残った内部名（p2_revision.spec_revision など）を、画面の項目名にする。"""
    from n1.web.pages.prof_reasons import SUB_LABELS
    from n1.web.strings import t

    for key in sorted(SUB_LABELS, key=len, reverse=True):
        if key in text:
            text = text.replace(key, t(SUB_LABELS[key]))
    return text


def error_text(original):
    """例外の文を英語にする。知らない文は原文のまま（内部名だけは項目名にする）。"""
    from n1.web.pages.prof_reasons import reason_known, reason_text

    text = "" if original is None else str(original)
    for pattern, head in _LISTED:
        m = pattern.match(text)
        if m:
            items = m[1] if reason_known(m[1]) else None
            if items is None:
                items = "; ".join(reason_text(p) for p in m[1].split("、"))
            else:
                items = reason_text(m[1])
            return head + items
    for pattern, build in _ERROR_WHOLE:
        m = pattern.match(text)
        if m:
            return build(m)
    shown = translate(text)
    return _internal_names(text if shown is None else shown)
