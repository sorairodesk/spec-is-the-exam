"""L6 最小 UI のルーター（設計 §3.2 の画面と状態表、§4 M7 の表示。interfaces §8・§9.1）。

サーバー側で HTML とフォームを描く。JavaScript と外部 CDN は使わない。
- 状態を変える操作は L1・L3・L4 の処理を呼ぶだけにし、状態機械・冪等・版の検査を UI で作り直さない。
  初稿保存とデモのログイン・切り替えは L1 の `n1.api.app` のハンドラーをそのまま呼ぶ。
- フォームには、描いた時点の revision（If-Match に当たる）と、描くたびに新しい request_id
  （X-Request-Id に当たる）を隠し欄で持たせる。同じフォームの二重送信は冪等の再送になる。
- L3・L4 の service は `n1.web.services` の差し込み口を通す。未接続なら「未接続」と表示し、POST は 503。
- 例外（401/403/404/409/422/503）は HTML のエラー画面にする。
- 学生向けの HTML には、未公開カード・期待値・鍵・職員用資産（マニフェストの visibility: staff）を出さない。
  マニフェストの中身はこの UI では学生にも教授にも出さない（規則版・辞書版だけ使う）。
"""

from __future__ import annotations

import dataclasses
import json
import secrets
from functools import wraps
from typing import Any, Callable
from urllib.parse import parse_qs

from n1.api import app as core_app
from n1.api import deps
from n1.api.deps import current_user, open_db, require_user
from n1.api.render import Raw, join_raw
from n1.api.router import Request, Response, Router
from n1.contracts import (
    SPEC_SCHEMA,
    Attempt,
    AttemptState,
    Forbidden,
    InvalidRequest,
    N1Error,
    StateConflict,
)
from n1.core import attempts
from n1.core.evidence import EvidenceError
from n1.web import services as svc
from n1.web import views
from n1.web.views import e

router = Router()

GENERATION_STATES = (AttemptState.AUTHORING, AttemptState.REVISING)  # 設計 §3.2・M2
GATE_PHASE = {AttemptState.AUTHORING: "P1", AttemptState.REVISING: "P2"}
CHANGE_VISIBLE_STATES = tuple(AttemptState(s) for s in views.STATE_ORDER[views.STATE_ORDER.index("CHANGE_OPEN"):])
MAX_FORM_FIELDS = 400


# ---------------------------------------------------------------- 共通

def page(handler: Callable[[Request], Response]) -> Callable[[Request], Response]:
    """N1Error を HTML のエラー画面にする（JSON の API とは別の入口）。"""

    @wraps(handler)
    def wrapped(req: Request) -> Response:
        try:
            return handler(req)
        except N1Error as exc:
            title = views.ERROR_TITLES.get(exc.status, "エラー")
            body = views.layout(title, views.error_body(exc.status, exc.code, exc.message))
            return Response.html(body, exc.status)

    return wrapped


def _html(title: str, main: Any, *, user: Any = None, notice: str | None = None, status: int = 200) -> Response:
    return Response.html(views.layout(title, Raw(str(main)), user=user, notice=notice), status)


def _form(req: Request) -> dict[str, list[str]]:
    try:
        text = req.body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InvalidRequest("フォームが UTF-8 ではない") from exc
    try:
        return parse_qs(text, keep_blank_values=True, max_num_fields=MAX_FORM_FIELDS)
    except ValueError as exc:
        raise InvalidRequest("フォームの項目が多すぎる") from exc


def _one(form: dict[str, list[str]], name: str, default: str = "") -> str:
    values = form.get(name)
    if not values:
        return default
    return values[0].replace("\r\n", "\n").replace("\r", "\n")


def _new_request_id() -> str:
    return "ui-" + secrets.token_hex(16)


def _mutation(form: dict[str, list[str]]) -> tuple[str, int]:
    """隠し欄の request_id と revision を、L1 と同じ規則（deps.mutation_headers）で検める。"""
    probe = Request("POST", "/", {}, {"x-request-id": _one(form, "request_id"), "if-match": _one(form, "revision")}, {}, b"")
    return deps.mutation_headers(probe)


def _redirect_keep_cookies(core_response: Response, location: str) -> Response:
    resp = Response.redirect(location)
    resp.headers.extend((k, v) for k, v in core_response.headers if k.lower() == "set-cookie")
    return resp


def _load_attempt(conn, req: Request, user) -> tuple[Attempt, bool, bool]:
    att = attempts.get_attempt(conn, req.path_params["attempt_id"])
    is_owner = att.student_id == user.user_id
    is_prof = attempts.is_course_professor(conn, att.course_id, user.user_id)
    if not (is_owner or is_prof):
        raise Forbidden("この Attempt を見る権限がない")
    return att, is_owner, is_prof


def _require_owner(is_owner: bool) -> None:
    if not is_owner:
        raise Forbidden("この操作は本人（学生）だけができる")


def _rules_versions(conn, exam_version_id: str) -> tuple[str, str]:
    row = conn.execute("SELECT manifest_json FROM exam_versions WHERE exam_version_id=?", (exam_version_id,)).fetchone()
    rules = (json.loads(row["manifest_json"]) if row else {}).get("rules") or {}
    ruleset, dictionary = rules.get("ruleset_version"), rules.get("dictionary_version")
    if not ruleset or not dictionary:
        raise StateConflict("ExamVersion に規則版・辞書版がない")
    return ruleset, dictionary


# ---------------------------------------------------------------- 入口・ログイン

@router.get("/")
def root(req: Request) -> Response:
    return Response.redirect("/ui/")


@router.get("/ui/static/app.css")
def static_css(req: Request) -> Response:
    data = (views.STATIC / "app.css").read_bytes()
    return Response(200, data, "text/css; charset=utf-8")


@router.get("/ui/login")
@page
def login_form(req: Request) -> Response:
    return _html("ログイン（合成デモ）", views.login_page())


@router.post("/ui/login")
@page
def login(req: Request) -> Response:
    role = _one(_form(req), "role")
    core = core_app.demo_login(dataclasses.replace(req, query={"role": [role]}, body=b""))
    return _redirect_keep_cookies(core, "/ui/")


@router.post("/ui/switch")
@page
def switch(req: Request) -> Response:
    role = _one(_form(req), "role")
    core = core_app.demo_switch(dataclasses.replace(req, query={"role": [role]}, body=b""))
    return _redirect_keep_cookies(core, "/ui/")


@router.post("/ui/logout")
@page
def logout(req: Request) -> Response:
    resp = Response.redirect("/ui/login")
    resp.headers.append(("Set-Cookie", f"{deps.COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"))
    return resp


# ---------------------------------------------------------------- 一覧

@router.get("/ui/")
@page
def home(req: Request) -> Response:
    with open_db(req) as conn:
        user = current_user(req, conn)
        if user is None:
            return _html("ログイン（合成デモ）", views.login_page())
        if user.role == "student":
            rows = conn.execute(
                "SELECT attempt_id, state, revision, deadline_utc FROM attempts WHERE student_id=? ORDER BY attempt_id",
                (user.user_id,),
            ).fetchall()
            main = views.panel("自分の Attempt", views.attempt_rows(rows, show_student=False))
            return _html("学生の画面", main, user=user)

        rows = conn.execute(
            "SELECT a.attempt_id, a.state, a.revision, a.deadline_utc, u.display_name AS student_name"
            " FROM attempts a JOIN enrollments e ON e.course_id=a.course_id AND e.user_id=? AND e.role='professor'"
            " JOIN users u ON u.user_id=a.student_id ORDER BY a.attempt_id",
            (user.user_id,),
        ).fetchall()
        exam_versions = _professor_exam_versions(conn, user.user_id)
        change = svc.for_ctx(req.ctx).change
        main = views.panel("担当コースの Attempt", views.attempt_rows(rows, show_student=True))
        main += views.panel("変更カードの公開", views.exam_version_rows(exam_versions, release_connected=change.release is not None))
        return _html("教授の画面", main, user=user)


def _professor_exam_versions(conn, user_id: str) -> list[dict]:
    out = []
    for ev in conn.execute(
        "SELECT v.exam_version_id, v.selected_card FROM exam_versions v"
        " JOIN enrollments e ON e.course_id=v.course_id AND e.user_id=? AND e.role='professor'"
        " ORDER BY v.exam_version_id",
        (user_id,),
    ):
        release = conn.execute(
            "SELECT card, released_at_utc FROM change_releases WHERE exam_version_id=? ORDER BY released_at_utc LIMIT 1",
            (ev["exam_version_id"],),
        ).fetchone()
        counts = conn.execute(
            "SELECT COUNT(*) AS total, SUM(CASE WHEN state='FROZEN' THEN 1 ELSE 0 END) AS frozen"
            " FROM attempts WHERE exam_version_id=?",
            (ev["exam_version_id"],),
        ).fetchone()
        out.append({
            "exam_version_id": ev["exam_version_id"],
            "selected_card": ev["selected_card"],
            "release": dict(release) if release else None,
            "total": counts["total"] or 0,
            "frozen_count": counts["frozen"] or 0,
        })
    return out


# ---------------------------------------------------------------- Attempt の詳細

@router.get("/ui/attempts/{attempt_id}")
@page
def attempt_detail(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, is_prof = _load_attempt(conn, req, user)
        return _detail(req, conn, user, att, is_owner=is_owner, is_prof=is_prof)


def _detail(req: Request, conn, user, att: Attempt, *, is_owner: bool, is_prof: bool, gate_live: Any = None,
            spec_override: dict | None = None, generated: Any = None, notice: str | None = None) -> Response:
    services = svc.for_ctx(req.ctx)
    viewer_role = "student" if is_owner else "professor"
    snaps = conn.execute(
        "SELECT snapshot_id, phase, spec_sha, code_sha, student_test_sha, git_ref, created_at_utc"
        " FROM snapshots WHERE attempt_id=? ORDER BY created_at_utc, phase",
        (att.attempt_id,),
    ).fetchall()
    stored_specs = {s["phase"]: _read_spec(req, s["git_ref"]) for s in snaps}

    parts: list[str] = [str(views.attempt_summary(att, viewer_role=viewer_role))]
    request_id = _new_request_id()
    state = att.state

    # DRAFT：初稿の編集と保存（本人だけ）
    if state == AttemptState.DRAFT:
        if is_owner:
            parts.append(views.panel("初稿（DRAFT0）を書く", views.draft_form(att, request_id)))
        else:
            parts.append(views.panel("初稿", Raw("<p>学生がまだ初稿を保存していません。</p>")))

    # AUTHORING / REVISING：仕様の編集、形式ゲート、生成
    if state in GENERATION_STATES:
        if is_owner:
            spec = spec_override if spec_override is not None else _working_spec(conn, services, att, stored_specs)
            parts.append(views.panel(
                "仕様の編集（Part 1）" if state == AttemptState.AUTHORING else "仕様の改訂（Part 2）",
                views.spec_editor(
                    att, spec, request_id,
                    gate_connected=services.spec.gate_connected,
                    save_connected=services.spec.save_spec is not None,
                    generate_connected=services.spec.generate is not None,
                ),
            ))
        gate_parts = []
        if gate_live is not None:
            gate_parts.append(str(views.gate_panel(gate_live, heading="今回の結果（保存していない）", for_professor=is_prof and not is_owner)))
        latest = _latest_gate(conn, att.attempt_id)
        if latest is not None:
            gate_parts.append(str(views.gate_panel(latest, heading=f"記録済みの最新の結果（{views.jst(latest['created_at_utc'])}）",
                                                   for_professor=is_prof and not is_owner)))
        if not gate_parts:
            gate_parts.append(str(views.not_connected("形式ゲート（L3）")) if not services.spec.gate_connected
                              else '<p class="hint">まだ形式ゲートを実行していません。</p>')
        parts.append(views.panel("形式ゲート（M7）", Raw("".join(gate_parts))))
        parts.append(views.panel("コード生成", views.generation_panel(
            artifacts=_artifacts(conn, att.attempt_id), generated=generated,
            connected=services.spec.generate is not None, allowed=True,
        )))
        if state == AttemptState.AUTHORING and is_owner:
            parts.append(views.panel("Part 1 提出（凍結）", views.freeze_form(att, request_id, connected=services.spec.freeze is not None)))
        if state == AttemptState.REVISING:
            parts.append(views.panel("改訂の提出（Part 2）", Raw('<p class="hint">改訂の提出と変異の問題は Day 3 で接続します。</p>')
                                     + views.not_connected("改訂の提出（L4）")))

    # FROZEN：公開待ち
    if state == AttemptState.FROZEN:
        if is_prof and not is_owner:
            parts.append(views.panel("変更カードの公開", Raw('<p>公開はクラス一律です。<a href="/ui/">教授の画面</a>の「変更カードの公開」から行います。</p>')))
        else:
            parts.append(views.panel("変更カード", Raw("<p>Part 1 は凍結されました。教授が変更カードを公開するまで待ってください。</p>")))

    # CHANGE_OPEN 以降：カードと予測
    if state in CHANGE_VISIBLE_STATES:
        body = f'<p><a href="/ui/attempts/{e(att.attempt_id)}/change">変更カードを開く</a></p>'
        pred = conn.execute(
            "SELECT change_set_json, keep_set_json, submitted_at_utc FROM predictions WHERE attempt_id=? ORDER BY submitted_at_utc LIMIT 1",
            (att.attempt_id,),
        ).fetchone()
        if pred is not None:
            body += "<h3>提出した影響予測</h3>" + str(views.prediction_summary(pred))
        elif state == AttemptState.CHANGE_OPEN:
            body += '<p class="hint">影響予測はカードの画面から提出します。</p>'
        parts.append(views.panel("変更カードと影響予測", Raw(body)))

    # 版の一覧と、初稿・凍結版の並列表示
    parts.append(views.panel("保存した版", views.snapshots_table(snaps)))
    labelled = [(f"{phase} の仕様", spec) for phase, spec in stored_specs.items()]
    if labelled:
        parts.append(views.panel("初稿と凍結版を並べて読む", views.spec_views(labelled)))

    title = f"Attempt {att.attempt_id}"
    return _html(title, join_raw(parts), user=user, notice=notice)


def _read_spec(req: Request, git_ref: str) -> dict | str:
    try:
        data = req.ctx.evidence.read(git_ref, "spec.json")
        return json.loads(data.decode("utf-8"))
    except (EvidenceError, ValueError, UnicodeDecodeError):
        return "保存した仕様を読み出せない（証拠の参照を確かめてください）"


def _working_spec(conn, services: svc.Services, att: Attempt, stored: dict) -> dict | None:
    if services.spec.latest_spec is not None:
        spec = services.spec.latest_spec(conn, att.attempt_id)
        if isinstance(spec, dict):
            return spec
    for phase in ("P1", "DRAFT0") if att.state == AttemptState.REVISING else ("DRAFT0",):
        if isinstance(stored.get(phase), dict):
            return stored[phase]
    return None


GATE_RESULT_KEYS = ("rules", "ruleset_version", "dictionary_version", "format_rate")


def _latest_gate(conn, attempt_id: str) -> dict | None:
    row = conn.execute(
        "SELECT result_json, ruleset_version, dictionary_version, created_at_utc FROM gate_runs"
        " WHERE attempt_id=? ORDER BY created_at_utc DESC LIMIT 1",
        (attempt_id,),
    ).fetchone()
    if row is None:
        return None
    try:
        result = json.loads(row["result_json"])
    except ValueError:
        result = {}
    out = {k: result.get(k) for k in GATE_RESULT_KEYS} if isinstance(result, dict) else {}
    out["ruleset_version"] = row["ruleset_version"]
    out["dictionary_version"] = row["dictionary_version"]
    out["created_at_utc"] = row["created_at_utc"]
    return out


def _artifacts(conn, attempt_id: str) -> list:
    return conn.execute(
        "SELECT provider, artifact_sha, is_replay, created_at_utc FROM generation_artifacts WHERE attempt_id=? ORDER BY created_at_utc",
        (attempt_id,),
    ).fetchall()


# ---------------------------------------------------------------- 初稿（L1）

@router.post("/ui/attempts/{attempt_id}/draft")
@page
def save_draft(req: Request) -> Response:
    form = _form(req)
    request_id, revision = _mutation(form)
    doc = {"schema": SPEC_SCHEMA, "fields": {key: _one(form, key) for key, _, _ in views.SPEC_FIELDS}}
    core_req = dataclasses.replace(
        req,
        body=json.dumps(doc, ensure_ascii=False).encode("utf-8"),
        headers={**req.headers, "content-type": "application/json", "x-request-id": request_id, "if-match": str(revision)},
    )
    core_app.save_draft(core_req)
    return Response.redirect(f"/ui/attempts/{req.path_params['attempt_id']}")


# ---------------------------------------------------------------- 仕様（L3）

def _spec_from_form(form: dict[str, list[str]]) -> dict:
    spec: dict[str, Any] = {"schema": SPEC_SCHEMA, "fields": {key: _one(form, key) for key, _, _ in views.SPEC_FIELDS}}
    for table in views.SPEC_TABLES:
        text = _one(form, table).strip()
        if not text:
            spec[table] = []
            continue
        try:
            value = json.loads(text, parse_float=_reject_float, parse_constant=_reject_float)
        except ValueError as exc:
            raise InvalidRequest(f"{table} が JSON として読めない") from exc
        if not isinstance(value, list):
            raise InvalidRequest(f"{table} は JSON の配列")
        spec[table] = value
    spec["revision"] = {"parent_spec_sha": _one(form, "parent_spec_sha") or None, "note": _one(form, "revision_note")}
    return spec


def _reject_float(text: str):
    raise InvalidRequest("JSON に小数・NaN は使えない（整数か {num, den}）")


def _owner_in_spec_state(req: Request, conn, user) -> tuple[Attempt, bool, bool]:
    att, is_owner, is_prof = _load_attempt(conn, req, user)
    _require_owner(is_owner)
    if att.state not in GENERATION_STATES:
        raise StateConflict(f"仕様を扱えるのは AUTHORING・REVISING だけ（今は {att.state.value}）")
    return att, is_owner, is_prof


@router.post("/ui/attempts/{attempt_id}/gate")
@page
def run_gate(req: Request) -> Response:
    """形式ゲートの照会。状態・得点を変えない（設計 §3.2「照会だけでは状態・得点を変えない」）。"""
    form = _form(req)
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, is_prof = _owner_in_spec_state(req, conn, user)
        spec_json = _spec_from_form(form)
        gate = svc.for_ctx(req.ctx).spec
        parse = svc.require(gate.parse, "仕様の解析（L3 parse）")
        run = svc.require(gate.run_gate, "形式ゲート（L3 run_gate）")
        ruleset, dictionary = _rules_versions(conn, att.exam_version_id)
        result = run(parse(spec_json), phase=GATE_PHASE[att.state], ruleset_version=ruleset, dictionary_version=dictionary)
        return _detail(req, conn, user, att, is_owner=is_owner, is_prof=is_prof, gate_live=result, spec_override=spec_json)


@router.post("/ui/attempts/{attempt_id}/spec")
@page
def save_spec(req: Request) -> Response:
    form = _form(req)
    request_id, revision = _mutation(form)
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, _, _ = _owner_in_spec_state(req, conn, user)
        spec_json = _spec_from_form(form)
        save = svc.require(svc.for_ctx(req.ctx).spec.save_spec, "仕様の保存（L3）")
        save(conn, att.attempt_id, spec_json, actor_id=user.user_id, request_id=request_id, expected_revision=revision)
    return Response.redirect(f"/ui/attempts/{att.attempt_id}")


@router.post("/ui/attempts/{attempt_id}/freeze")
@page
def freeze(req: Request) -> Response:
    form = _form(req)
    request_id, revision = _mutation(form)
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = _load_attempt(conn, req, user)
        _require_owner(is_owner)
        if att.state != AttemptState.AUTHORING:
            raise StateConflict(f"凍結できるのは AUTHORING だけ（今は {att.state.value}）")
        do_freeze = svc.require(svc.for_ctx(req.ctx).spec.freeze, "Part 1 提出（L3）")
        do_freeze(conn, att.attempt_id, actor_id=user.user_id, request_id=request_id, expected_revision=revision)
    return Response.redirect(f"/ui/attempts/{att.attempt_id}")


@router.post("/ui/attempts/{attempt_id}/generate")
@page
def generate(req: Request) -> Response:
    """生成は L3 の generate に任せる（M2 のガード、予測の確定、revision、冪等、generation_artifacts への記録）。

    UI 側の本人・状態の確かめは、フォームを読む前に早く断るためだけに残す（正本は L3 の確かめ）。
    結果は保存済み生成物の再生であることを表示する。
    """
    form = _form(req)
    request_id, revision = _mutation(form)
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, is_prof = _owner_in_spec_state(req, conn, user)
        services = svc.for_ctx(req.ctx)
        do_generate = svc.require(services.spec.generate, "コード生成（L3 generate）")
        spec_json = _spec_from_form(form)
        artifact = do_generate(conn, att.attempt_id, actor_id=user.user_id, request_id=request_id,
                               spec_json=spec_json, expected_revision=revision,
                               provider=services.generation.provider)
        return _detail(req, conn, user, att, is_owner=is_owner, is_prof=is_prof, spec_override=spec_json, generated=artifact)


# ---------------------------------------------------------------- 変更カード・予測（L4）

@router.post("/ui/exam_versions/{exam_version_id}/release")
@page
def release(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        ev = conn.execute("SELECT course_id FROM exam_versions WHERE exam_version_id=?", (req.path_params["exam_version_id"],)).fetchone()
        if ev is None or not attempts.is_course_professor(conn, ev["course_id"], user.user_id):
            raise Forbidden("変更カードを公開できるのは、このコースの教授だけ")
        do_release = svc.require(svc.for_ctx(req.ctx).change.release, "変更カードの公開（L4）")
        do_release(conn, req.path_params["exam_version_id"], user.user_id)
    return Response.redirect("/ui/")


def _public_card(card: Any) -> tuple[Any, list[str]]:
    """L4 が返したカードから、学生に見せてよい項目だけを残す。"""
    if card is None:
        return None, []
    safe = {k: svc.get(card, k) for k in views.CARD_PUBLIC_KEYS}
    examples = svc.get(card, "examples") or []
    safe["examples"] = [{k: svc.get(ex, k) for k in views.EXAMPLE_PUBLIC_KEYS} for ex in examples] if isinstance(examples, (list, tuple)) else []
    # 変更票の案は予測の確定後だけ（L4 も確定前は入れないが、UI でも重ねて絞る）
    fixed = svc.get(card, "prediction_fixed") is True
    safe["prediction_fixed"] = fixed
    options = svc.get(card, "options") if fixed else None
    safe["options"] = [{k: svc.get(o, k) for k in views.OPTION_PUBLIC_KEYS} for o in options] if isinstance(options, (list, tuple)) else []
    choice_ids = svc.get(card, "choice_ids") or []
    choices = [str(c) for c in choice_ids] if isinstance(choice_ids, (list, tuple)) else []
    return safe, choices


@router.get("/ui/attempts/{attempt_id}/change")
@page
def change_view(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = _load_attempt(conn, req, user)
        if att.state not in CHANGE_VISIBLE_STATES:
            raise StateConflict(f"変更カードはまだ公開されていない（今は {att.state.value}）")
        change = svc.for_ctx(req.ctx).change
        parts = []
        if change.card_for_attempt is None:
            parts.append(views.panel("変更カード", views.not_connected("変更カードの表示（L4）")))
            card, choices = None, []
        else:
            if is_owner and change.record_view is not None:
                change.record_view(conn, att.attempt_id)  # 初回閲覧の記録（設計 §3.2）
            card, choices = _public_card(change.card_for_attempt(conn, att.attempt_id))
            parts.append(views.panel("変更カード", views.change_card(card) if card else Raw("<p>カードを読み出せない。</p>")))
        if att.state == AttemptState.CHANGE_OPEN and is_owner:
            connected = change.submit_prediction is not None and change.card_for_attempt is not None
            parts.append(views.panel("影響予測（M5）", views.prediction_form(att, choices, _new_request_id(), connected=connected)))
        parts.append(f'<p><a href="/ui/attempts/{e(att.attempt_id)}">Attempt に戻る</a></p>')
        return _html("変更カード", join_raw(parts), user=user)


@router.post("/ui/attempts/{attempt_id}/prediction")
@page
def submit_prediction(req: Request) -> Response:
    form = _form(req)
    request_id, revision = _mutation(form)
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = _load_attempt(conn, req, user)
        _require_owner(is_owner)
        if att.state != AttemptState.CHANGE_OPEN:
            raise StateConflict(f"影響予測を出せるのは CHANGE_OPEN だけ（今は {att.state.value}）")
        change = svc.for_ctx(req.ctx).change
        submit = svc.require(change.submit_prediction, "影響予測の提出（L4）")
        card_for = svc.require(change.card_for_attempt, "変更カードの表示（L4）")
        _, choices = _public_card(card_for(conn, att.attempt_id))
        pred = _prediction_from_form(form, choices)
        submit(conn, att.attempt_id, change_set=pred.change_set, keep_set=pred.keep_set, reasons=pred.reasons,
               none_change=pred.none_change, none_keep=pred.none_keep,
               actor_id=user.user_id, request_id=request_id, expected_revision=revision)
    return Response.redirect(f"/ui/attempts/{att.attempt_id}")


@dataclasses.dataclass(frozen=True)
class PredictionForm:
    """L4 の submit_prediction に渡す引数。「なし」は none_change・none_keep で明示する。"""

    change_set: list[str]
    keep_set: list[str]
    reasons: dict[str, str]
    none_change: bool
    none_keep: bool


REASON_SLOTS = ("change", "keep")  # 枠全体の理由（L4 の REASON_SLOTS と同じ）


def _prediction_from_form(form: dict[str, list[str]], choices: list[str]) -> PredictionForm:
    """画面の選択を 2 集合にする。未知の ID・重複は 422（設計 §3.2）。「なし」は明示だけ認める。

    理由は ID ごとの欄と枠全体の欄（change・keep）から集め、1つもなければ 422（L4 と同じ規則）。
    """
    known = set(choices)
    for key in form:
        if key.startswith("choice_") and key[len("choice_"):] not in known:
            raise InvalidRequest(f"未知の ID: {key[len('choice_'):]}")
    change_set, keep_set, reasons = [], [], {}
    for cid in choices:
        values = form.get(f"choice_{cid}", [])
        if len(values) > 1:
            raise InvalidRequest(f"{cid} の選択が重複している")
        value = values[0] if values else "none"
        if value == "change":
            change_set.append(cid)
        elif value == "keep":
            keep_set.append(cid)
        elif value != "none":
            raise InvalidRequest(f"{cid} の選択が不正")
    for slot in [*choices, *REASON_SLOTS]:
        reason = _one(form, f"reason_{slot}")
        if not reason.strip():
            continue
        if len(reason) > views.MAX_REASON_CHARS:
            raise InvalidRequest(f"理由（{slot}）が長すぎる（{views.MAX_REASON_CHARS} 字まで）")
        reasons[slot] = reason.strip()
    flags = {}
    for selected, flag, label in ((change_set, "none_change", "変更"), (keep_set, "none_keep", "維持")):
        explicit_none = _one(form, flag) == "1"
        if not selected and not explicit_none:
            raise InvalidRequest(f"{label}する ID を選ぶか、「なし」を明示する")
        if selected and explicit_none:
            raise InvalidRequest(f"{label}する ID を選んだうえで「なし」も選んでいる")
        flags[flag] = explicit_none
    if not reasons:
        raise InvalidRequest("理由を1つ以上書く（ID ごとの欄か、変更の理由・維持の理由）")
    return PredictionForm(change_set, keep_set, reasons, flags["none_change"], flags["none_keep"])
