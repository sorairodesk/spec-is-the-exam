"""L4 のテスト用の共通部品。

- 教材は materials/ の JSON だけを読む（学生コード・参照実装は import も exec もしない）。
- ExamVersion は MANIFEST-ASSETS.json の entry（カード・台帳・変異テンプレート・Q3 の選択肢）で登録し、
  L1 の manifest.approve（GitResolver で HEAD に固定）で承認する。
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from n1.change.materials import REPO_ROOT
from n1.core import canonical, manifest
from n1.core.db import new_id

MATERIALS = REPO_ROOT / "materials"

L4_ITEMS = (
    "cards/C1.json",
    "cards/C2.json",
    "cards/C6.json",
    "ledger/teacher-ledger.json",
    "mutation/q3-pool.json",
)
L4_PREFIXES = ("mutation/templates/",)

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
    "later_batch_rule": "P2-7 で確定",
}
GRADING = {"p1": 40, "p2": 60, "rounding": "display_half_up_2"}
RUNNER = {"image_digest": "test", "limits_id": "L-2026.12.22-1", "scorer_commit": "test"}

_ENTRY_KEYS = ("item_id", "version", "immutable_ref", "sha256", "visibility", "x_hash_basis")


class TempDirTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)


def read_json(rel: str):
    return json.loads((MATERIALS / rel).read_text(encoding="utf-8"))


def asset_entries() -> list[dict]:
    """MANIFEST-ASSETS.json から L4 が使う entry を取り出す（manifest の entry の形に絞る）。"""
    assets = read_json("MANIFEST-ASSETS.json")
    out = []
    for e in assets["entries"]:
        item = e["item_id"]
        if item in L4_ITEMS or item.startswith(L4_PREFIXES):
            out.append({k: e[k] for k in _ENTRY_KEYS})
    return out


def l4_manifest() -> dict:
    return manifest.build(entries=asset_entries(), rules=RULES, m9=M9, grading=GRADING, runner=RUNNER)


def head_commit() -> str:
    proc = subprocess.run(["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def seed_course(conn, *, card: str = "C2", approve: bool = True, students=("s1", "s2")) -> str:
    """教授 p1・別コースの教授 p9・学生、コース c1、ExamVersion ev1 を作り、ev1 を返す。"""
    conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('p1','教授','professor','demo')")
    conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('p9','他の教授','professor','demo')")
    conn.execute("INSERT INTO courses(course_id, title, class_size_frozen) VALUES ('c1','C',?)", (len(students),))
    conn.execute("INSERT INTO courses(course_id, title, class_size_frozen) VALUES ('c9','C9',0)")
    conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','p1','professor')")
    conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c9','p9','professor')")
    for sid in students:
        conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES (?,?,'student','demo')", (sid, sid))
        conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1',?,'student')", (sid,))
    manifest.register(conn, exam_version_id="ev1", course_id="c1", manifest=l4_manifest(), selected_card=card)
    if approve:
        manifest.approve(
            conn,
            "ev1",
            "p1",
            resolver=manifest.GitResolver(REPO_ROOT, head_commit()),
            required_items=L4_ITEMS,
            required_prefixes=L4_PREFIXES,
        )
    return "ev1"


def add_attempt(conn, attempt_id: str, student_id: str, *, state: str = "FROZEN", exam_version_id: str = "ev1") -> None:
    """Attempt を作る。FROZEN 以降なら P1 の snapshot・decision・gate_run も入れる。"""
    revision = {"DRAFT": 0, "AUTHORING": 1, "FROZEN": 2}.get(state, 2)
    conn.execute(
        "INSERT INTO attempts(attempt_id, course_id, exam_version_id, student_id, state, revision) VALUES (?,?,?,?,?,?)",
        (attempt_id, "c1", exam_version_id, student_id, state, revision),
    )
    if state in ("DRAFT", "AUTHORING"):
        return
    snap = f"snap-{attempt_id}-p1"
    sha = canonical.sha256({"attempt": attempt_id})
    conn.execute(
        "INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, code_sha, student_test_sha, git_ref)"
        " VALUES (?,?,'P1',?,?,?,?)",
        (snap, attempt_id, sha, sha, sha, "0" * 40),
    )
    conn.execute(
        "INSERT INTO decisions(decision_id, attempt_id, phase, reason, server_time_utc) VALUES (?,?,'P1','r','2026-12-22T00:00:00Z')",
        (new_id("d_"), attempt_id),
    )
    conn.execute(
        "INSERT INTO gate_runs(gate_run_id, attempt_id, snapshot_id, ruleset_version, dictionary_version, result_json)"
        " VALUES (?,?,?,?,?,'{}')",
        (new_id("g_"), attempt_id, snap, RULES["ruleset_version"], RULES["dictionary_version"]),
    )


def state_of(conn, attempt_id: str) -> tuple[str, int]:
    row = conn.execute("SELECT state, revision FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
    return row["state"], row["revision"]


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
