"""変異 Quiz の回答の受け付け（PREDICTING → ORAL_PENDING）と Q1–Q3 の機械採点（設計 §3.2・§5.1）。

回答（POST の本文）
    {"answers": [{"quiz_id": "...", "q1": "YES", "q2": [...], "q3": "O1", "q4": "…"}, ...]}
- 有効な Quiz（superseded_by が NULL）の slot 1・2 の両方に、1 回でまとめて答える。2 問の回答がそろうと
  遷移の証拠（attempts.EVIDENCE_REQUIREMENTS）を満たすので、quiz_answers は遷移と同じ取引（effects）で書く。
- 形が違うもの（型・未知の項目・quiz_id の過不足・長すぎる文）は 422。誤答は受け付けて、採点で 0 にする。
- 学生への応答に、鍵・YES/NO・点を入れない。

`score_machine(conn, quiz_id, answer_id)` は L5 が Q4 の取り込みのときに呼ぶ（`n1.grading.quiz`）。
値は 0 か 1 の int。L5 はこの値をそのまま quiz_scores（INTEGER）に書くので、Fraction では渡さない。
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Mapping

from n1.change.prediction import require_prediction_fixed
from n1.contracts import AttemptState, Forbidden, InvalidRequest, NotFound, StateConflict
from n1.core import attempts, canonical
from n1.core.db import new_id, utc_now

from . import quiz as quiz_mod

OPERATION = attempts.operation_name(AttemptState.ORAL_PENDING)
MAX_TEXT_CHARS = 4000
MAX_Q2_ITEMS = 20
_ANSWER_KEYS = {"quiz_id", "q1", "q2", "q3", "q4"}


# ---------------------------------------------------------------- 読み出し

def active_quizzes(conn: sqlite3.Connection, attempt_id: str) -> list[sqlite3.Row]:
    """有効な Quiz（置き換えられていないもの）を slot の順に。"""
    return conn.execute(
        "SELECT * FROM quizzes WHERE attempt_id=? AND superseded_by IS NULL ORDER BY slot, rowid",
        (attempt_id,),
    ).fetchall()


def _problem(row: sqlite3.Row) -> dict:
    if not row["problem_json"]:
        raise StateConflict("Quiz の問題本体が記録されていない（quizzes.problem_json が空）")
    return json.loads(row["problem_json"])


def _active_or_conflict(conn: sqlite3.Connection, attempt_id: str) -> list[sqlite3.Row]:
    rows = active_quizzes(conn, attempt_id)
    if not rows:
        raise StateConflict("Quiz はまだ出題されていない")
    return rows


def student_quiz(conn: sqlite3.Connection, attempt_id: str) -> list[dict]:
    """学生に見せる有効な Quiz（L6 の画面が使う）。slot の順に、prepare.student_view の形に quiz_id を足したもの。

    problem_json は出題のときに鍵を除いて書いたものなので、鍵・YES/NO・case_id は入らない。
    本人確認と状態の確認は呼び出し側（HTTP の層）が行う。
    """
    return [{**_problem(row), "quiz_id": row["quiz_id"]} for row in _active_or_conflict(conn, attempt_id)]


def quiz_views(conn: sqlite3.Connection, attempt_id: str, *, staff: bool = False) -> list[dict]:
    """有効な Quiz の表示。学生には問題本体だけ、教授には出題の記録と鍵も返す。

    問題本体は quizzes.problem_json から読む。空なら StateConflict（409）。
    """
    out = []
    for row in _active_or_conflict(conn, attempt_id):
        item = {"quiz_id": row["quiz_id"], "slot": row["slot"], "problem": _problem(row)}
        if staff:
            key = conn.execute("SELECT answer_key_json FROM quiz_keys WHERE quiz_id=?", (row["quiz_id"],)).fetchone()
            item.update({
                "source": row["source"],
                "fallback_reason": row["fallback_reason"],
                "template_id": row["template_id"],
                "ac_id": row["ac_id"],
                "problem_sha": row["problem_sha"],
                "original_run_id": row["original_run_id"],
                "mutant_run_id": row["mutant_run_id"],
                "answer_key": json.loads(key["answer_key_json"]) if key else None,
            })
        out.append(item)
    return out


# ---------------------------------------------------------------- 入力の検証

def _text(v: Any, name: str) -> str:
    if not isinstance(v, str):
        raise InvalidRequest(f"{name} は文字列")
    if len(v) > MAX_TEXT_CHARS:
        raise InvalidRequest(f"{name} が長すぎる（{MAX_TEXT_CHARS} 字まで）")
    return v


def _q2_item(v: Any) -> Any:
    if isinstance(v, bool) or not isinstance(v, (str, int)):
        raise InvalidRequest("q2 の要素は文字列か整数")
    if isinstance(v, str):
        _text(v, "q2 の要素")
    return v


def validate_answer(item: Any) -> dict:
    """1 問分の回答の形を確かめる。値の正誤は見ない（採点で 0/1 にする）。"""
    if not isinstance(item, dict):
        raise InvalidRequest("回答は JSON オブジェクト")
    extra = sorted(set(item) - _ANSWER_KEYS)
    if extra:
        raise InvalidRequest(f"回答に未知の項目: {extra}")
    missing = sorted(_ANSWER_KEYS - set(item))
    if missing:
        raise InvalidRequest(f"回答に項目がない: {missing}")
    quiz_id = _text(item["quiz_id"], "quiz_id")
    q2 = item["q2"]
    if not isinstance(q2, list) or not q2 or len(q2) > MAX_Q2_ITEMS:
        raise InvalidRequest(f"q2 は 1〜{MAX_Q2_ITEMS} 個の値の配列")
    q3 = item["q3"]
    if isinstance(q3, list):
        if len(q3) != 1:
            raise InvalidRequest("q3 は選択肢 ID 1 つ")
        q3 = q3[0]
    return {
        "quiz_id": quiz_id,
        "q1": _text(item["q1"], "q1"),
        "q2": [_q2_item(v) for v in q2],
        "q3": _text(q3, "q3"),
        "q4": _text(item["q4"], "q4"),
    }


def validate_answers(body: Any) -> list[dict]:
    if not isinstance(body, dict) or set(body) != {"answers"}:
        raise InvalidRequest("本文は {\"answers\": [...]}")
    raw = body["answers"]
    if not isinstance(raw, list) or len(raw) != 2:
        raise InvalidRequest("answers は 2 問分の配列")
    answers = [validate_answer(a) for a in raw]
    if len({a["quiz_id"] for a in answers}) != 2:
        raise InvalidRequest("同じ quiz_id への回答が重複している")
    return answers


# ---------------------------------------------------------------- 提出

def submit_answers(
    conn: sqlite3.Connection,
    attempt_id: str,
    body: Any,
    *,
    actor_id: str,
    request_id: str,
    expected_revision: int,
) -> tuple[dict, bool]:
    """本人の 2 問の回答を記録し、PREDICTING → ORAL_PENDING。(応答, 再送か) を返す。"""
    att = attempts.get_attempt(conn, attempt_id)
    if att.student_id != actor_id:
        raise Forbidden("Quiz に答えられるのは本人だけ")
    try:
        body_sha = canonical.sha256({"operation": OPERATION, "body": body})
    except (ValueError, TypeError) as exc:
        raise InvalidRequest(str(exc)) from exc
    replay = attempts.find_replay(conn, attempt_id, request_id, body_sha, actor_id=actor_id, operation=OPERATION)
    if replay is not None:
        return replay["response"], True
    if att.state != AttemptState.PREDICTING:
        raise StateConflict(f"Quiz に答えられる状態ではない（{att.state.value}）")
    require_prediction_fixed(conn, attempt_id)
    answers = validate_answers(body)

    quizzes = {row["quiz_id"]: row for row in active_quizzes(conn, attempt_id)}
    if sorted(row["slot"] for row in quizzes.values()) != [1, 2]:
        raise StateConflict("有効な Quiz が 2 問そろっていない")
    if {a["quiz_id"] for a in answers} != set(quizzes):
        raise InvalidRequest("answers の quiz_id が出題した 2 問と一致しない")

    now = utc_now()
    effects = []
    recorded = []
    for a in sorted(answers, key=lambda a: quizzes[a["quiz_id"]]["slot"]):
        answer_id = new_id("qa_")
        effects.append((
            "INSERT INTO quiz_answers(answer_id, quiz_id, q1, q2_json, q3_json, q4_text, submitted_at_utc)"
            " VALUES (?,?,?,?,?,?,?)",
            (answer_id, a["quiz_id"], a["q1"], canonical.dumps(a["q2"]).decode(),
             canonical.dumps(a["q3"]).decode(), a["q4"], now),
        ))
        recorded.append({"quiz_id": a["quiz_id"], "slot": quizzes[a["quiz_id"]]["slot"], "answer_id": answer_id})
    response = {
        "attempt_id": attempt_id,
        "state": AttemptState.ORAL_PENDING.value,
        "revision": expected_revision + 1,
        "answers": recorded,
        "submitted_at_utc": now,
    }
    attempts.transition(
        conn, attempt_id, to_state=AttemptState.ORAL_PENDING, expected_revision=expected_revision,
        request_id=request_id, body_sha=body_sha, actor_id=actor_id, effects=effects, response=response,
    )
    stored = attempts.find_replay(conn, attempt_id, request_id, body_sha, actor_id=actor_id, operation=OPERATION)
    final = stored["response"]
    return final, final["answers"] != recorded


# ---------------------------------------------------------------- 機械採点

def score_machine(conn: sqlite3.Connection, quiz_id: str, answer_id: str) -> dict[str, int]:
    """Q1–Q3 を鍵と照合して 0/1 にする（L5 の MachineScorer）。"""
    key_row = conn.execute("SELECT answer_key_json FROM quiz_keys WHERE quiz_id=?", (quiz_id,)).fetchone()
    if key_row is None:
        raise NotFound("Quiz の鍵が見つからない")
    ans = conn.execute("SELECT * FROM quiz_answers WHERE answer_id=?", (answer_id,)).fetchone()
    if ans is None or ans["quiz_id"] != quiz_id:
        raise NotFound("この Quiz の回答が見つからない")
    key = json.loads(key_row["answer_key_json"])
    if not isinstance(key, Mapping) or not {"q1", "q2", "q3"} <= set(key):
        raise StateConflict("Quiz の鍵に q1・q2・q3 がない")
    answer = {
        "q1": ans["q1"],
        "q2": json.loads(ans["q2_json"]) if ans["q2_json"] is not None else None,
        "q3": json.loads(ans["q3_json"]) if ans["q3_json"] is not None else None,
    }
    return quiz_mod.score_q123(key, answer)
