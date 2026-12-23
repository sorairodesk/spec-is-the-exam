"""L5 のテスト用の共通部品。

- 教材は materials/ の JSON だけを読む（学生コード・参照実装は import も exec もしない）。
- ExamVersion は MANIFEST-ASSETS.json の entry（カード・台帳・変異テンプレート・口頭バンク・職員用ルーブリック）で登録し、
  L1 の manifest.approve（GitResolver で HEAD に固定）で承認する。
- P2 snapshot・Quiz・回答は、L3・L4 がまだ書かないので、テストの fixture として DB に直接入れる
  （遷移は attempts.transition を通し、EVIDENCE_REQUIREMENTS を満たす）。
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from n1.change import prediction as prediction_mod
from n1.change import publication as release_mod
from n1.change import ticket as ticket_mod
from n1.change.materials import REPO_ROOT
from n1.core import attempts, canonical, manifest
from n1.core.db import new_id

MATERIALS = REPO_ROOT / "materials"

L5_ITEMS = (
    "cases/index.json",
    "cards/C1.json",
    "cards/C2.json",
    "cards/C6.json",
    "ledger/teacher-ledger.json",
    "mutation/q3-pool.json",
    "oral/oral-bank.json",
    "staff/rubric-internal.json",
)
L5_PREFIXES = ("mutation/templates/",)

RULES = {
    "ruleset_version": "F-2026.12.22-1",
    "dictionary_version": "D-2026.12.22-1",
    "m8_format_rule_ids": [],
    "m8_threshold_points": 30,
    "delta_flag_low": -30,
    "delta_note_high": 20,
}
M9 = {
    "algorithm": "python-random.Random.sample",
    "python_version": "3.12",
    "min_k": 2,
    "rate": {"num": 1, "den": 20},
    "order": "attempt_id_asc",
    "later_batch_rule": "later_bernoulli_initial_rate",
}
GRADING = {"p1": 40, "p2": 60, "rounding": "display_half_up_2"}
RUNNER = {"image_digest": "test", "limits_id": "L-2026.12.22-1", "scorer_commit": "test"}

_ENTRY_KEYS = ("item_id", "version", "immutable_ref", "sha256", "visibility", "x_hash_basis")

GOOD_TICKET = {
    "variant": "標準の貸出期間が 14 日から 21 日に変わる",
    "invariant": "冊数の上限と返却の扱いは変えない",
    "affected": ["R3", "A2"],
    "options": [
        {"title": "期間を設定値にする", "cost": "設定の管理が増える"},
        {"title": "期間を定数で直す", "cost": "次の変更でまた直す"},
        {"title": "会員種別ごとに期間を持つ", "cost": "分岐が増える"},
    ],
    "recommendation": 1,
    "reason": "R3 の期間だけが変わる。期間を設定値にして、冊数の上限には触れない",
    "cost": "設定値の管理が増える",
}

GOOD_PREDICTION = {
    "change_set": ["R3", "A2"],
    "keep_set": ["A8", "A9"],
    "reasons": {"change": "標準期間が変わるので期限の計算が変わる", "keep": "返却と初期状態は変わらない"},
}


class TempDirTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        # fixture には証拠の Git がないので、L3 の p1_trace は既定で「未接続」にしておく。
        # P1-TRACE を確かめるテストは、この上から stub を差し込む（test_machine.P1TraceTest）。
        patcher = mock.patch("n1.grading.machine.p1_trace_provider", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)


def read_json(rel: str):
    return json.loads((MATERIALS / rel).read_text(encoding="utf-8"))


def asset_entries() -> list[dict]:
    assets = read_json("MANIFEST-ASSETS.json")
    return [
        {k: e[k] for k in _ENTRY_KEYS}
        for e in assets["entries"]
        if e["item_id"] in L5_ITEMS or e["item_id"].startswith(L5_PREFIXES)
    ]


def head_commit() -> str:
    proc = subprocess.run(["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def seed_course(conn, *, grading=GRADING, students=("s1", "s2")) -> str:
    """教授 p1・別コースの教授 p9・学生、コース c1、承認済み ExamVersion ev1（カード C2）。"""
    conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('p1','教授','professor','demo')")
    conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('p9','他の教授','professor','demo')")
    conn.execute("INSERT INTO courses(course_id, title, class_size_frozen) VALUES ('c1','C',?)", (len(students),))
    conn.execute("INSERT INTO courses(course_id, title, class_size_frozen) VALUES ('c9','C9',0)")
    conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','p1','professor')")
    conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c9','p9','professor')")
    for sid in students:
        conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES (?,?,'student','demo')", (sid, sid))
        conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1',?,'student')", (sid,))
    body = manifest.build(entries=asset_entries(), rules=RULES, m9=M9, grading=grading, runner=RUNNER)
    manifest.register(conn, exam_version_id="ev1", course_id="c1", manifest=body, selected_card="C2")
    manifest.approve(
        conn, "ev1", "p1",
        resolver=manifest.GitResolver(REPO_ROOT, head_commit()),
        required_items=L5_ITEMS, required_prefixes=L5_PREFIXES,
    )
    return "ev1"


def add_frozen_attempt(conn, attempt_id: str, student_id: str) -> None:
    """FROZEN（revision 2）の Attempt と P1 の snapshot・decision・gate_run。"""
    conn.execute(
        "INSERT INTO attempts(attempt_id, course_id, exam_version_id, student_id, state, revision) VALUES (?,?,?,?,?,?)",
        (attempt_id, "c1", "ev1", student_id, "FROZEN", 2),
    )
    sha = canonical.sha256({"attempt": attempt_id, "phase": "P1"})
    conn.execute(
        "INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, code_sha, student_test_sha, git_ref)"
        " VALUES (?,?,'P1',?,?,?,?)",
        (f"snap-{attempt_id}-p1", attempt_id, sha, sha, sha, "0" * 40),
    )
    conn.execute(
        "INSERT INTO decisions(decision_id, attempt_id, phase, reason, server_time_utc) VALUES (?,?,'P1','r','2026-12-22T00:00:00Z')",
        (new_id("d_"), attempt_id),
    )
    conn.execute(
        "INSERT INTO gate_runs(gate_run_id, attempt_id, snapshot_id, ruleset_version, dictionary_version, result_json)"
        " VALUES (?,?,?,?,?,'{}')",
        (new_id("g_"), attempt_id, f"snap-{attempt_id}-p1", RULES["ruleset_version"], RULES["dictionary_version"]),
    )


def p2_shas(attempt_id: str) -> dict:
    return {
        "spec_sha": canonical.sha256({"attempt": attempt_id, "phase": "P2", "part": "spec"}),
        "code_sha": canonical.sha256({"attempt": attempt_id, "phase": "P2", "part": "code"}),
        "student_test_sha": canonical.sha256({"attempt": attempt_id, "phase": "P2", "part": "test"}),
    }


def release(conn) -> None:
    release_mod.release(conn, "ev1", "p1")


def predict(conn, attempt_id: str, student_id: str) -> None:
    prediction_mod.submit_prediction(
        conn, attempt_id, change_set=GOOD_PREDICTION["change_set"], keep_set=GOOD_PREDICTION["keep_set"],
        reasons=GOOD_PREDICTION["reasons"], actor_id=student_id, request_id=f"pred-{attempt_id}", expected_revision=3,
    )


def to_predicting(conn, attempt_id: str, student_id: str) -> None:
    """REVISING → PREDICTING：P2 snapshot と Quiz 2問・鍵（L3・L4 の代わりの fixture）。"""
    # P2 の凍結の前に変更票を出す（interfaces §9.10。票がないと PREDICTING へ進めない）
    ticket_mod.submit_ticket(conn, attempt_id, student_id, GOOD_TICKET, request_id=f"tk-{attempt_id}",
                             expected_revision=4)
    s = p2_shas(attempt_id)
    p2 = f"snap-{attempt_id}-p2"
    # 正規の凍結を通した答案は P1 snapshot の ID が採番されている。fixture の答案は固定名
    row = conn.execute("SELECT snapshot_id FROM snapshots WHERE attempt_id=? AND phase='P1'", (attempt_id,)).fetchone()
    p1 = row["snapshot_id"] if row else f"snap-{attempt_id}-p1"
    effects = [(
        "INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, code_sha, student_test_sha, parent_snapshot_id, git_ref)"
        " VALUES (?,?,'P2',?,?,?,?,?)",
        (p2, attempt_id, s["spec_sha"], s["code_sha"], s["student_test_sha"], p1, "1" * 40),
    )]
    for slot, kind in ((1, "YES"), (2, "NO")):
        qid = f"quiz-{attempt_id}-{slot}"
        effects.append((
            "INSERT INTO quizzes(quiz_id, attempt_id, p2_snapshot_id, slot, source, template_id, ac_id, problem_json)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (qid, attempt_id, p2, slot, "student_revision", "MUT-C2-A2-01", "A2",
             canonical.dumps({"quiz_id": qid, "slot": slot}).decode("utf-8")),
        ))
        effects.append((
            "INSERT INTO quiz_keys(quiz_id, answer_key_json) VALUES (?,?)",
            (qid, json.dumps(QUIZ_KEYS[slot])),
        ))
    attempts.transition(
        conn, attempt_id, to_state="PREDICTING", expected_revision=4, request_id=f"p2-{attempt_id}",
        body_sha="x", actor_id=student_id, effects=effects,
    )


def to_oral_pending(conn, attempt_id: str, student_id: str) -> None:
    """PREDICTING → ORAL_PENDING：Quiz 2問の回答（fixture）。"""
    effects = [
        (
            "INSERT INTO quiz_answers(answer_id, quiz_id, q1, q2_json, q3_json, q4_text, submitted_at_utc) VALUES (?,?,?,?,?,?,?)",
            (f"ans-{attempt_id}-{slot}", f"quiz-{attempt_id}-{slot}", q1, "[0]", '"O1"', "説明", "2026-12-24T01:00:00Z"),
        )
        for slot, q1 in ((1, "YES"), (2, "NO"))
    ]
    attempts.transition(
        conn, attempt_id, to_state="ORAL_PENDING", expected_revision=5, request_id=f"ans-{attempt_id}",
        body_sha="x", actor_id=student_id, effects=effects,
    )


def setup_oral_pending(conn, attempt_id: str, student_id: str, *, do_release: bool = True) -> None:
    """FROZEN から ORAL_PENDING（revision 6）まで進める。"""
    if do_release:
        release(conn)
    predict(conn, attempt_id, student_id)
    to_predicting(conn, attempt_id, student_id)
    to_oral_pending(conn, attempt_id, student_id)


def oral_body(attempt_id: str, question_id: str = "q1", **over) -> dict:
    s = p2_shas(attempt_id)
    body = {
        "question_id": question_id,
        "clause_id": "C2-A2",
        "question_variant_id": "C2-Q1-v1" if question_id == "q1" else "C2-Q2-v1",
        "target_spec_sha": s["spec_sha"],
        "target_code_sha": s["code_sha"],
        "target_student_test_sha": s["student_test_sha"],
        "parts": {"score": {"num": 5, "den": 2}} if question_id == "q1" else {"result": 5, "basis": {"num": 5, "den": 2}},
        "memo": "変更箇所と理由は言えた",
        "mode": "in_person",
    }
    body.update(over)
    return body


MACHINE_Q = {1: {"q1": 1, "q2": 1, "q3": 0}, 2: {"q1": 1, "q2": 1, "q3": 1}}

# L4 の problem_key の形の鍵。回答（slot 1 は YES・[0]・O1、slot 2 は NO・[0]・O1）を L4 の score_machine で
# 採点すると MACHINE_Q と同じ 0/1 になる（slot 1 の Q3 だけ不正解）。
QUIZ_KEYS = {
    1: {"q1": "YES", "q2": [0], "q3": ["O2"]},
    2: {"q1": "NO", "q2": [0], "q3": ["O1"]},
}


def stub_machine_scorer(conn, quiz_id: str, answer_id: str) -> dict:
    """L4 の Q1–Q3 採点の代わり（接続点のスタブ）。slot ごとに固定の 0/1。"""
    slot = conn.execute("SELECT slot FROM quizzes WHERE quiz_id=?", (quiz_id,)).fetchone()["slot"]
    return MACHINE_Q[slot]


MACHINE_INPUTS = {
    "p1_contract": {"passed": 20, "denominator": 22},
    "p1_trace": {"passed": 9, "denominator": 10},
    "f2p": {"passed": 3, "denominator": 3},
    "p2p": {"passed": 4, "denominator": 5},
    "p1_run_id": None,
    "p2_run_id": None,
}


def stub_machine_inputs(conn, attempt_id: str) -> dict:
    """契約 Run（interfaces §9.6）の代わりのスタブ。"""
    return MACHINE_INPUTS


def add_run(conn, run_id: str, snapshot_id: str, purpose: str, verdicts: dict, *,
            status: str = "ok", runner: str = "podman", attempt_id: str | None = None) -> None:
    """runs・run_cases の行（L2 の contract_run が書く形の fixture）。verdicts は case_id → verdict。

    result_json は L2 の形：code_sha（snapshot の tree）と、ok のときの scoring（分母は索引、
    Run に無いケースは不合格に数える。L2 の service._scoring と同じ数え方）。
    """
    snap = conn.execute("SELECT code_sha FROM snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
    result = {"runner": runner, "code_sha": snap["code_sha"] if snap else None, "scoring": None}
    if status == "infra_error":
        result["infra_reason"] = "worker_timeout"
    else:
        result["scoring"] = _scoring(purpose, verdicts)
    phase = "P1" if snapshot_id.endswith("-p1") else "P2"
    conn.execute(
        "INSERT INTO runs(run_id, exam_version_id, attempt_id, snapshot_id, purpose, phase, status, result_json)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (run_id, "ev1", attempt_id or snapshot_id.split("-")[1], snapshot_id, purpose, phase, status, json.dumps(result)),
    )
    for cid, verdict in verdicts.items():
        conn.execute(
            "INSERT INTO run_cases(run_id, case_id, outcome, verdict, observation_json) VALUES (?,?,?,?,'{}')",
            (run_id, cid, "invalid" if verdict in (None, "invalid") else "ok", verdict),
        )


def _scoring(purpose: str, verdicts: dict, card: str = "c2") -> dict:
    index = case_index()

    def passed(ids) -> int:
        return sum(1 for c in ids if verdicts.get(c) == "pass")

    groups: dict = {}
    if purpose == "p1_contract":
        scored, pre = list(index["p1_contract_scored_ids"]), list(index["p1_precondition_ids"])
    else:
        want = {"f2p": ("F2P",), "p2p": ("P2P",), "p2_contract": ("F2P", "P2P")}[purpose]
        entries = [e for e in index["suites"][card] if e["purpose"] in want]
        scored, pre = [e["case_id"] for e in entries], []
        for e in entries:
            g = groups.setdefault(e["purpose"], {"total": 0, "pass": 0})
            g["total"] += 1
            g["pass"] += passed([e["case_id"]])
    return {"scored_total": len(scored), "scored_pass": passed(scored), "scored_ids": scored,
            "precondition_total": len(pre), "precondition_pass": passed(pre), "precondition_ids": pre,
            "groups": groups}


def case_index() -> dict:
    return read_json("cases/index.v2.json")


def add_day4_rows(conn, attempt_id: str) -> None:
    """FINAL の証拠に要る M9 の行（fixture）。M8 は READY の遷移が書く。抽選の本体は test_m9 で確かめる。"""
    conn.execute(
        "INSERT OR IGNORE INTO m9_batches(batch_id, exam_version_id, cutoff_jst) VALUES ('b1','ev1','2026-12-25T00:00:00+09:00')"
    )
    conn.execute(
        "INSERT INTO m9_classifications(attempt_id, batch_id, category, reason) VALUES (?,'b1','sample_pool','テスト')",
        (attempt_id,),
    )


def state_of(conn, attempt_id: str) -> tuple[str, int]:
    row = conn.execute("SELECT state, revision FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
    return row["state"], row["revision"]
