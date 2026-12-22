"""WSGI アプリの土台（interfaces.md §8 v1.1）。

make_app(config) -> WSGI callable。ROUTERS のうち存在するモジュールの `router` だけを読み込む。
初稿保存（DRAFT -> AUTHORING）と Attempt 参照、合成デモログインをここに置く。
"""

from __future__ import annotations

import contextlib
import datetime
import importlib
from typing import Any, Callable

from n1.api import deps
from n1.api.deps import AppContext, Config, ROUTERS, mutation_headers, open_db, require_user
from n1.api.errors import error_response
from n1.api.router import Request, Response, Router, parse_cookies, parse_query
from n1.contracts import (
    Attempt,
    AttemptState,
    Forbidden,
    InvalidRequest,
    NotFound,
    RevisionConflict,
    StateConflict,
)
from n1.core import attempts, canonical, manifest
from n1.core.db import new_id, utc_now
from n1.core.evidence import RefExists

__all__ = ["ROUTERS", "Config", "make_app"]

core = Router()


# ---------------------------------------------------------------- 基本

@core.get("/healthz")
def healthz(req: Request) -> Response:
    return Response.json({"ok": True})


@core.get("/me")
def me(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        return Response.json({"user_id": user.user_id, "role": user.role, "display_name": user.display_name})


# ---------------------------------------------------------------- 合成デモログイン

_DEMO_MANIFEST_ARGS = dict(
    entries=[],
    rules={
        "ruleset_version": "F-2026.12.22-1",
        "dictionary_version": "D-2026.12.22-1",
        "m8_format_rule_ids": [],
        "m8_threshold_points": 30,
        "delta_flag_low": -30,
        "delta_note_high": 20,
    },
    m9={
        "algorithm": "python-random.Random.sample",
        "python_version": "3.12",
        "min_k": 2,
        "rate": {"num": 1, "den": 20},
        "order": "attempt_id_asc",
        "later_batch_rule": "P2-7 で確定",
    },
    grading={"p1": 40, "p2": 60, "rounding": "display_half_up_2"},
    runner={"image_digest": "synthetic-demo", "limits_id": "L-2026.12.22-1", "scorer_commit": "synthetic-demo"},
)


def _new_user(conn, role: str, name: str) -> str:
    uid = new_id("u_")
    conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES (?,?,?, 'demo')", (uid, name, role))
    return uid


def _new_attempt(conn, course_id: str, exam_version_id: str, student_id: str) -> str:
    attempt_id = new_id("a_")
    deadline = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute(
        "INSERT INTO attempts(attempt_id, course_id, exam_version_id, student_id, state, revision, deadline_utc)"
        " VALUES (?,?,?,?, 'DRAFT', 0, ?)",
        (attempt_id, course_id, exam_version_id, student_id, deadline),
    )
    return attempt_id


def _demo_login(conn, role: str, join_course: str | None) -> dict:
    """合成の学生・教授・コース・ExamVersion・Attempt を作る。訪問者ごとに別コース。"""
    if join_course is None:
        course_id = new_id("c_")
        professor = _new_user(conn, "professor", "合成教授") if role != "professor" else None
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("INSERT INTO courses(course_id, title, class_size_frozen) VALUES (?,?,?)", (course_id, "合成デモコース", 1))
            if professor is None:
                professor = _new_user(conn, "professor", "デモ教授")
            conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES (?,?, 'professor')", (course_id, professor))
            exam_version_id = new_id("ev_")
            manifest.register(
                conn,
                exam_version_id=exam_version_id,
                course_id=course_id,
                manifest=manifest.build(**_DEMO_MANIFEST_ARGS),
                selected_card="C2",
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        manifest.approve(conn, exam_version_id, professor)
    else:
        row = conn.execute(
            "SELECT exam_version_id FROM exam_versions WHERE course_id=? AND approved_by IS NOT NULL", (join_course,)
        ).fetchone()
        if row is None:
            raise NotFound("参加できるデモコースがない")
        course_id, exam_version_id = join_course, row["exam_version_id"]

    conn.execute("BEGIN IMMEDIATE")
    try:
        if role == "student":
            user_id = _new_user(conn, "student", "デモ学生")
            conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES (?,?, 'student')", (course_id, user_id))
            attempt_ids = [_new_attempt(conn, course_id, exam_version_id, user_id)]
        else:
            if join_course is None:
                user_id = professor
            else:
                user_id = _new_user(conn, "professor", "デモ教授")
                conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES (?,?, 'professor')", (course_id, user_id))
            attempt_ids = []
            if join_course is None:
                # 教授が読める Attempt が最初からあるよう、合成の学生を 1 人置く
                synthetic = _new_user(conn, "student", "合成学生")
                conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES (?,?, 'student')", (course_id, synthetic))
                attempt_ids = [_new_attempt(conn, course_id, exam_version_id, synthetic)]
            else:
                attempt_ids = [r["attempt_id"] for r in conn.execute("SELECT attempt_id FROM attempts WHERE course_id=? ORDER BY attempt_id", (course_id,))]
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return {"user_id": user_id, "role": role, "course_id": course_id, "attempt_ids": attempt_ids}


@core.get("/demo/login")
def demo_login(req: Request) -> Response:
    role = req.query_one("role")
    if role not in ("student", "professor"):
        raise InvalidRequest("role は student か professor")
    join = req.query_one("course")
    with open_db(req) as conn:
        info = _demo_login(conn, role, join)
    if role == "student":
        info["attempt_id"] = info["attempt_ids"][0]
    return Response.json(info, headers=[deps.session_cookie_header(req.ctx, info["user_id"])])


# ---------------------------------------------------------------- Attempt

def _attempt_view(conn, att: Attempt) -> dict:
    snaps = conn.execute(
        "SELECT snapshot_id, phase, spec_sha, code_sha, student_test_sha, parent_snapshot_id, created_at_utc"
        " FROM snapshots WHERE attempt_id=? ORDER BY created_at_utc, phase",
        (att.attempt_id,),
    ).fetchall()
    return {"attempt": attempts.attempt_to_dict(att), "snapshots": [dict(r) for r in snaps]}


@core.get("/attempts")
def list_attempts(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        if user.role == "student":
            rows = conn.execute("SELECT attempt_id FROM attempts WHERE student_id=? ORDER BY attempt_id", (user.user_id,)).fetchall()
        else:
            rows = conn.execute(
                "SELECT a.attempt_id FROM attempts a JOIN enrollments e ON e.course_id=a.course_id"
                " WHERE e.user_id=? AND e.role='professor' ORDER BY a.attempt_id",
                (user.user_id,),
            ).fetchall()
        return Response.json({"attempt_ids": [r["attempt_id"] for r in rows]})


@core.get("/attempts/{attempt_id}")
def get_attempt(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = attempts.get_attempt(conn, req.path_params["attempt_id"])
        if not attempts.can_read(conn, att, user.user_id):
            raise Forbidden("この Attempt を読む権限がない")
        return Response.json(_attempt_view(conn, att), headers=[("ETag", f'"{att.revision}"')])


def _has_content(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, dict):
        return any(_has_content(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_content(v) for v in value)
    return isinstance(value, (int, bool)) and not isinstance(value, bool)


@core.post("/attempts/{attempt_id}/draft")
def save_draft(req: Request) -> Response:
    """本人の空でない初稿 JSON を Git に保存し、DRAFT -> AUTHORING。同じ SHA を返す。"""
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = attempts.get_attempt(conn, req.path_params["attempt_id"])
        if att.student_id != user.user_id:
            raise Forbidden("本人だけが初稿を保存できる")
        request_id, revision = mutation_headers(req)
        doc = req.json()
        if not isinstance(doc, dict) or not _has_content(doc):
            raise InvalidRequest("空でない初稿の JSON オブジェクトが必要")
        try:
            body_sha = canonical.sha256(doc)
            spec_bytes = canonical.dumps(doc)
        except (ValueError, TypeError) as exc:
            raise InvalidRequest(str(exc)) from exc

        replay = attempts.find_replay(conn, att.attempt_id, request_id, body_sha)
        if replay is not None:
            return Response.json(replay["response"], headers=[("Idempotent-Replay", "true")])
        if att.revision != revision:
            raise RevisionConflict(f"revision が一致しない（現在 {att.revision}）")
        if att.state != AttemptState.DRAFT:
            raise StateConflict(f"初稿を保存できる状態ではない（{att.state.value}）")

        store = req.ctx.evidence
        tree = store.put_tree({"spec.json": spec_bytes})
        try:
            commit = store.commit(att.attempt_id, tree, None, f"draft {att.attempt_id}", phase="DRAFT0")
        except RefExists as exc:
            raise StateConflict("この Attempt の初稿の証拠は別の内容で既に固定されている") from exc

        snapshot_id = new_id("s_")
        response = {
            "attempt_id": att.attempt_id,
            "state": AttemptState.AUTHORING.value,
            "revision": revision + 1,
            "snapshot_id": snapshot_id,
            "spec_sha": body_sha,
            "git_commit": commit,
        }
        effects = [
            (
                "INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, git_ref) VALUES (?,?,?,?,?)",
                (snapshot_id, att.attempt_id, "DRAFT0", body_sha, commit),
            )
        ]
        attempts.transition(
            conn,
            att.attempt_id,
            to_state=AttemptState.AUTHORING,
            expected_revision=revision,
            request_id=request_id,
            body_sha=body_sha,
            actor_id=user.user_id,
            effects=effects,
            response=response,
        )
        return Response.json(response, headers=[("ETag", f'"{revision + 1}"')])


# ---------------------------------------------------------------- アプリ本体

def load_routers(names: list[str]) -> list[Router]:
    """存在するモジュールだけ読み込む。モジュール内部の import 失敗は隠さない。"""
    routers = []
    for name in names:
        try:
            module = importlib.import_module(name)
        except ModuleNotFoundError as exc:
            if exc.name == name:
                continue
            raise
        router = getattr(module, "router", None)
        if isinstance(router, Router):
            routers.append(router)
    return routers


class App:
    def __init__(self, config: Config):
        self.ctx = AppContext(config)
        self.routers = [core, *load_routers(config.routers)]

    def handle(self, req: Request) -> Response:
        allowed: set[str] = set()
        for router in self.routers:
            found = router.resolve(req.method, req.path)
            if found is None:
                continue
            if found[0] == "method":
                allowed |= found[1]
                continue
            handler, params = found
            req.path_params = params
            return handler(req)
        if allowed:
            return Response.json({"error": {"code": "method_not_allowed", "message": "許可されないメソッド"}}, 405, [("Allow", ", ".join(sorted(allowed)))])
        return Response.json({"error": {"code": "not_found", "message": "見つからない"}}, 404)

    def __call__(self, environ: dict, start_response: Callable) -> list[bytes]:
        try:
            req = self._request(environ)
            response = self.handle(req)
        except BaseException as exc:  # noqa: BLE001 - 境界で必ず応答にする
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            response = error_response(exc)
        headers = [
            ("Content-Type", response.content_type),
            ("Content-Length", str(len(response.body))),
            ("Cache-Control", "no-store"),
            ("X-Content-Type-Options", "nosniff"),
            *response.headers,
        ]
        start_response(response.status_line(), headers)
        return [response.body]

    def _request(self, environ: dict) -> Request:
        try:
            length = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError as exc:
            raise InvalidRequest("Content-Length が不正") from exc
        if length < 0 or length > self.ctx.config.max_body_bytes:
            raise InvalidRequest("本文が大きすぎる")
        body = environ["wsgi.input"].read(length) if length else b""
        headers = {}
        for key, value in environ.items():
            if key.startswith("HTTP_"):
                headers[key[5:].replace("_", "-").lower()] = value
        if environ.get("CONTENT_TYPE"):
            headers["content-type"] = environ["CONTENT_TYPE"]
        return Request(
            method=environ.get("REQUEST_METHOD", "GET").upper(),
            path=environ.get("PATH_INFO", "/") or "/",
            query=parse_query(environ.get("QUERY_STRING", "")),
            headers=headers,
            cookies=parse_cookies(headers.get("cookie")),
            body=body,
            ctx=self.ctx,
        )


def make_app(config: Config) -> App:
    return App(config)
