"""教授の画面（一覧・1人分・Points）が使う読み取りの道具。ルーターは持たない（登録されない）。

値の判定は L5 に任せる。ここは L5 の結果を並べ直すだけで、点の計算や AI の提案の採用はしない。
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from n1.api.ui import _common as common
from n1.contracts import AttemptState, InvalidRequest, N1Error
from n1.grading.m9 import FLAG as M9_FLAG  # 区分の名前（値だけ。呼び出しは差し込み口を通す）
from n1.grading.score import Pending, Q4_PART_LEVELS, display_half_up, score_json
from n1.web import services as svc
from n1.web.strings import t

CHOICES = ("right", "partly", "wrong")
FLAG_STATES = ("ORAL_PENDING", "READY")


def professor_rows(conn, user_id: str, exam_version_id: str | None = None) -> list[dict]:
    sql = ("SELECT a.attempt_id, a.state, a.revision, a.student_id, a.exam_version_id, u.display_name AS name"
           " FROM attempts a JOIN enrollments e ON e.course_id=a.course_id AND e.user_id=? AND e.role='professor'"
           " JOIN users u ON u.user_id=a.student_id")
    args: list[Any] = [user_id]
    if exam_version_id:
        sql += " WHERE a.exam_version_id=?"
        args.append(exam_version_id)
    sql += " ORDER BY a.attempt_id"
    return [dict(r) for r in conn.execute(sql, args)]


def exam_versions_of(conn, user_id: str) -> list[str]:
    return [r["exam_version_id"] for r in conn.execute(
        "SELECT v.exam_version_id FROM exam_versions v JOIN enrollments e ON e.course_id=v.course_id"
        " AND e.user_id=? AND e.role='professor' ORDER BY v.exam_version_id", (user_id,))]


def _num(score: Any) -> Fraction | None:
    if isinstance(score, dict) and not score.get("pending") and "num" in score:
        return Fraction(score["num"], score["den"])
    return None


def _undecided_count(req, conn, attempt_id: str, fallback: int) -> int:
    """「to decide」の件数。1 人分の画面の「Still to decide」と同じ数え方（review_view の missing）にそろえる。

    点の枠だけを数えると、判定していない記述の項目などが漏れて少なく出る。読めないときだけ枠の数に戻す。
    """
    review_view = svc.for_ctx(req.ctx).review.review_view
    if review_view is None:
        return fallback
    try:
        review = review_view(conn, attempt_id, resolver=common.resolver(req),
                             machine_inputs=common.machine_inputs(req), claim_check_mode="off")
    except (N1Error, RuntimeError, ValueError):
        return fallback
    return len(review.get("missing") or [])


def summarize(req, conn, row: dict) -> dict:
    """一覧の 1 行分。FROZEN 以降だけ成績を読み、読めなければ空欄にする。"""
    out = {**row, "before": None, "after": None, "total": None, "flagged": False, "pending_count": 0}
    if AttemptState(row["state"]) not in common.GRADING_STATES:
        return out
    grading = svc.for_ctx(req.ctx).grading
    try:
        state = svc.require(grading.current_grade, t("nc_grade"))(
            conn, row["attempt_id"], resolver=common.resolver(req), machine_inputs=common.machine_inputs(req))
        view = svc.require(grading.grade_view, t("nc_grade"))(state)
    except (N1Error, RuntimeError, ValueError):
        return out
    out["before"], out["after"], out["total"] = view.get("p1"), view.get("p2"), view.get("total")
    out["pending_count"] = _undecided_count(req, conn, row["attempt_id"], len(view.get("pending") or []))
    pending = bool(view.get("pending")) and row["state"] in FLAG_STATES
    try:
        cls = svc.require(grading.classification, t("nc_m9"))(conn, row["attempt_id"])
    except Exception:  # M9 の表がない環境でも一覧は出す
        cls = None
    out["flagged"] = pending or bool(cls and cls.get("category") == M9_FLAG)
    return out


def exam_labels(conn, exam_version_ids: list[str]) -> dict[str, dict]:
    """試験版ごとの、画面に出す題名（コースの題名）と版の番号（同じコースの中で作った順に 1 から）。

    ID は画面に出さない。同じコースの版が 1 つだけでも番号は付ける。
    """
    out: dict[str, dict] = {}
    for exam_version_id in exam_version_ids:
        row = conn.execute(
            "SELECT v.course_id, c.title FROM exam_versions v JOIN courses c ON c.course_id=v.course_id"
            " WHERE v.exam_version_id=?", (exam_version_id,)).fetchone()
        if row is None:
            continue
        ids = [r["exam_version_id"] for r in conn.execute(
            "SELECT exam_version_id FROM exam_versions WHERE course_id=? ORDER BY created_at_utc, exam_version_id",
            (row["course_id"],))]
        number = ids.index(exam_version_id) + 1
        out[exam_version_id] = {"title": row["title"], "number": number,
                                "label": t("prof_exam_label_version", title=row["title"], number=number)}
    return out


SORTS = ("no", "name", "id", "before", "after", "total")


def sort_rows(rows: list[dict], key: str, descending: bool) -> list[dict]:
    def k(r: dict):
        if key == "name":
            return (0, r["name"] or "")
        if key == "id":
            return (0, r["student_id"])
        if key in ("before", "after", "total"):
            n = _num(r[key])
            return (1, Fraction(0)) if n is None else (0, n)
        return (0, r["attempt_id"])

    pending = [r for r in rows if key in ("before", "after", "total") and _num(r[key]) is None]
    rest = [r for r in rows if r not in pending]
    rest.sort(key=k, reverse=descending)
    return rest + pending


PRESENTATION = {"craft": "p2_presentation.craft", "delivery": "p2_presentation.delivery"}


def slide_level(rubric, field: str, choice: str) -> str:
    """Right/Partly/Wrong を、その枠の段階（0・半分・満点）の文字にする。値の扱いは L5 に任せる。"""
    sub = rubric.sub(PRESENTATION[field])
    if sub is None or choice not in CHOICES:
        raise InvalidRequest("invalid presentation choice")
    zero, half, full = sub.levels()
    return str({"wrong": zero, "partly": half, "right": full}[choice])


def slide_current(rubric, professor_inputs: dict, field: str) -> str | None:
    """教授が選んだ判定を、保存された段階（配点で換算する前の値）から読み戻す。

    換算後の点で比べると、配点が 0 のとき全段階が 0 になり、最初の Wrong に化ける。
    """
    sub = rubric.sub(PRESENTATION[field])
    stored = professor_inputs.get(sub.key) if sub is not None else None
    if stored is None:
        return None
    try:
        value = Fraction(stored)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    zero, half, full = sub.levels()
    for choice, level in (("wrong", zero), ("partly", half), ("right", full)):
        if Fraction(level) == value:
            return choice
    return None


def student_grade(req, conn, attempt_id: str) -> dict | None:
    """1 人分：p1・p2・total と、v2 なら項目ごとの点と満点。FROZEN より前は None。"""
    grading = svc.for_ctx(req.ctx).grading
    state = svc.require(grading.current_grade, t("nc_grade"))(
        conn, attempt_id, resolver=common.resolver(req), machine_inputs=common.machine_inputs(req))
    view = svc.require(grading.grade_view, t("nc_grade"))(state)
    rubric = state["rubric"]
    items = []
    if rubric.has_items:
        factors = rubric.factors(state["points"])
        for item in rubric.items:
            earned: Fraction | Pending = Fraction(0)
            maximum = Fraction(0)
            for sub in rubric.subs():
                if sub.item != item:
                    continue
                maximum += sub.points * factors[sub.key]
                value = None
                for slot in state["grade"]["slots"].values():
                    if sub.key in slot["sub"]:
                        value = slot["sub"][sub.key]
                if value is None:
                    value = Pending(f"{sub.key}")
                if isinstance(earned, Pending) or isinstance(value, Pending):
                    earned = earned if isinstance(earned, Pending) else value
                else:
                    earned += value
            items.append({"item": item, "earned": score_json(earned), "max": score_json(maximum)})
    factors = rubric.factors(state["points"]) if rubric.has_items else {}
    return {"view": view, "items": items, "rubric": rubric, "factors": factors, "pending": view.get("pending") or [],
            "state": state}


def input_fields(rubric, professor_inputs: dict) -> list[dict]:
    """1 人分の画面で教授が段階を選ぶ枠（スライドと記述は別の欄で扱う）。段階は rubric の sub から読む。"""
    slide_keys = set(PRESENTATION.values())
    out = []
    for key, levels in rubric.professor_fields().items():
        if key in slide_keys or key not in INPUT_LABELS:
            continue
        current = professor_inputs.get(key)
        out.append({"key": key, "label": INPUT_LABELS[key], "options": level_options(levels),
                    "current": None if current is None else str(current)})
    return out


def level_options(levels) -> list[tuple[str, str]]:
    """段階（Fraction）を、フォームの値（"5/2"）と表示（"2.5"）の組にする。"""
    return [(str(x), display_half_up(x).rstrip("0").rstrip(".")) for x in levels]


Q4_OPTIONS = level_options(Q4_PART_LEVELS)


INPUT_LABELS = {
    "p2_revision.spec_revision": "prof_input_spec_revision",
    "p2_turn_decision": "prof_input_turn_decision",
    "p1_judgment.reason_alternative": "pf_reason_alternative",
    "p1_judgment.cost_responsibility": "pf_cost_responsibility",
}


def quick_check_rows(conn, attempt_id: str, quiz_state: dict) -> list[dict]:
    """Quick check（Quiz）ごとの最新の答えと、Q4 の記録済みの点。L5 の quiz_status の結果を並べるだけ。"""
    rows = []
    for slot in sorted(quiz_state):
        info = quiz_state[slot] or {}
        quiz_id = info.get("quiz_id")
        if not quiz_id:
            continue
        answer = conn.execute(
            "SELECT answer_id, q4_text FROM quiz_answers WHERE quiz_id=? ORDER BY submitted_at_utc DESC, rowid DESC LIMIT 1",
            (quiz_id,)).fetchone()
        if answer is None:
            continue
        rows.append({"slot": slot, "quiz_id": quiz_id, "answer_id": answer["answer_id"], "q4_text": answer["q4_text"],
                     "record": info.get("record")})
    return rows


def m8_evidence(conn, attempt_id: str) -> dict:
    """M8 の隣に出す SHA。学生の P2 の3つの SHA と、Quiz の問題元版（原版の Run が実行したコード）の SHA。

    読むだけで、記録がなければ None（0 や空欄で埋めない）。
    """
    import json

    p2 = conn.execute("SELECT spec_sha, code_sha, student_test_sha FROM snapshots WHERE attempt_id=? AND phase='P2'",
                      (attempt_id,)).fetchone()
    run = conn.execute(
        "SELECT r.result_json FROM quizzes q JOIN runs r ON r.run_id=q.original_run_id"
        " WHERE q.attempt_id=? AND q.superseded_by IS NULL ORDER BY q.slot LIMIT 1", (attempt_id,)).fetchone()
    original = None
    if run is not None:
        try:
            shas = json.loads(run["result_json"]).get("code_sha256")
        except (ValueError, AttributeError):
            shas = None
        if isinstance(shas, dict) and shas:
            original = sorted((str(name), str(sha)) for name, sha in shas.items())
    return {"p2": None if p2 is None else dict(p2), "original": original}


def rubric_of_current_request(att):
    """今のリクエストの試験の rubric。読めなければ None（v1 として扱う）。旧画面のフォームが使う。"""
    req = common._CURRENT_REQUEST.get()
    if req is None:
        return None
    try:
        from n1.api.deps import open_db
        from n1.core.manifest import get_exam_version

        load = svc.for_ctx(req.ctx).review.load_rubric
        if load is None:
            return None
        with open_db(req) as conn:
            return load(get_exam_version(conn, att.exam_version_id).manifest, common.resolver(req))
    except Exception:  # 画面は v1 の形で出す
        return None
