"""rubric v2 のテスト用部品。

L0 の `materials/staff/rubric-internal-v2.json` と同じ形（items の default_points、sub の key）の rubric と、
記述の提案の再生データをメモリに持ち、MaterialsResolver の前に差し込む。教材の実ファイルは変えない。
"""

from __future__ import annotations

import json

from n1.change.materials import MaterialsResolver, REPO_ROOT
from n1.core import manifest
from n1.core.manifest import asset_sha256

from l5_helpers import GRADING, M9, RULES, RUNNER, asset_entries

V2_REF = "test:rubric-v2"
PROPOSAL_REF = "test:proposal-"

_ITEMS = (
    ("behavior", 20, ("p1_contract", "p2_revision.f2p", "p2_revision.p2p")),
    ("spec", 15, ("p1_trace", "p2_revision.spec_revision")),
    ("written", 20, ("p1_judgment.stack_rationale", "p1_judgment.design_intent")),
    ("change", 15, ("p2_predict.change_set", "p2_predict.keep_set", "p2_turn_decision")),
    ("quick_check", 10, ("p2_mutation.quiz_slot_1", "p2_mutation.quiz_slot_2")),
    ("slides", 10, ("p2_presentation.craft", "p2_presentation.delivery")),
    ("oral", 10, ("p2_oral.q1", "p2_oral.q2")),
)


def _sub(item: str, key: str, points: int) -> dict:
    return {"id": key.split(".")[-1], "key": key, "points": points, "item": item}


def v2_doc() -> dict:
    slots = [
        ("P1-CONTRACT", "p1", "behavior", [("p1_contract", 10)]),
        ("P1-TRACE", "p1", "spec", [("p1_trace", 10)]),
        ("P1-JUDGMENT", "p1", "written", [("p1_judgment.stack_rationale", 10), ("p1_judgment.design_intent", 10)]),
        ("P2-PREDICT", "p2", "change", [("p2_predict.change_set", 5), ("p2_predict.keep_set", 5)]),
        ("P2-REVISION", "p2", "behavior+spec", [("p2_revision.f2p", 5), ("p2_revision.p2p", 5), ("p2_revision.spec_revision", 5)]),
        ("P2-MUTATION", "p2", "quick_check", [("p2_mutation.quiz_slot_1", 5), ("p2_mutation.quiz_slot_2", 5)]),
        ("P2-TURN-DECISION", "p2", "change", [("p2_turn_decision", 5)]),
        ("P2-PRESENTATION", "p2", "slides", [("p2_presentation.craft", 5), ("p2_presentation.delivery", 5)]),
        ("P2-ORAL", "p2", "oral", [("p2_oral.q1", 5), ("p2_oral.q2", 5)]),
    ]
    item_of = {key: name for name, _, keys in _ITEMS for key in keys}
    return {
        "rubric_schema": "n1.rubric/v2",
        "rubric_version": "3",
        "items": [{"id": name, "default_points": pts, "subs": list(keys)} for name, pts, keys in _ITEMS],
        "slots": [
            {"slot_id": sid, "part": part, "item": item,
             "sub": [_sub(item_of[key], key, pts) for key, pts in subs]}
            for sid, part, item, subs in slots
        ],
    }


class TestResolver:
    """test: の参照はメモリから、それ以外は教材の MaterialsResolver から読む。"""

    def __init__(self):
        self.inner = MaterialsResolver(REPO_ROOT)
        self.blobs: dict[str, bytes] = {}

    def add(self, ref: str, obj) -> dict:
        data = json.dumps(obj, sort_keys=True).encode("utf-8")
        self.blobs[ref] = data
        return {"immutable_ref": ref, "sha256": asset_sha256(data, "canonical_json"), "x_hash_basis": "canonical_json",
                "version": "1", "visibility": "staff"}

    def __call__(self, ref: str):
        if ref in self.blobs:
            return self.blobs[ref]
        return self.inner(ref)


def register_v2(conn, resolver: TestResolver, *, exam_version_id: str = "ev1", course_id: str = "c1",
                proposals: list[dict] | None = None, with_v2: bool = True) -> dict:
    """未承認の ExamVersion を登録する（承認はしない。テスト用の資産は固定できないため）。"""
    entries = list(asset_entries())
    if with_v2:
        entries.append({"item_id": "staff/rubric-internal-v2.json", **resolver.add(V2_REF, v2_doc())})
        for i, p in enumerate(proposals or []):
            entries.append({"item_id": f"grading/proposals/p{i}.json", **resolver.add(f"{PROPOSAL_REF}{i}", p)})
    body = manifest.build(entries=entries, rules=RULES, m9=M9, grading=GRADING, runner=RUNNER)
    manifest.register(conn, exam_version_id=exam_version_id, course_id=course_id, manifest=body, selected_card="C2")
    return body


def seed_users(conn, students=("s1", "s2")) -> None:
    conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('p1','教授','professor','demo')")
    conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('p9','他の教授','professor','demo')")
    conn.execute("INSERT INTO courses(course_id, title, class_size_frozen) VALUES ('c1','C',?)", (len(students),))
    conn.execute("INSERT INTO courses(course_id, title, class_size_frozen) VALUES ('c9','C9',0)")
    conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','p1','professor')")
    conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c9','p9','professor')")
    for sid in students:
        conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES (?,?,'student','demo')", (sid, sid))
        conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1',?,'student')", (sid,))


def add_attempt(conn, attempt_id: str, student_id: str, state: str, revision: int = 1) -> None:
    conn.execute(
        "INSERT INTO attempts(attempt_id, course_id, exam_version_id, student_id, state, revision) VALUES (?,?,?,?,?,?)",
        (attempt_id, "c1", "ev1", student_id, state, revision),
    )


def text_sha(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def proposal(item_id: str, text: str, suggestion: str) -> dict:
    return {"schema": "n1.proposal/v1", "item_id": item_id, "answer_sha256": text_sha(text), "suggestion": suggestion,
            "rationale": "r", "correct_example": "c", "wrong_example": "w", "generated_by": "test"}
