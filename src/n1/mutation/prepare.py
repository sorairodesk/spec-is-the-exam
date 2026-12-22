"""出題の準備：Part 2 のガード、枠への割り当て、学生に見せる問題、DB に書く内容。

- 処理の前に `require_prediction_fixed`（interfaces §9.4）を通す。予測が確定していなければ 409。
- 表示順（YES と NO のどちらを枠 1 にするか）は Day 1 の資産で固定した順を使う（設計 §5.1「実出題は
  相互ヒントのない組・表示順を Day 1 の資産で固定する」）。資産に順が無いテンプレートは、決まった
  既定順を作らない（既定の順は YES/NO の区別を漏らす）。`UndecidedPolicy` にする。
- 書き込み（quizzes・quiz_keys）は、REVISING → PREDICTING の遷移の effects として呼び出し側に返す。
  遷移の持ち主が `attempts.transition(..., effects=...)` に渡す。
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Mapping

from n1.change.prediction import require_prediction_fixed
from n1.core import canonical
from n1.core.db import new_id

from . import quiz as quiz_mod
from .answers import has_problem_json
from .pair import QuizPair, QuizProblem, Runner, UndecidedPolicy, choose_quiz_pair
from .template import MutationTemplate, Reader


def slot_order(template_id: str, fixtures: list[Mapping[str, Any]]) -> tuple[str, str]:
    """固定資産（fixtures/quiz）にあるテンプレートの表示順を返す。無ければ UndecidedPolicy。"""
    found = [f for f in fixtures if f.get("template_id") == template_id]
    if len(found) != 1:
        raise UndecidedPolicy("slot_order_undefined", {"template_id": template_id, "fixtures": len(found)})
    order = tuple(found[0].get("order") or ())
    if sorted(order) != ["NO", "YES"]:
        raise UndecidedPolicy("slot_order_undefined", {"template_id": template_id, "order": order})
    return order  # type: ignore[return-value]


def assign_slots(pair: QuizPair, order: tuple[str, str]) -> list[tuple[int, QuizProblem]]:
    return [(i + 1, pair.problem(kind)) for i, kind in enumerate(order)]


def student_view(pair: QuizPair, slot: int, problem: QuizProblem, template: MutationTemplate) -> dict:
    """学生に見せる 1 問。正解鍵・YES/NO・case_id・purpose・AC は入れない。"""
    steps = []
    for s in problem.script.get("steps") or []:
        step = {"call": s.get("call"), "args": s.get("args")}
        if "bind" in s:
            step["bind"] = s["bind"]
        steps.append(step)
    return {
        "slot": slot,
        "points": dict(quiz_mod.POINTS),
        "mutation": {"file": pair.file, "line": pair.lineno, "before": pair.before_line, "after": pair.after_line},
        "input": steps,
        "q1": {"prompt": "変異版の出力は元版と変わるか", "choices": ["YES", "NO"]},
        "q2": {"prompt": quiz_mod.Q2_PROMPT, "format": quiz_mod.q2_format(template.q2["projection"])},
        "q3": {"prompt": quiz_mod.Q3_PROMPT,
               "options": [{"id": o["id"], "op": o.get("op"), "text": o["text"]} for o in template.q3_pool]},
        "q4": {"prompt": quiz_mod.Q4_PROMPT},
    }


def quiz_effects(pair: QuizPair, template: MutationTemplate, order: tuple[str, str], *, attempt_id: str,
                 p2_snapshot_id: str, quiz_ids: tuple[str, str] | None = None,
                 conn: sqlite3.Connection | None = None) -> tuple[list[tuple[str, tuple]], list[dict]]:
    """quizzes と quiz_keys に入れる (sql, params) の並びと、学生に見せる 2 問を返す。

    L3 の P2 凍結（REVISING → PREDICTING）が `attempts.transition(..., effects=...)` に渡す。
    quiz_ids を省くと新しい ID を作る。conn を渡し、quizzes に problem_json 列があれば問題本体も書く
    （列は L1 に依頼中。無ければ problem_sha だけ）。
    """
    if pair.source == "reference" and not pair.fallback_reason:
        raise ValueError("参照ペアには fallback_reason が要る")
    if pair.source == "student_revision" and pair.fallback_reason is not None:
        raise ValueError("学生版の fallback_reason は null")
    if quiz_ids is None:
        quiz_ids = (new_id("quiz_"), new_id("quiz_"))
    with_problem = conn is not None and has_problem_json(conn)
    effects: list[tuple[str, tuple]] = []
    views: list[dict] = []
    for (slot, problem), quiz_id in zip(assign_slots(pair, order), quiz_ids):
        view = student_view(pair, slot, problem, template)
        views.append(view)
        columns = ["quiz_id", "attempt_id", "p2_snapshot_id", "slot", "source", "fallback_reason", "template_id",
                   "ac_id", "problem_sha", "original_run_id", "mutant_run_id", "key_ref"]
        values = [quiz_id, attempt_id, p2_snapshot_id, slot, pair.source, pair.fallback_reason, pair.template_id,
                  pair.ac_id, canonical.sha256(view), pair.original_run_id, pair.mutant_run_id,
                  "quiz_keys:%s" % quiz_id]
        if with_problem:
            columns.append("problem_json")
            values.append(canonical.dumps(view).decode("utf-8"))
        effects.append((
            "INSERT INTO quizzes (%s) VALUES (%s)" % (", ".join(columns), ",".join("?" * len(columns))),
            tuple(values),
        ))
        effects.append((
            "INSERT INTO quiz_keys (quiz_id, answer_key_json) VALUES (?,?)",
            (quiz_id, canonical.dumps({**problem.key, "case_id": problem.case_id,
                                       "template_id": pair.template_id}).decode("utf-8")),
        ))
    return effects, views


def prepare_quiz(conn, attempt_id: str, p2_code_files: dict[str, bytes], candidates: list[MutationTemplate],
                 read: Reader, *, runner: Runner | None = None, limits_id: str | None = None,
                 run_prefix: str | None = None) -> QuizPair:
    """Part 2 の変異ペアを作る。予測の確定を先に確かめる（§9.4）。DB にはまだ書かない。"""
    require_prediction_fixed(conn, attempt_id)
    return choose_quiz_pair(p2_code_files, candidates, read, runner=runner, limits_id=limits_id,
                            run_prefix=run_prefix)


def load_answer_key(conn, quiz_id: str) -> dict:
    row = conn.execute("SELECT answer_key_json FROM quiz_keys WHERE quiz_id = ?", (quiz_id,)).fetchone()
    if row is None:
        raise KeyError(quiz_id)
    return json.loads(row[0])
