"""WSGI アプリの土台（interfaces.md §8 v1.1、§9.1 v1.2）。

make_app(config) -> WSGI callable。ROUTERS のうち存在するモジュールの `router` だけを読み込む。
初稿保存（DRAFT -> AUTHORING）と Attempt 参照、合成デモのログイン（/demo/login は毎回新しいコースを作り、
L0 の固定 commit の資産で承認した ExamVersion を使う。n1.api.demo）と
ロール切り替え（/demo/switch は自分の合成コースの中だけ）をここに置く。デモを無効にした配備では両方 404。
"""

from __future__ import annotations

import datetime
import importlib
import logging
from typing import Any, Callable

from n1.api import deps
from n1.api.auth_google import router as google_router
from n1.api.demo import DemoMaterials
from n1.api.deps import AppContext, Config, ROUTERS, mutation_headers, open_db, require_user
from n1.api.errors import error_response
from n1.api.router import Request, Response, Router, parse_cookies, parse_query
from n1.contracts import (
    SPEC_SCHEMA,
    Attempt,
    AttemptState,
    Forbidden,
    InvalidRequest,
    NotFound,
    RevisionConflict,
    StateConflict,
)
from n1.core import attempts, canonical, evidence, manifest
from n1.core.db import new_id
from n1.core.evidence import EvidenceError

log = logging.getLogger(__name__)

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


def _in_transaction(conn, work: Callable[[], Any]) -> Any:
    conn.execute("BEGIN IMMEDIATE")
    try:
        result = work()
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return result


def _create_demo_course(conn, demo: DemoMaterials) -> str:
    """合成のコース・教授・学生・承認済みの ExamVersion・Attempt を作る。訪問者ごとに別コース。

    ExamVersion は L0 の固定 commit の資産一式で登録し、そのコースのデモ教授が正規の
    manifest.approve（資産の実体とハッシュの検証、path: から git: への固定）で承認する。
    approve は自分の取引で動くため、登録・承認・Attempt の作成は 3 つの取引に分かれる。
    承認に失敗すると Attempt のないコースが残るが、そのコースへのログインは発行しない。
    """
    course_id = new_id("c_")
    exam_version_id = new_id("ev_")

    def register() -> tuple[str, str]:
        conn.execute("INSERT INTO courses(course_id, title, class_size_frozen) VALUES (?,?,?)", (course_id, "Demo course (synthetic data)", 1))
        professor = _new_user(conn, "professor", "Demo Professor")
        student = _new_user(conn, "student", "Demo Student")
        conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES (?,?, 'professor')", (course_id, professor))
        conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES (?,?, 'student')", (course_id, student))
        manifest.register(
            conn,
            exam_version_id=exam_version_id,
            course_id=course_id,
            manifest=demo.manifest,
            selected_card=demo.selected_card,
        )
        return professor, student

    professor, student = _in_transaction(conn, register)
    manifest.approve(conn, exam_version_id, professor, resolver=demo.resolver)
    _in_transaction(conn, lambda: _new_attempt(conn, course_id, exam_version_id, student))
    return course_id


def _require_demo(req: Request) -> DemoMaterials:
    if req.ctx.demo is None:
        raise NotFound("この配備では合成デモを無効にしている")
    return req.ctx.demo


def _demo_identity(conn, course_id: str, role: str) -> dict:
    """合成コースの中の、指定ロールの利用者の情報。"""
    row = conn.execute(
        "SELECT u.user_id FROM enrollments e JOIN users u ON u.user_id=e.user_id"
        " WHERE e.course_id=? AND e.role=? AND u.auth_kind='demo' AND u.role=?",
        (course_id, role, role),
    ).fetchall()
    if len(row) != 1:
        raise NotFound("合成コースに切り替え先の利用者がいない")
    user_id = row[0]["user_id"]
    attempt_ids = [r["attempt_id"] for r in conn.execute("SELECT attempt_id FROM attempts WHERE course_id=? ORDER BY attempt_id", (course_id,))]
    info = {"user_id": user_id, "role": role, "course_id": course_id, "attempt_ids": attempt_ids}
    if role == "student":
        info["attempt_id"] = attempt_ids[0]
    return info


def _demo_role(req: Request) -> str:
    role = req.query_one("role")
    if role not in ("student", "professor"):
        raise InvalidRequest("role は student か professor")
    return role


@core.get("/demo/login")
def demo_login(req: Request) -> Response:
    """新しい合成コースを作り、指定ロールでログインする。既存コースへ入る経路はない（interfaces §9.1）。"""
    demo = _require_demo(req)
    role = _demo_role(req)
    with open_db(req) as conn:
        info = _demo_identity(conn, _create_demo_course(conn, demo), role)
    return Response.json(info, headers=[deps.session_cookie_header(req.ctx, info["user_id"])])


@core.get("/demo/switch")
def demo_switch(req: Request) -> Response:
    """ログイン済みの合成利用者が、自分の合成コースの中でだけロールを切り替える（interfaces §9.1）。

    切り替え先は、今の利用者が所属する合成コース（デモの利用者は作られたコースにだけ所属する）の
    同じコースの利用者に限る。コース ID などを受け取らないので、ほかの訪問者のコースへは入れない。
    """
    _require_demo(req)
    role = _demo_role(req)
    with open_db(req) as conn:
        user = require_user(req, conn)
        row = conn.execute("SELECT auth_kind FROM users WHERE user_id=?", (user.user_id,)).fetchone()
        if row is None or row["auth_kind"] != "demo":
            raise Forbidden("ロールの切り替えは合成デモの利用者だけ")
        courses = conn.execute("SELECT course_id FROM enrollments WHERE user_id=?", (user.user_id,)).fetchall()
        if len(courses) != 1:
            raise Forbidden("合成コースが 1 つに定まらない")
        info = _demo_identity(conn, courses[0]["course_id"], role)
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
        _restore_refs(conn, req.ctx.evidence, att.attempt_id)
        return Response.json(_attempt_view(conn, att), headers=[("ETag", f'"{att.revision}"')])


def _restore_refs(conn, store, attempt_id: str) -> None:
    """DB の確定後に張れなかった ref を、DB の記録から張り直す。失敗しても読み出しは止めない。"""
    try:
        evidence.restore_refs(conn, store, attempt_id)
    except EvidenceError:
        log.exception("ref の張り直しに失敗: attempt=%s", attempt_id)


SPEC_FIELDS = ("purpose", "io", "classes", "acceptance", "tradeoffs")


def _check_draft(doc: Any) -> None:
    """初稿は fields の 5 欄のうち少なくとも 1 欄に空白以外の文字が要る（設計 §3.2・M2）。粗い初稿は許容。"""
    if not isinstance(doc, dict):
        raise InvalidRequest("初稿は JSON オブジェクト")
    if "schema" in doc and doc["schema"] != SPEC_SCHEMA:
        raise InvalidRequest(f"schema は {SPEC_SCHEMA}")
    fields = doc.get("fields")
    if not isinstance(fields, dict):
        raise InvalidRequest("fields（5 欄のオブジェクト）が必要")
    for key in SPEC_FIELDS:
        if key in fields and not isinstance(fields[key], str):
            raise InvalidRequest(f"fields.{key} は文字列")
    if not any(fields.get(key, "").strip() for key in SPEC_FIELDS):
        raise InvalidRequest("fields の 5 欄（purpose/io/classes/acceptance/tradeoffs）のどれかに本文が要る")


@core.post("/attempts/{attempt_id}/draft")
def save_draft(req: Request) -> Response:
    """本人の空でない初稿 JSON を Git に保存し、DRAFT -> AUTHORING。同じ SHA を返す。

    順序：Git のオブジェクト（blob・tree・commit）→ SQLite の取引で状態と snapshot を確定 → ref を張る。
    応答は取引の中で保存したものを返す（同時の再送でも、両方に同じ snapshot_id を返す）。
    """
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = attempts.get_attempt(conn, req.path_params["attempt_id"])
        if att.student_id != user.user_id:
            raise Forbidden("本人だけが初稿を保存できる")
        request_id, revision = mutation_headers(req)
        doc = req.json()
        _check_draft(doc)
        try:
            body_sha = canonical.sha256(doc)
            spec_bytes = canonical.dumps(doc)
        except (ValueError, TypeError) as exc:
            raise InvalidRequest(str(exc)) from exc

        store = req.ctx.evidence
        operation = attempts.operation_name(AttemptState.AUTHORING)
        replay = attempts.find_replay(conn, att.attempt_id, request_id, body_sha, actor_id=user.user_id, operation=operation)
        if replay is not None:
            _restore_refs(conn, store, att.attempt_id)
            return _draft_response(replay["response"], replayed=True)
        if att.revision != revision:
            raise RevisionConflict(f"revision が一致しない（現在 {att.revision}）")
        if att.state != AttemptState.DRAFT:
            raise StateConflict(f"初稿を保存できる状態ではない（{att.state.value}）")

        tree = store.put_tree({"spec.json": spec_bytes})
        commit = store.make_commit(tree, None, f"draft {att.attempt_id}")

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
        # 取引で確定した応答を読み直す。同時の再送で transition が再送扱いにした場合も、
        # 先に確定した要求の snapshot_id・commit が返る。
        stored = attempts.find_replay(conn, att.attempt_id, request_id, body_sha, actor_id=user.user_id, operation=operation)
        final = stored["response"]
        try:
            store.publish_ref(att.attempt_id, "DRAFT0", final["git_commit"])
        except EvidenceError:
            # DB が正本。ref は読み出し・再送のときに restore_refs が張り直す。
            log.exception("DB の確定後に ref を張れなかった: attempt=%s", att.attempt_id)
        return _draft_response(final, replayed=final["snapshot_id"] != snapshot_id)


def _draft_response(body: dict, *, replayed: bool) -> Response:
    headers = [("ETag", f'"{body["revision"]}"')]
    if replayed:
        headers.append(("Idempotent-Replay", "true"))
    return Response.json(body, headers=headers)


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
        # Google ログインの経路は ROUTERS（層ごとの公開済みの一覧）に足さず、土台が直接持つ。設定がなければ 404。
        self.routers = [core, google_router, *load_routers(config.routers)]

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
