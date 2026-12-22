"""Q2 の射影、正解鍵、Q1–Q3 の採点、学生に見せる問題（設計 §5.1）。

- Q1 は "YES"／"NO"、Q2 は変異版の出力を射影した値の並び、Q3 は選択肢 ID 1つ。どれも正規化してから
  0/1 で採点する。Q4 は教員が採点する（ここでは扱わない）。
- 学生に見せる問題には、YES/NO の区別、台本の case_id（"-YES"/"-NO" を含む）、purpose、AC、正解鍵を
  入れない（設計 §5.1「学生には問題の内訳・順序の規則・YES/NOタグを公開しない」）。
"""
from __future__ import annotations

import unicodedata
from typing import Any

POINTS = {"q1": 1, "q2": 1, "q3": 1, "q4": 2}
Q2_PROMPT = "変異版の出力は何か"
Q3_PROMPT = "指定入力に対する結果の根拠となる操作と条件を選べ"
Q4_PROMPT = "変異が指定入力にどう働くか、結果と根拠を説明せよ。結果が同じなら、差が出る別入力も示せ"


class ProjectionError(ValueError):
    pass


# ---------------------------------------------------------------- Q2 の射影

def _step(steps: list, index: int) -> dict:
    try:
        return steps[index]
    except (IndexError, TypeError) as exc:
        raise ProjectionError("手順 %r がない" % index) from exc


def _outcome(step: dict) -> str:
    if step.get("kind") == "raise":
        return str(step.get("exception"))
    if step.get("kind") in ("return", "state"):
        return "success"
    raise ProjectionError("手順の種類が不明: %r" % step.get("kind"))


def _returned(step: dict) -> Any:
    if step.get("kind") != "return":
        raise ProjectionError("値を返していない手順を射影した")
    return step.get("value")


def project(steps: list, projection: dict) -> list:
    """期待値（または観測値を同じ形にしたもの）の手順の並びから、Q2 で問う値を取り出す。"""
    kind = projection.get("kind")
    if kind == "value":
        return [_returned(_step(steps, projection["step"]))]
    if kind == "field":
        value = _returned(_step(steps, projection["step"]))
        if not isinstance(value, dict) or projection["field"] not in value:
            raise ProjectionError("欄 %r がない" % projection.get("field"))
        return [value[projection["field"]]]
    if kind == "outcome":
        return [_outcome(_step(steps, projection["step"]))]
    if kind == "outcome_count":
        value = _returned(_step(steps, projection["count_step"]))
        if not isinstance(value, list):
            raise ProjectionError("件数を数える手順が一覧を返していない")
        return [_outcome(_step(steps, projection["outcome_step"])), len(value)]
    if kind == "copy_ids":
        value = _returned(_step(steps, projection["step"]))
        if not isinstance(value, list) or not all(isinstance(x, dict) and "copy_id" in x for x in value):
            raise ProjectionError("copy_id の一覧として読めない")
        return [x["copy_id"] for x in value]
    raise ProjectionError("未知の射影: %r" % kind)


def q2_format(projection: dict) -> dict:
    """学生に見せる Q2 の答え方（何を何個並べるか）。値そのものは含まない。"""
    kind = projection.get("kind")
    hints = {
        "value": ["指定の手順の戻り値"],
        "field": ["指定の手順の戻り値の %s" % projection.get("field")],
        "outcome": ["指定の手順の結果（success か例外の型名）"],
        "outcome_count": ["指定の手順の結果（success か例外の型名）", "最後の一覧の件数"],
        "copy_ids": ["最後の一覧の copy_id を順に"],
    }
    if kind not in hints:
        raise ProjectionError("未知の射影: %r" % kind)
    out = {"kind": kind, "items": hints[kind]}
    for k in ("step", "outcome_step", "count_step"):
        if k in projection:
            out[k] = projection[k]
    if "field" in projection:
        out["field"] = projection["field"]
    return out


# ---------------------------------------------------------------- 正規化と採点

def _norm_text(v: Any) -> str | None:
    if not isinstance(v, str):
        return None
    return unicodedata.normalize("NFKC", v).strip()


def _norm_q1(v: Any) -> str | None:
    s = _norm_text(v)
    return s.upper() if s is not None else None


def _q2_item_equal(key: Any, ans: Any) -> bool:
    if isinstance(key, bool) or isinstance(ans, bool):
        return type(key) is type(ans) and key == ans
    if isinstance(key, int):
        if isinstance(ans, int):
            return ans == key
        s = _norm_text(ans)
        if s is None or not s.lstrip("-").isdigit():
            return False
        return int(s) == key
    if isinstance(key, str):
        s = _norm_text(ans)
        return s is not None and s == unicodedata.normalize("NFKC", key).strip()
    return key == ans


def score_q1(key: str, answer: Any) -> int:
    return int(_norm_q1(answer) == key)


def score_q2(key: list, answer: Any) -> int:
    if not isinstance(answer, (list, tuple)) or len(answer) != len(key):
        return 0
    return int(all(_q2_item_equal(k, a) for k, a in zip(key, answer)))


def score_q3(accepted: list, answer: Any) -> int:
    if isinstance(answer, (list, tuple)):
        if len(answer) != 1:
            return 0
        answer = answer[0]
    s = _norm_q1(answer)
    return int(s is not None and s in accepted)


def score_q123(key: dict, answer: dict) -> dict:
    """key は problem_key() の形、answer は {"q1", "q2", "q3"}。各 0/1 を返す。"""
    return {
        "q1": score_q1(key["q1"], answer.get("q1")),
        "q2": score_q2(key["q2"], answer.get("q2")),
        "q3": score_q3(key["q3"], answer.get("q3")),
    }


def problem_key(kind: str, q2_key: list, q3_accepted: list, q4: dict | None = None) -> dict:
    """1 問分の正解鍵（staff のみ。quiz_keys.answer_key_json に入れる）。"""
    if kind not in ("YES", "NO"):
        raise ValueError("kind は YES か NO")
    out = {"q1": kind, "q2": list(q2_key), "q3": list(q3_accepted)}
    if q4 is not None:
        out["q4"] = q4
    return out
