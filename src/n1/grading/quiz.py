"""変異 Quiz の採点の取り込み（設計 §5.1・§6、rubric-internal.json の P2-MUTATION）。

- Q1–Q3 は機械の 0/1 で L4 が採点する。L5 は L4 の採点関数（`MachineScorer`）を呼ぶだけで、自分では判定しない。
  既定は `n1.mutation.score_machine(conn, quiz_id, answer_id) -> {"q1","q2","q3"}` を呼ぶ（scorer を
  渡さなければ毎回探す）。無ければ「未接続」として 409 を返す（L4 に依頼中）。
- Q4 は教授が二部分（q4_a・q4_b）にそれぞれ 0・1/2・1 を付ける。YES は (mechanism, effect)、
  NO は (invariance, contrast) に当たる。`quiz_scores.q4_mech` に a、`q4_effect` に b を入れる。
- `quiz_scores` は追記のみで、主キーは (quiz_id, answer_id, seq)。教授が Q4 を付けたときに
  Q1–Q3 の機械の点と合わせて1行書く。訂正（ORAL_PENDING の間だけ）は seq を1つ進めた行の追記で行い、
  (quiz_id, answer_id) の seq が最大の行を今の点とする。
"""

from __future__ import annotations

import importlib
import sqlite3
from typing import Any, Callable, Mapping

from n1.change.prediction import require_prediction_fixed
from n1.contracts import AttemptState, Forbidden, InvalidRequest, NotFound, StateConflict
from n1.core import attempts
from n1.grading import evidence
from n1.grading._store import idempotent_write, request_body_sha
from n1.grading.score import Pending, Score, q4_db_value, q4_points, quiz_points, score_json, to_level, Q4_PART_LEVELS

OPERATION = "grading.q4"

MachineScorer = Callable[[sqlite3.Connection, str, str], Mapping[str, int]]


def default_machine_scorer() -> MachineScorer | None:
    """L4 の Q1–Q3 の採点関数。無ければ None。"""
    try:
        mod = importlib.import_module("n1.mutation")
    except ImportError:
        return None
    fn = getattr(mod, "score_machine", None)
    return fn if callable(fn) else None


def active_quizzes(conn: sqlite3.Connection, attempt_id: str) -> dict[int, sqlite3.Row]:
    """有効な（置き換えられていない）Quiz を slot ごとに。"""
    rows = conn.execute(
        "SELECT * FROM quizzes WHERE attempt_id=? AND superseded_by IS NULL ORDER BY slot, created_at_utc",
        (attempt_id,),
    ).fetchall()
    return {row["slot"]: row for row in rows}


def latest_answer(conn: sqlite3.Connection, quiz_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM quiz_answers WHERE quiz_id=? ORDER BY submitted_at_utc DESC, rowid DESC LIMIT 1",
        (quiz_id,),
    ).fetchone()


def _score_row(conn: sqlite3.Connection, quiz_id: str, answer_id: str) -> sqlite3.Row | None:
    """(quiz_id, answer_id) の今の点（seq が最大の行）。"""
    return conn.execute(
        "SELECT * FROM quiz_scores WHERE quiz_id=? AND answer_id=? ORDER BY seq DESC LIMIT 1", (quiz_id, answer_id)
    ).fetchone()


def _get_quiz(conn: sqlite3.Connection, quiz_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM quizzes WHERE quiz_id=?", (quiz_id,)).fetchone()
    if row is None:
        raise NotFound("Quiz が見つからない")
    return row


def _machine(scorer: MachineScorer | None, conn, quiz_id: str, answer_id: str) -> dict[str, int]:
    if scorer is None:
        raise StateConflict("Q1–Q3 の機械採点（L4）が未接続")
    result = scorer(conn, quiz_id, answer_id)
    out = {}
    for q in ("q1", "q2", "q3"):
        v = result.get(q) if isinstance(result, Mapping) else None
        if isinstance(v, bool) or v not in (0, 1):
            raise StateConflict(f"L4 の機械採点の {q} が 0/1 ではない")
        out[q] = v
    return out


def record_q4(
    conn: sqlite3.Connection,
    quiz_id: str,
    body: Mapping[str, Any],
    *,
    scored_by: str,
    request_id: str,
    expected_revision: int,
    machine_scorer: MachineScorer | None = None,
) -> tuple[dict, bool]:
    """Q4 の人手点を取り込み、Q1–Q3 の機械点と合わせて `quiz_scores` に1行書く。(応答, 再送か)。"""
    quiz = _get_quiz(conn, quiz_id)
    attempt_id = quiz["attempt_id"]
    att = attempts.get_attempt(conn, attempt_id)
    if not attempts.is_course_professor(conn, att.course_id, scored_by):
        raise Forbidden("Q4 を採点できるのはコースの教授だけ")
    if not isinstance(body, Mapping) or set(body) - {"answer_id", "q4_a", "q4_b"}:
        raise InvalidRequest("本文は {answer_id?, q4_a, q4_b}")
    body_sha = request_body_sha({"operation": OPERATION, "quiz_id": quiz_id, "body": dict(body)})
    replay = attempts.find_replay(conn, attempt_id, request_id, body_sha, actor_id=scored_by, operation=OPERATION)
    if replay is not None:
        return replay["response"], True
    if att.state != AttemptState.ORAL_PENDING:
        raise StateConflict(f"Q4 を採点できるのは ORAL_PENDING の間だけ（現在 {att.state.value}）")
    require_prediction_fixed(conn, attempt_id)
    a = to_level(body.get("q4_a"), Q4_PART_LEVELS, name="q4_a")
    b = to_level(body.get("q4_b"), Q4_PART_LEVELS, name="q4_b")

    def write() -> dict:
        q = _get_quiz(conn, quiz_id)
        if q["superseded_by"] is not None:
            raise StateConflict("置き換えられた Quiz は採点しない")
        target = evidence.p2_target(conn, attempt_id)
        if q["p2_snapshot_id"] != target["p2_snapshot_id"]:
            raise StateConflict("Quiz が今の P2 snapshot に結び付いていない")
        answer = latest_answer(conn, quiz_id)
        if answer is None:
            raise StateConflict("Quiz の回答がない")
        if body.get("answer_id") not in (None, answer["answer_id"]):
            raise StateConflict("answer_id が最新の回答ではない")
        prev = _score_row(conn, quiz_id, answer["answer_id"])
        seq = 1 if prev is None else prev["seq"] + 1      # 訂正は前の seq に1を足した行を追記する
        machine = _machine(machine_scorer or default_machine_scorer(), conn, quiz_id, answer["answer_id"])
        conn.execute(
            "INSERT INTO quiz_scores(quiz_id, answer_id, seq, q1, q2, q3, q4_mech, q4_effect, scored_by)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (quiz_id, answer["answer_id"], seq, machine["q1"], machine["q2"], machine["q3"],
             q4_db_value(a), q4_db_value(b), scored_by),
        )
        return {
            "quiz_id": quiz_id,
            "answer_id": answer["answer_id"],
            "seq": seq,
            "slot": q["slot"],
            **machine,
            "q4": score_json(q4_points(a, b)),
            "points": score_json(quiz_points(machine["q1"], machine["q2"], machine["q3"], a, b)),
        }

    return idempotent_write(
        conn,
        attempt_id=attempt_id,
        request_id=request_id,
        body_sha=body_sha,
        actor_id=scored_by,
        operation=OPERATION,
        expected_revision=expected_revision,
        write=write,
    )


def quiz_status(conn: sqlite3.Connection, attempt_id: str) -> dict[int, dict]:
    """slot 1・2 の今の点（Score）と記録。Quiz・回答・採点が欠ければ未判定。"""
    quizzes = active_quizzes(conn, attempt_id)
    out = {}
    for slot in (1, 2):
        q = quizzes.get(slot)
        if q is None:
            out[slot] = {"score": Pending(f"Quiz {slot} がない"), "quiz_id": None, "record": None}
            continue
        answer = latest_answer(conn, q["quiz_id"])
        if answer is None:
            out[slot] = {"score": Pending(f"Quiz {slot} の回答がない"), "quiz_id": q["quiz_id"], "record": None}
            continue
        row = _score_row(conn, q["quiz_id"], answer["answer_id"])
        if row is None:
            out[slot] = {"score": Pending(f"Quiz {slot} が未採点"), "quiz_id": q["quiz_id"], "record": None}
            continue
        score = quiz_points(row["q1"], row["q2"], row["q3"], row["q4_mech"], row["q4_effect"])
        if isinstance(score, Pending):
            score = Pending(f"Quiz {slot}: {score.reason}")
        out[slot] = {
            "score": score,
            "quiz_id": q["quiz_id"],
            "record": {
                "answer_id": answer["answer_id"],
                "seq": row["seq"],
                "q1": row["q1"], "q2": row["q2"], "q3": row["q3"],
                "q4_a": row["q4_mech"], "q4_b": row["q4_effect"],
                "scored_by": row["scored_by"],
            },
        }
    return out


def quiz_scores(status: Mapping[int, Mapping]) -> dict[int, Score]:
    return {slot: s["score"] for slot, s in status.items()}


def quiz_status_json(status: Mapping[int, Mapping]) -> dict:
    return {str(slot): {**{k: v for k, v in s.items() if k != "score"}, "score": score_json(s["score"])} for slot, s in status.items()}
