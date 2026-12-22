"""L6 最小 UI のルーター（設計 §3.2 の画面と状態表、§4 M7 の表示。interfaces §8・§9.1）。

サーバー側で HTML とフォームを描く。JavaScript と外部 CDN は使わない。
- 状態を変える操作は L1・L3・L4・L5 の処理を呼ぶだけにし、状態機械・冪等・版の検査・採点を UI で作り直さない。
- 学生の成績は FINAL の後に合計だけを出す。教授には L5 の grade_view をそのまま表にする。
- runs.result_json の runner が "fake" の Run は「偽の実行」と明示する。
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
import re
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
    NotFound,
    StateConflict,
)
from n1.core import attempts, canonical
from n1.core.evidence import EvidenceError
from n1.web import services as svc
from n1.web import views
from n1.web.views import e

router = Router()

GENERATION_STATES = (AttemptState.AUTHORING, AttemptState.REVISING)  # 設計 §3.2・M2
GATE_PHASE = {AttemptState.AUTHORING: "P1", AttemptState.REVISING: "P2"}
CHANGE_VISIBLE_STATES = tuple(AttemptState(s) for s in views.STATE_ORDER[views.STATE_ORDER.index("CHANGE_OPEN"):])
QUIZ_VISIBLE_STATES = tuple(AttemptState(s) for s in views.STATE_ORDER[views.STATE_ORDER.index("PREDICTING"):])
GRADING_STATES = tuple(AttemptState(s) for s in views.STATE_ORDER[views.STATE_ORDER.index("FROZEN"):])
ORAL_STATES = tuple(AttemptState(s) for s in views.STATE_ORDER[views.STATE_ORDER.index("ORAL_PENDING"):])
P2_INPUT_STATES = tuple(AttemptState(s) for s in views.STATE_ORDER[views.STATE_ORDER.index("REVISING"):])
MAX_FORM_FIELDS = 400
QUIZ_PENDING_NOTICE = ("出題準備保留：Part 2 は凍結しましたが、変異の問題をまだ用意できていません。"
                       "状態は REVISING のままです。")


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
        main += views.panel("変更カードの公開", views.exam_version_rows(
            exam_versions, release_connected=change.release is not None, request_id=_new_request_id()))
        main += views.panel("M9（精読の抜き取り）", _home_m9(conn, svc.for_ctx(req.ctx), exam_versions))
        return _html("教授の画面", main, user=user)


def _home_m9(conn, services: svc.Services, exam_versions: list[dict]) -> Raw:
    """教授の一覧：ExamVersion ごとの M9 バッチと、バッチを走らせるフォーム。"""
    if services.grading.list_batches is None:
        return views.not_connected("M9 の表示（L5）")
    parts = []
    for ev in exam_versions:
        ev_id = ev["exam_version_id"]
        parts.append(f'<h3 class="mono">{e(ev_id)}</h3>')
        parts.append(str(views.m9_batches(services.grading.list_batches(conn, ev_id))))
        parts.append(str(_m9_form(conn, services, ev_id, _new_request_id())))
    return Raw("".join(parts) or '<p class="hint">担当の ExamVersion はありません。</p>')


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
            spec_override: dict | None = None, generated: Any = None, notice: str | None = None,
            intake: tuple[str, Any] | None = None) -> Response:
    services = svc.for_ctx(req.ctx)
    viewer_role = "student" if is_owner else "professor"
    snaps = conn.execute(
        "SELECT snapshot_id, phase, spec_sha, code_sha, student_test_sha, git_ref, created_at_utc"
        " FROM snapshots WHERE attempt_id=? ORDER BY created_at_utc, phase",
        (att.attempt_id,),
    ).fetchall()
    stored_specs = {s["phase"]: _read_spec(req, s["git_ref"]) for s in snaps}

    parts: list[str] = [str(views.attempt_summary(att, viewer_role=viewer_role))]
    if intake is not None:
        phase_label, submission = intake
        parts.append(views.panel(f"取り込みの結果（{phase_label}）", views.intake_result(phase_label, submission)))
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
        intake_flags = {"upload_connected": services.intake.upload_connected,
                        "github_connected": services.intake.github_connected}
        if state == AttemptState.AUTHORING and is_owner:
            parts.append(views.panel("Part 1 提出（凍結）", views.freeze_form(
                att, request_id, connected=services.spec.freeze is not None, **intake_flags)))
        if state == AttemptState.REVISING and any(s["phase"] == "P2" for s in snaps):
            # P2 は凍結済みだが REVISING のまま＝L3 が出題の準備を保留にした（audit に quiz.pending）
            parts.append(views.panel("出題準備保留", Raw(f"<p>{e(QUIZ_PENDING_NOTICE)}</p>")))
        if state == AttemptState.REVISING and is_owner:
            parts.append(views.panel("Part 2 提出（凍結）", views.freeze_p2_form(
                att, request_id, connected=services.spec.freeze_p2 is not None, **intake_flags)))

    # FROZEN：公開待ち
    if state == AttemptState.FROZEN:
        if is_prof and not is_owner:
            parts.append(views.panel("変更カードの公開", Raw('<p>公開はクラス一律です。<a href="/ui/">教授の画面</a>の「変更カードの公開」から行います。</p>')))
        else:
            parts.append(views.panel("変更カード", Raw("<p>Part 1 は凍結されました。教授が変更カードを公開するまで待ってください。</p>")))

    # FROZEN 以降：P1 契約の Run が infra_error なら準備保留（凍結は済み。L3 は infra_error でも凍結を進める）
    if state in GRADING_STATES:
        infra = _p1_contract_infra_error(conn, att.attempt_id)
        if infra is not None:
            parts.append(views.panel("P1 契約の準備保留", views.p1_contract_pending(
                for_professor=is_prof and not is_owner, infra_reason=infra)))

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

    # PREDICTING 以降：変異の問題、口頭、成績（判定と計算は L4・L5）
    if state in QUIZ_VISIBLE_STATES:
        parts.extend(_quiz_parts(conn, services, att, request_id, is_owner=is_owner))
    if is_prof and not is_owner and state in GRADING_STATES:
        parts.extend(_professor_grading_parts(req, conn, services, att, request_id))
    if is_owner:
        final = services.grading.final_grade(conn, att.attempt_id) if services.grading.final_grade is not None else None
        parts.append(views.panel("成績", views.student_grade(state.value, final)))

    # 実行の記録（偽の実行は明示する）
    runs = conn.execute(
        "SELECT purpose, phase, status, result_json, created_at_utc FROM runs WHERE attempt_id=? ORDER BY created_at_utc",
        (att.attempt_id,),
    ).fetchall()
    if runs:
        parts.append(views.panel("実行の記録", views.runs_table(runs)))

    # 版の一覧と、初稿・凍結版の並列表示
    parts.append(views.panel("保存した版", views.snapshots_table(snaps)))
    labelled = [(f"{phase} の仕様", spec) for phase, spec in stored_specs.items()]
    if labelled:
        parts.append(views.panel("初稿と凍結版を並べて読む", views.spec_views(labelled)))

    title = f"Attempt {att.attempt_id}"
    return _html(title, join_raw(parts), user=user, notice=notice)


def _quiz_answers(conn, attempt_id: str) -> dict[str, Any]:
    """quiz_id ごとの最新の答え（Attempt の Quiz に限る）。"""
    rows = conn.execute(
        "SELECT a.answer_id, a.quiz_id, q.slot, a.q1, a.q2_json, a.q3_json, a.q4_text, a.submitted_at_utc"
        " FROM quiz_answers a JOIN quizzes q ON q.quiz_id=a.quiz_id"
        " WHERE q.attempt_id=? ORDER BY a.submitted_at_utc, a.created_at_utc",
        (attempt_id,),
    ).fetchall()
    return {r["quiz_id"]: r for r in rows}


def _quiz_parts(conn, services: svc.Services, att: Attempt, request_id: str, *, is_owner: bool) -> list[str]:
    if not is_owner:
        if att.state == AttemptState.PREDICTING:
            return [views.panel("変異の問題", Raw("<p>学生が変異の問題に答えています。</p>"))]
        return []
    if att.state == AttemptState.PREDICTING:
        if services.quiz.student_quiz is None:
            return [views.panel("変異の問題（2 問）", views.not_connected("変異の問題の表示（L4）"))]
        problems = services.quiz.student_quiz(conn, att.attempt_id) or []
        return [views.panel("変異の問題（2 問）", views.quiz_form(
            att, list(problems), request_id, submit_connected=services.quiz.submit_answers is not None))]
    submitted = sorted(_quiz_answers(conn, att.attempt_id).values(), key=lambda r: r["slot"])
    return [views.panel("変異の問題（2 問）", views.quiz_submitted(submitted))]


def _machine_scorer(req: Request, services: svc.Services):
    scorer = getattr(req.ctx.config, "quiz_machine_scorer", None)
    if scorer is None and services.grading.default_machine_scorer is not None:
        scorer = services.grading.default_machine_scorer()
    return scorer


def _machine_inputs(req: Request):
    return getattr(req.ctx.config, "grading_machine_inputs", None)


def _error_note(exc: N1Error) -> Raw:
    return Raw(f'<p class="not-connected">{e(exc.message)}（{e(exc.code)}）</p>')


INFRA_ERROR = "infra_error"


def _p1_contract_infra_error(conn, attempt_id: str) -> str | None:
    """P1 の最新の契約 Run が infra_error なら、その理由（無ければ空文字）。それ以外は None。"""
    row = conn.execute(
        "SELECT status, result_json FROM runs WHERE attempt_id=? AND purpose='p1_contract'"
        " ORDER BY created_at_utc DESC, rowid DESC LIMIT 1",
        (attempt_id,),
    ).fetchone()
    if row is None or row["status"] != INFRA_ERROR:
        return None
    try:
        result = json.loads(row["result_json"] or "")
    except ValueError:
        result = None
    reason = result.get("infra_reason") if isinstance(result, dict) else None
    return reason if isinstance(reason, str) else ""


def _p1_trace(conn, services: svc.Services, attempt_id: str) -> tuple[Any, str | None]:
    """L3 の p1_trace の結果と、読めなかったときの理由。未接続なら (None, None)。"""
    if services.grading.p1_trace is None:
        return None, None
    try:
        return services.grading.p1_trace(conn, attempt_id), None
    except N1Error as exc:
        return None, f"{exc.message}（{exc.code}）"
    except RuntimeError as exc:  # 証拠の Git を読めないとき（L5 の machine と同じ扱い）
        return None, str(exc)


def _m9_parts(conn, services: svc.Services, att: Attempt, request_id: str) -> list[str]:
    """教授：この答案の M9 の区分と、ExamVersion のバッチ一覧・バッチを走らせるフォーム（L5 m9）。"""
    grading = services.grading
    if grading.classification is None or grading.list_batches is None:
        return [views.panel("M9（精読の抜き取り）", views.not_connected("M9 の表示（L5）"))]
    body = ["<h3>この答案の区分</h3>", str(views.m9_classification(grading.classification(conn, att.attempt_id)))]
    body.append("<h3>この ExamVersion のバッチ</h3>")
    body.append(str(views.m9_batches(grading.list_batches(conn, att.exam_version_id))))
    body.append(str(_m9_form(conn, services, att.exam_version_id, request_id, back=f"/ui/attempts/{att.attempt_id}")))
    return [views.panel("M9（精読の抜き取り）", Raw("".join(body)))]


def _m9_form(conn, services: svc.Services, exam_version_id: str, request_id: str, *, back: str = "") -> Raw:
    grading = services.grading
    connected = grading.run_batch is not None and grading.batch_count is not None
    count = grading.batch_count(conn, exam_version_id) if connected else 0
    return views.m9_batch_form(exam_version_id, request_id, count, views.default_cutoff_jst(batch_count=count),
                               connected=connected, back=back)


def _professor_grading_parts(req: Request, conn, services: svc.Services, att: Attempt, request_id: str) -> list[str]:
    """教授：成績（grade_view 全体）、Quiz の Q4、口頭、教授の枠、READY・FINAL。値の判定は L5 に任せる。"""
    grading = services.grading
    state = att.state
    parts: list[str] = []
    view = None
    if not grading.view_connected:
        parts.append(views.panel("成績（教授）", views.not_connected("成績の表示（L5）")))
    else:
        final = grading.final_grade(conn, att.attempt_id) if grading.final_grade is not None else None
        try:
            view = grading.grade_view(grading.current_grade(
                conn, att.attempt_id, resolver=_resolver(req), machine_inputs=_machine_inputs(req)))
            trace, trace_note = _p1_trace(conn, services, att.attempt_id)
            parts.append(views.panel("成績（教授）", views.professor_grade(view, final, trace=trace, trace_note=trace_note)))
        except N1Error as exc:
            parts.append(views.panel("成績（教授）", _error_note(exc)))

    if state in ORAL_STATES:
        if view is not None:
            parts.append(views.panel("Quiz の答えと Q4 の採点", views.quiz_scoring(
                att, view, _quiz_answers(conn, att.attempt_id), request_id, q4_connected=grading.record_q4 is not None)))
        if grading.oral_card_view is None:
            parts.append(views.panel("口頭試問", views.not_connected("口頭カード（L5）")))
        else:
            try:
                card = grading.oral_card_view(conn, att.attempt_id, _resolver(req))
                parts.append(views.panel("口頭試問", views.oral_panel(
                    att, card, request_id, record_connected=grading.record_oral is not None)))
            except N1Error as exc:
                parts.append(views.panel("口頭試問", _error_note(exc)))

    if state != AttemptState.FINAL:
        if grading.record_professor_inputs is None:
            parts.append(views.panel("教授の枠", views.not_connected("教授の枠の記録（L5）")))
        else:
            parts.append(views.panel("教授の枠", views.professor_inputs_form(
                att, request_id, include_p2=state in P2_INPUT_STATES)))

    if state == AttemptState.ORAL_PENDING:
        body = (views.post_button(f"/ui/attempts/{att.attempt_id}/ready", request_id, att.revision,
                                  "採点を終えて READY にする", "未判定の枠が残っていれば L5 が断ります。")
                if grading.mark_ready is not None else views.not_connected("READY への移行（L5）"))
        parts.append(views.panel("READY", body))
    if state == AttemptState.READY:
        body = (views.post_button(f"/ui/attempts/{att.attempt_id}/refresh_ready", request_id, att.revision,
                                  "成績を取り直す（refresh_ready）",
                                  "READY のまま、機械採点の入力（Run・P1-TRACE）から成績と M8 を記録し直します。状態は変わりません。")
                if grading.refresh_ready_request is not None else views.not_connected("成績の取り直し（L5 refresh_ready）"))
        parts.append(views.panel("成績の取り直し", body))
        body = (views.post_button(f"/ui/attempts/{att.attempt_id}/finalize", request_id, att.revision,
                                  "成績を確定（FINAL）する", "確定すると成績は変えられません。学生には合計だけを表示します。")
                if grading.finalize is not None else views.not_connected("成績の確定（L5）"))
        parts.append(views.panel("成績の確定", body))
    if state in (AttemptState.READY, AttemptState.FINAL):
        parts.extend(_m9_parts(conn, services, att, request_id))
    return parts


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
    services = svc.for_ctx(req.ctx)
    form, uploads = _submission_body(req, services.intake)
    request_id, revision = _mutation(form)
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = _load_attempt(conn, req, user)
        _require_owner(is_owner)
        if att.state != AttemptState.AUTHORING:
            raise StateConflict(f"凍結できるのは AUTHORING だけ（今は {att.state.value}）")
        do_freeze = svc.require(services.spec.freeze, "Part 1 提出（L3）")
        files, submission = _collect_submission(form, uploads, services.intake)
        do_freeze(conn, att.attempt_id, actor_id=user.user_id, request_id=request_id, expected_revision=revision,
                  **files)
        if submission is not None:
            current = attempts.get_attempt(conn, att.attempt_id)
            return _detail(req, conn, user, current, is_owner=True, is_prof=False, intake=("Part 1", submission))
    return Response.redirect(f"/ui/attempts/{att.attempt_id}")


# ---- 提出の本文（§9.8）：貼り付け、フォルダか ZIP、GitHub のどれか 1 つ

SUBMISSION_FILE_FIELDS = ("folder", "zip")
MULTIPART = "multipart/form-data"


def _submission_body(req: Request, intake: svc.IntakeSlot) -> tuple[dict[str, list[str]], list[Any]]:
    """提出フォームの本文を (form, ファイルの part の一覧) にする。

    multipart/form-data は L1 の multipart で読み、ファイルでない part を form にする。
    urlencoded は今までどおり _form で読む（ファイルはない）。
    """
    content_type = (req.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if content_type != MULTIPART:
        return _form(req), []
    read = svc.require(intake.multipart, "アップロードの本文の読み取り（L1 multipart）")
    form: dict[str, list[str]] = {}
    uploads: list[Any] = []
    fields = 0
    for part in read(req):
        if svc.get(part, "filename") is not None:
            uploads.append(part)
            continue
        fields += 1
        if fields > MAX_FORM_FIELDS:
            raise InvalidRequest("フォームの項目が多すぎる")
        try:
            value = bytes(svc.get(part, "data") or b"").decode("utf-8")
        except UnicodeDecodeError as exc:
            raise InvalidRequest("フォームが UTF-8 ではない") from exc
        form.setdefault(str(svc.get(part, "name") or ""), []).append(value)
    return form, uploads


def _collect_submission(form: dict[str, list[str]], uploads: list[Any],
                        intake: svc.IntakeSlot) -> tuple[dict[str, Any], Any]:
    """凍結に渡す引数（code_files・test_files・source）と、取り込みの結果（intake を使ったときだけ）を返す。

    使った方法が 2 つ以上なら 422。どれも使わなければ引数なし（L3 が保存済みの生成物で補う）。
    取り込みの拒否（IntakeError）は 422 にし、理由をそのまま見せる。学生コードは読み込みも実行もしない。
    """
    chosen: dict[str, list[Any]] = {name: [] for name in SUBMISSION_FILE_FIELDS}
    for part in uploads:
        name = svc.get(part, "name")
        if name not in chosen:
            raise InvalidRequest(f"想定していないファイルの欄（{str(name)[:32]}）")
        if svc.get(part, "filename"):  # ファイルを選ばない欄も、空の filename の part として届く
            chosen[name].append(part)
    github_url = _one(form, "github_url").strip()
    github_ref = _one(form, "github_ref").strip()
    pasted = bool(_one(form, "code").strip()) or any(
        _one(form, f"test_body_{i}").strip() for i in range(1, views.SUBMISSION_TEST_SLOTS + 1))
    methods = [label for label, used in (("貼り付け", pasted), ("フォルダ", bool(chosen["folder"])),
                                         ("ZIP", bool(chosen["zip"])), ("GitHub", bool(github_url or github_ref)))
               if used]
    if len(methods) > 1:
        raise InvalidRequest(f"同時に使える提出方法は 1 つだけ（今は {'・'.join(methods)}）")
    if not methods or methods == ["貼り付け"]:
        code_files, test_files = _submission_from_form(form)
        return ({} if code_files is None else {"code_files": code_files, "test_files": test_files}), None

    method = methods[0]
    try:
        if method == "フォルダ":
            read = svc.require(intake.from_entries, "フォルダの取り込み（L3 intake）")
            entries = [(str(svc.get(p, "filename")), bytes(svc.get(p, "data") or b"")) for p in chosen["folder"]]
            submission = read(entries, source={"kind": "folder"})
        elif method == "ZIP":
            if len(chosen["zip"]) > 1:
                raise InvalidRequest("ZIP は 1 つだけ選ぶ")
            read = svc.require(intake.from_zip, "ZIP の取り込み（L3 intake）")
            submission = read(bytes(svc.get(chosen["zip"][0], "data") or b""))
        else:
            if not github_url:
                raise InvalidRequest("GitHub のリポジトリの URL がない")
            if not github_ref:
                raise InvalidRequest("GitHub のブランチ・タグ・コミットがない")
            read = svc.require(intake.from_github, "GitHub からの取り込み（L3 intake）")
            submission = read(github_url, github_ref)
    except (intake.error or ()) as exc:  # 未検出なら何も捕まえない
        raise InvalidRequest(str(getattr(exc, "reason", None) or exc)) from exc
    files = {"code_files": svc.get(submission, "code_files"), "test_files": svc.get(submission, "test_files")}
    source = svc.get(submission, "source")
    if source is not None:
        files["source"] = source
    return files, submission


TEST_FILE_NAME = re.compile(r"test_[A-Za-z0-9_]{1,59}\.py")


def _submission_from_form(form: dict[str, list[str]]) -> tuple[dict | None, dict | None]:
    """提出フォームのコードとテストを (code_files, test_files)（パス→本文）にする。

    どちらも空なら (None, None)（L3 が保存済みの生成物で補う）。片方だけ、名前の形が違う、重複、
    NUL を含む、上限を超える、のどれかなら 422。学生コードは文字列として渡すだけで、読み込みも実行もしない。
    """
    code = _one(form, "code")
    tests: dict[str, str] = {}
    for i in range(1, views.SUBMISSION_TEST_SLOTS + 1):
        name = _one(form, f"test_name_{i}").strip()
        body = _one(form, f"test_body_{i}")
        if not body.strip():
            continue  # 本文のない欄は使わない（1 つ目の名前は既定で入っている）
        if not name:
            raise InvalidRequest(f"テストファイル {i} の名前がない")
        if not TEST_FILE_NAME.fullmatch(name):
            raise InvalidRequest(f"テストファイルの名前は test_ で始まる英数字と _ の .py にする（{name[:64]}）")
        if name in tests:
            raise InvalidRequest(f"テストファイルの名前が重複している（{name}）")
        tests[name] = body
    if not code.strip():
        if tests:
            raise InvalidRequest(f"コード（{views.SUBMISSION_CODE_FILE}）が空。テストだけでは提出できない")
        return None, None
    if not tests:
        raise InvalidRequest("テストが空。コードと一緒にテストを 1 つ以上貼り付ける")
    files = {views.SUBMISSION_CODE_FILE: code, **tests}
    total = 0
    for path, text in files.items():
        if "\x00" in text:
            raise InvalidRequest(f"{path} に NUL 文字が入っている（テキストのファイルだけを提出できる）")
        size = len(text.encode("utf-8"))
        if size > views.MAX_SUBMISSION_FILE_BYTES:
            raise InvalidRequest(f"{path} が大きすぎる（{size} バイト。{views.MAX_SUBMISSION_FILE_BYTES} バイトまで）")
        total += size
    if total > views.MAX_SUBMISSION_TOTAL_BYTES:
        raise InvalidRequest(f"コードとテストの合計が大きすぎる（{total} バイト。{views.MAX_SUBMISSION_TOTAL_BYTES} バイトまで）")
    return {views.SUBMISSION_CODE_FILE: code}, tests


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

RELEASE_OPERATION = "change.release"  # L4 の RELEASE_ACTION と同じ（冪等の記録の operation）


@router.post("/ui/exam_versions/{exam_version_id}/release")
@page
def release(req: Request) -> Response:
    """公開は HTTP の POST /exam_versions/{id}/change_release と同じ手順で L4 の release を呼ぶ。

    隠し欄の request_id が冪等の鍵、revision が If-Match（公開済みの件数 0/1）に当たる。
    同じフォームの再送は、件数を問わず元の公開を返す（再配布しない）。
    """
    with open_db(req) as conn:
        user = require_user(req, conn)
        ev_id = req.path_params["exam_version_id"]
        ev = conn.execute("SELECT course_id FROM exam_versions WHERE exam_version_id=?", (ev_id,)).fetchone()
        if ev is None or not attempts.is_course_professor(conn, ev["course_id"], user.user_id):
            raise Forbidden("変更カードを公開できるのは、このコースの教授だけ")
        request_id, revision = _mutation(_form(req))
        do_release = svc.require(svc.for_ctx(req.ctx).change.release, "変更カードの公開（L4）")
        body_sha = canonical.sha256({"exam_version_id": ev_id})
        scope = f"change_release:{ev_id}"
        replay = attempts.find_replay(conn, scope, request_id, body_sha, actor_id=user.user_id, operation=RELEASE_OPERATION)
        do_release(
            conn, ev_id, user.user_id,
            resolver=_resolver(req),
            expected_release_count=None if replay is not None else revision,
            idempotency=None if replay is not None else (scope, request_id, body_sha),
        )
    return Response.redirect("/ui/")


def _resolver(req: Request):
    return getattr(req.ctx.config, "materials_resolver", None)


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


# ---------------------------------------------------------------- Part 2 提出・変異の問題（L3・L4）

@router.post("/ui/attempts/{attempt_id}/freeze_p2")
@page
def freeze_p2(req: Request) -> Response:
    services = svc.for_ctx(req.ctx)
    form, uploads = _submission_body(req, services.intake)
    request_id, revision = _mutation(form)
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = _load_attempt(conn, req, user)
        _require_owner(is_owner)
        if att.state != AttemptState.REVISING:
            raise StateConflict(f"Part 2 を凍結できるのは REVISING だけ（今は {att.state.value}）")
        do_freeze = svc.require(services.spec.freeze_p2, "Part 2 提出（L3 freeze_p2）")
        files, submission = _collect_submission(form, uploads, services.intake)
        after = do_freeze(conn, att.attempt_id, actor_id=user.user_id, request_id=request_id, expected_revision=revision,
                          **files)
        # L3 は出題の準備が保留になると、P2 を凍結したまま REVISING の Attempt を返す
        state_after = svc.get(after, "state")
        pending = state_after is not None and AttemptState(state_after) == AttemptState.REVISING
        if pending or submission is not None:
            current = attempts.get_attempt(conn, att.attempt_id)
            return _detail(req, conn, user, current, is_owner=True, is_prof=False,
                           notice=QUIZ_PENDING_NOTICE if pending else None,
                           intake=("Part 2", submission) if submission is not None else None)
    return Response.redirect(f"/ui/attempts/{att.attempt_id}")


@router.post("/ui/attempts/{attempt_id}/quiz")
@page
def submit_quiz(req: Request) -> Response:
    """2 問の答えを L4 に渡す。正誤・点数は UI で判定しない（採点は L5）。"""
    form = _form(req)
    request_id, revision = _mutation(form)
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = _load_attempt(conn, req, user)
        _require_owner(is_owner)
        if att.state != AttemptState.PREDICTING:
            raise StateConflict(f"変異の問題に答えられるのは PREDICTING だけ（今は {att.state.value}）")
        quiz = svc.for_ctx(req.ctx).quiz
        student_quiz = svc.require(quiz.student_quiz, "変異の問題の表示（L4 student_quiz）")
        submit = svc.require(quiz.submit_answers, "変異の問題の解答（L4 submit_answers）")
        body = {"answers": _answers_from_form(form, list(student_quiz(conn, att.attempt_id) or []))}
        # L4 は (応答, 再送か) を返す。UI は状態を読み直して表示するので、戻り値は使わない
        submit(conn, att.attempt_id, body, actor_id=user.user_id, request_id=request_id, expected_revision=revision)
    return Response.redirect(f"/ui/attempts/{att.attempt_id}")


def _answers_from_form(form: dict[str, list[str]], problems: list[Any]) -> list[dict]:
    """欄 p{slot}_q1・p{slot}_q2_{i}・p{slot}_q3・p{slot}_q4 を [{quiz_id, q1, q2, q3, q4}, ...]（slot 順）にする。

    L4 の submit_answers の本文 {"answers": [...]} の中身。値の正規化と検査は L4・L5 に任せ、
    ここでは形だけを作る（未入力は空文字のまま渡す）。
    """
    answers = []
    for problem in problems:
        slot, quiz_id = svc.get(problem, "slot"), svc.get(problem, "quiz_id")
        if not quiz_id:
            raise StateConflict("変異の問題に quiz_id がない")
        items = svc.get(svc.get(svc.get(problem, "q2") or {}, "format") or {}, "items") or []
        q4 = _one(form, f"p{slot}_q4")
        if len(q4) > views.MAX_REASON_CHARS:
            raise InvalidRequest(f"問題 {slot} の Q4 が長すぎる（{views.MAX_REASON_CHARS} 字まで）")
        answers.append({
            "quiz_id": str(quiz_id),
            "q1": _one(form, f"p{slot}_q1"),
            "q2": [_one(form, f"p{slot}_q2_{i}").strip() for i in range(len(items))],
            "q3": _one(form, f"p{slot}_q3"),
            "q4": q4,
        })
    return answers


# ---------------------------------------------------------------- 口頭・Q4・教授の枠・READY・FINAL（L5）

def _professor_attempt(req: Request, conn, user) -> Attempt:
    att, is_owner, is_prof = _load_attempt(conn, req, user)
    if not is_prof or is_owner:
        raise Forbidden("この操作はコースの教授だけができる")
    return att


@router.post("/ui/attempts/{attempt_id}/oral")
@page
def record_oral(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = _professor_attempt(req, conn, user)
        form = _form(req)
        request_id, revision = _mutation(form)
        do_record = svc.require(svc.for_ctx(req.ctx).grading.record_oral, "口頭の記録（L5 record_oral）")
        question = _one(form, "question_id")
        body = {
            "question_id": question,
            "clause_id": _one(form, "clause_id"),
            "question_variant_id": _one(form, "question_variant_id"),
            "target_spec_sha": _one(form, "target_spec_sha"),
            "target_code_sha": _one(form, "target_code_sha"),
            "target_student_test_sha": _one(form, "target_student_test_sha"),
            "parts": {name: _one(form, "part_" + name) for name, _ in views.ORAL_PARTS.get(question, ())},
            "memo": _one(form, "memo"),
            "mode": _one(form, "mode"),
        }
        do_record(conn, att.attempt_id, body, examiner_id=user.user_id, request_id=request_id,
                  expected_revision=revision, resolver=_resolver(req))
    return Response.redirect(f"/ui/attempts/{att.attempt_id}")


@router.post("/ui/attempts/{attempt_id}/quizzes/{quiz_id}/q4")
@page
def record_q4(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = _professor_attempt(req, conn, user)
        quiz_id = req.path_params["quiz_id"]
        owner = conn.execute("SELECT attempt_id FROM quizzes WHERE quiz_id=?", (quiz_id,)).fetchone()
        if owner is None or owner["attempt_id"] != att.attempt_id:
            raise NotFound("この Attempt の Quiz ではない")
        form = _form(req)
        request_id, revision = _mutation(form)
        services = svc.for_ctx(req.ctx)
        do_record = svc.require(services.grading.record_q4, "Q4 の採点（L5 record_q4）")
        body = {"q4_a": _one(form, "q4_a"), "q4_b": _one(form, "q4_b")}
        if _one(form, "answer_id"):
            body["answer_id"] = _one(form, "answer_id")
        do_record(conn, quiz_id, body, scored_by=user.user_id, request_id=request_id,
                  expected_revision=revision, machine_scorer=_machine_scorer(req, services))
    return Response.redirect(f"/ui/attempts/{att.attempt_id}")


@router.post("/ui/attempts/{attempt_id}/professor_inputs")
@page
def record_professor_inputs(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = _professor_attempt(req, conn, user)
        form = _form(req)
        request_id, revision = _mutation(form)
        do_record = svc.require(svc.for_ctx(req.ctx).grading.record_professor_inputs, "教授の枠の記録（L5）")
        body = {name: _one(form, name) for name, _, _, _ in views.PROFESSOR_FIELDS if _one(form, name)}
        do_record(conn, att.attempt_id, body, actor_id=user.user_id, request_id=request_id, expected_revision=revision)
    return Response.redirect(f"/ui/attempts/{att.attempt_id}")


def _grading_transition(req: Request, name: str, what: str) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att = _professor_attempt(req, conn, user)
        request_id, revision = _mutation(_form(req))
        func = svc.require(getattr(svc.for_ctx(req.ctx).grading, name), what)
        func(conn, att.attempt_id, actor_id=user.user_id, request_id=request_id, expected_revision=revision,
             resolver=_resolver(req), machine_inputs=_machine_inputs(req))
    return Response.redirect(f"/ui/attempts/{att.attempt_id}")


@router.post("/ui/attempts/{attempt_id}/ready")
@page
def mark_ready(req: Request) -> Response:
    return _grading_transition(req, "mark_ready", "READY への移行（L5 mark_ready）")


@router.post("/ui/attempts/{attempt_id}/finalize")
@page
def finalize(req: Request) -> Response:
    return _grading_transition(req, "finalize", "成績の確定（L5 finalize）")


@router.post("/ui/attempts/{attempt_id}/refresh_ready")
@page
def refresh_ready(req: Request) -> Response:
    """READY のまま成績を取り直す。READY でなければ L5 が 409 にする（revision は進まない）。"""
    return _grading_transition(req, "refresh_ready_request", "成績の取り直し（L5 refresh_ready）")


# ---------------------------------------------------------------- M9 バッチ（L5、教授だけ）

@router.post("/ui/exam_versions/{exam_version_id}/m9/batches")
@page
def run_m9_batch(req: Request) -> Response:
    """HTTP の POST /exam_versions/{id}/m9/batches と同じく L5 の run_batch を呼ぶ。

    隠し欄の request_id が冪等の鍵、revision がバッチの数（If-Match）に当たる。締切の検めは L5 に任せる。
    """
    with open_db(req) as conn:
        user = require_user(req, conn)
        ev_id = req.path_params["exam_version_id"]
        ev = conn.execute("SELECT course_id FROM exam_versions WHERE exam_version_id=?", (ev_id,)).fetchone()
        if ev is None or not attempts.is_course_professor(conn, ev["course_id"], user.user_id):
            raise Forbidden("M9 のバッチを走らせられるのは、このコースの教授だけ")
        form = _form(req)
        request_id, revision = _mutation(form)
        do_batch = svc.require(svc.for_ctx(req.ctx).grading.run_batch, "M9 バッチ（L5 run_batch）")
        cutoff = _one(form, "cutoff_jst").strip()
        if not cutoff:
            raise InvalidRequest("締切（cutoff_jst）を入れる")
        do_batch(conn, ev_id, cutoff, actor_id=user.user_id, request_id=request_id, expected_count=revision)
    back = _one(form, "back")
    return Response.redirect(back if back.startswith("/ui/attempts/") else "/ui/")
