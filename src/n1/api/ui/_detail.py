"""Attempt の詳細画面を組み立てる道具（L6）。名前が _ で始まるので、ルーターとしては登録しない。

詳細画面は、学生の画面（仕様・提出・変更・Quiz）と教授の画面（採点・READY・FINAL）の部品を 1 枚に並べる。
状態ごとに出す部品の判定だけをここに置き、部品そのものは n1.web.pages の各ファイルが持つ。
"""

from __future__ import annotations

import json
from typing import Any

from n1.web.render import Raw, join_raw
from n1.api.router import Request, Response
from n1.api.ui import _common as common
from n1.api.ui.prof_data import rubric_of_current_request
from n1.api.ui.student_progress import done_stages
from n1.contracts import Attempt, AttemptState, N1Error
from n1.core.evidence import EvidenceError
from n1.web import services as svc
from n1.web import spec_compare, views
from n1.web.pages import common_stages
from n1.web.format import jst
from n1.web.ja_en import error_text
from n1.web.strings import t
from n1.web.views import e

INFRA_ERROR = "infra_error"
GATE_RESULT_KEYS = ("rules", "ruleset_version", "dictionary_version", "format_rate")


def quiz_pending_notice() -> str:
    return t("detail_quiz_pending_text")


def quiz_answers(conn, attempt_id: str) -> dict[str, Any]:
    """quiz_id ごとの最新の答え（Attempt の Quiz に限る）。"""
    rows = conn.execute(
        "SELECT a.answer_id, a.quiz_id, q.slot, a.q1, a.q2_json, a.q3_json, a.q4_text, a.submitted_at_utc"
        " FROM quiz_answers a JOIN quizzes q ON q.quiz_id=a.quiz_id"
        " WHERE q.attempt_id=? ORDER BY a.submitted_at_utc, a.created_at_utc",
        (attempt_id,),
    ).fetchall()
    return {r["quiz_id"]: r for r in rows}


def error_note(exc: N1Error) -> Raw:
    return Raw(f'<p class="not-connected">{e(error_text(exc.message))} ({e(exc.code)})</p>')


def p1_contract_infra_error(conn, attempt_id: str) -> str | None:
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


def p1_trace(conn, services: svc.Services, attempt_id: str) -> tuple[Any, str | None]:
    """L3 の p1_trace の結果と、読めなかったときの理由。未接続なら (None, None)。"""
    if services.grading.p1_trace is None:
        return None, None
    try:
        return services.grading.p1_trace(conn, attempt_id), None
    except N1Error as exc:
        return None, f"{error_text(exc.message)} ({exc.code})"
    except RuntimeError as exc:  # 証拠の Git を読めないとき（L5 の machine と同じ扱い）
        return None, str(exc)


def m9_form(conn, services: svc.Services, exam_version_id: str, request_id: str, *, back: str = "") -> Raw:
    grading = services.grading
    connected = grading.run_batch is not None and grading.batch_count is not None
    count = grading.batch_count(conn, exam_version_id) if connected else 0
    return views.m9_batch_form(exam_version_id, request_id, count, views.default_cutoff_jst(batch_count=count),
                               connected=connected, back=back)


def m9_parts(conn, services: svc.Services, att: Attempt, request_id: str) -> list[str]:
    """教授：この答案の M9 の区分と、ExamVersion のバッチ一覧・バッチを走らせるフォーム（L5 m9）。"""
    grading = services.grading
    title = t("panel_m9")
    if grading.classification is None or grading.list_batches is None:
        return [views.panel(title, views.not_connected(t("nc_m9")))]
    body = [f"<h3>{e(t('detail_m9_class'))}</h3>",
            str(views.m9_classification(grading.classification(conn, att.attempt_id)))]
    body.append(f"<h3>{e(t('detail_m9_batches'))}</h3>")
    body.append(str(views.m9_batches(grading.list_batches(conn, att.exam_version_id))))
    body.append(str(m9_form(conn, services, att.exam_version_id, request_id, back=f"/ui/attempts/{att.attempt_id}")))
    return [views.panel(title, Raw("".join(body)))]


def quiz_parts(conn, services: svc.Services, att: Attempt, request_id: str, *, is_owner: bool) -> list[str]:
    title = t("detail_quiz_panel")
    if not is_owner:
        if att.state == AttemptState.PREDICTING:
            return [views.panel(t("detail_quiz_panel_short"), Raw(f"<p>{e(t('detail_quiz_answering'))}</p>"))]
        return []
    if att.state == AttemptState.PREDICTING:
        if services.quiz.student_quiz is None:
            return [views.panel(title, views.not_connected(t("nc_quiz_show")))]
        problems = services.quiz.student_quiz(conn, att.attempt_id) or []
        return [views.panel(title, views.quiz_form(
            att, list(problems), request_id, submit_connected=services.quiz.submit_answers is not None))]
    submitted = sorted(quiz_answers(conn, att.attempt_id).values(), key=lambda r: r["slot"])
    return [views.panel(title, views.quiz_submitted(submitted))]


def professor_grading_parts(req: Request, conn, services: svc.Services, att: Attempt, request_id: str) -> list[str]:
    """教授：成績（grade_view 全体）、Quiz の Q4、口頭、教授の枠、READY・FINAL。値の判定は L5 に任せる。"""
    grading = services.grading
    state = att.state
    parts: list[str] = []
    view = None
    grade_title = t("detail_grade_prof")
    if not grading.view_connected:
        parts.append(views.panel(grade_title, views.not_connected(t("nc_grade"))))
    else:
        final = grading.final_grade(conn, att.attempt_id) if grading.final_grade is not None else None
        try:
            view = grading.grade_view(grading.current_grade(
                conn, att.attempt_id, resolver=common.resolver(req), machine_inputs=common.machine_inputs(req)))
            trace, trace_note = p1_trace(conn, services, att.attempt_id)
            parts.append(views.panel(grade_title, views.professor_grade(view, final, trace=trace, trace_note=trace_note,
                                                                    texts=stored_rule_texts(req, conn, att.attempt_id))))
        except N1Error as exc:
            parts.append(views.panel(grade_title, error_note(exc)))

    if state in common.ORAL_STATES:
        if view is not None:
            parts.append(views.panel(t("detail_quiz_scoring"), views.quiz_scoring(
                att, view, quiz_answers(conn, att.attempt_id), request_id, q4_connected=grading.record_q4 is not None)))
        oral_title = t("detail_oral")
        if grading.oral_card_view is None:
            parts.append(views.panel(oral_title, views.not_connected(t("nc_oral_card"))))
        else:
            try:
                card = grading.oral_card_view(conn, att.attempt_id, common.resolver(req))
                parts.append(views.panel(oral_title, views.oral_panel(
                    att, card, request_id, record_connected=grading.record_oral is not None)))
            except N1Error as exc:
                parts.append(views.panel(oral_title, error_note(exc)))

    if state != AttemptState.FINAL:
        slots_title = t("detail_prof_slots")
        if grading.record_professor_inputs is None:
            parts.append(views.panel(slots_title, views.not_connected(t("nc_prof_inputs"))))
        else:
            parts.append(views.panel(slots_title, views.professor_inputs_form(
                att, request_id, include_p2=state in common.P2_INPUT_STATES,
                rubric=rubric_of_current_request(att))))

    base = f"/ui/attempts/{att.attempt_id}"
    if state == AttemptState.ORAL_PENDING:
        body = (views.post_button(f"{base}/ready", request_id, att.revision,
                                  t("detail_ready_button"), t("detail_ready_hint"))
                if grading.mark_ready is not None else views.not_connected(t("nc_ready")))
        parts.append(views.panel(t("detail_ready"), body))
    if state == AttemptState.READY:
        body = (views.post_button(f"{base}/refresh_ready", request_id, att.revision,
                                  t("detail_refresh_button"), t("detail_refresh_hint"))
                if grading.refresh_ready_request is not None else views.not_connected(t("nc_refresh")))
        parts.append(views.panel(t("detail_refresh"), body))
        body = (views.post_button(f"{base}/finalize", request_id, att.revision,
                                  t("detail_finalize_button"), t("detail_finalize_hint"))
                if grading.finalize is not None else views.not_connected(t("nc_finalize")))
        parts.append(views.panel(t("detail_finalize"), body))
    if state in (AttemptState.READY, AttemptState.FINAL):
        parts.extend(m9_parts(conn, services, att, request_id))
    return parts


def read_spec(req: Request, git_ref: str) -> dict | str:
    try:
        data = req.ctx.evidence.read(git_ref, "spec.json")
        return json.loads(data.decode("utf-8"))
    except (EvidenceError, ValueError, UnicodeDecodeError):
        return t("detail_spec_unreadable")


def working_spec(conn, services: svc.Services, att: Attempt, stored: dict) -> dict | None:
    if services.spec.latest_spec is not None:
        spec = services.spec.latest_spec(conn, att.attempt_id)
        if isinstance(spec, dict):
            return spec
    for phase in ("P1", "DRAFT0") if att.state == AttemptState.REVISING else ("DRAFT0",):
        if isinstance(stored.get(phase), dict):
            return stored[phase]
    return None


def latest_gate(conn, attempt_id: str) -> dict | None:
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


def stored_rule_texts(req: Request, conn, attempt_id: str) -> dict[str, str]:
    """保存済みの Part 1 の仕様から {決まりの番号: 短い文}。学生が自分で振った番号なので、台帳の番号と同じ意味とは限らない。読めなければ空（画面は番号だけを出す）。"""
    snap = conn.execute("SELECT git_ref FROM snapshots WHERE attempt_id=? AND phase='P1'", (attempt_id,)).fetchone()
    spec = read_spec(req, snap["git_ref"]) if snap is not None else None
    return spec_compare.rule_texts(spec) if isinstance(spec, dict) else {}


def version_compare_view(stored_specs: dict) -> Raw:
    """保存済みの Part 1 と Part 2 の仕様を比べる。2 つがそろっていないとき、読めない版があるときの表示も返す。"""
    if not stored_specs:
        return views.version_compare(None, missing="none")
    p1, p2 = stored_specs.get("P1"), stored_specs.get("P2")
    if p1 is None or p2 is None:  # 比べる 2 つがそろっていない。今ある版の名前を出す
        return views.version_compare(None, missing="single",
                                     saved=", ".join(views.phase_label(phase) for phase in stored_specs))
    if not isinstance(p1, dict) or not isinstance(p2, dict):
        return views.version_compare(None, missing="unreadable")
    return views.version_compare(spec_compare.compare_specs(p1, p2),
                                 before=views.phase_label("P1"), after=views.phase_label("P2"))


def artifacts(conn, attempt_id: str) -> list:
    return conn.execute(
        "SELECT provider, artifact_sha, is_replay, created_at_utc FROM generation_artifacts WHERE attempt_id=? ORDER BY created_at_utc",
        (attempt_id,),
    ).fetchall()


def detail(req: Request, conn, user, att: Attempt, *, is_owner: bool, is_prof: bool, gate_live: Any = None,
           spec_override: dict | None = None, generated: Any = None, notice: str | None = None,
           intake: tuple[str, Any] | None = None) -> Response:
    services = svc.for_ctx(req.ctx)
    viewer_role = "student" if is_owner else "professor"
    snaps = conn.execute(
        "SELECT snapshot_id, phase, spec_sha, code_sha, student_test_sha, git_ref, created_at_utc"
        " FROM snapshots WHERE attempt_id=? ORDER BY created_at_utc, phase",
        (att.attempt_id,),
    ).fetchall()
    stored_specs = {s["phase"]: read_spec(req, s["git_ref"]) for s in snaps}
    for_professor = is_prof and not is_owner

    parts: list[str] = []
    if is_owner:
        parts.append(common_stages.lead(t(
            "student_detail_lead_final" if att.state == AttemptState.FINAL else "student_detail_lead")))
    parts.append(str(views.attempt_summary(att, viewer_role=viewer_role,
                                           done=done_stages(req, conn, att) if is_owner else None)))
    if is_owner:
        parts.append(str(views.stage_entry(att.attempt_id, att.state.value)))
    if intake is not None:
        phase_label, submission = intake
        parts.append(views.panel(t("detail_intake_result", phase=phase_label),
                                 views.intake_result(phase_label, submission)))
    request_id = common.new_request_id()
    state = att.state

    # DRAFT：初稿の編集と保存（本人だけ）
    if state == AttemptState.DRAFT:
        if is_owner:
            parts.append(views.panel(t("detail_draft_write"), views.draft_form(att, request_id)))
        else:
            parts.append(views.panel(t("detail_draft"), Raw(f"<p>{e(t('detail_draft_not_saved'))}</p>")))

    # AUTHORING / REVISING：仕様の編集、形式ゲート、生成
    if state in common.GENERATION_STATES:
        if is_owner:
            spec = spec_override if spec_override is not None else working_spec(conn, services, att, stored_specs)
            parts.append(views.panel(
                t("detail_spec_edit_p1") if state == AttemptState.AUTHORING else t("detail_spec_edit_p2"),
                views.spec_editor(
                    att, spec, request_id,
                    gate_connected=services.spec.gate_connected,
                    save_connected=services.spec.save_spec is not None,
                    generate_connected=services.spec.generate is not None,
                ),
            ))
        gate_parts = []
        if gate_live is not None:
            gate_parts.append(str(views.gate_panel(gate_live, heading=t("detail_gate_live"), for_professor=for_professor)))
        latest = latest_gate(conn, att.attempt_id)
        if latest is not None:
            gate_parts.append(str(views.gate_panel(
                latest, heading=t("detail_gate_latest", when=jst(latest["created_at_utc"])), for_professor=for_professor)))
        if not gate_parts:
            gate_parts.append(str(views.not_connected(t("nc_gate"))) if not services.spec.gate_connected
                              else f'<p class="hint">{e(t("detail_gate_not_run"))}</p>')
        parts.append(views.panel(t("detail_gate"), Raw("".join(gate_parts))))
        parts.append(views.panel(t("detail_codegen"), views.generation_panel(
            artifacts=artifacts(conn, att.attempt_id), generated=generated,
            connected=services.spec.generate is not None, allowed=True,
        )))
        intake_flags = {"upload_connected": services.intake.upload_connected,
                        "github_connected": services.intake.github_connected}
        if state == AttemptState.AUTHORING and is_owner:
            parts.append(views.panel(t("detail_freeze_p1"), views.freeze_form(
                att, request_id, demo_request_id=common.new_request_id(),
                connected=services.spec.freeze is not None, **intake_flags)))
        if state == AttemptState.REVISING and any(s["phase"] == "P2" for s in snaps):
            # P2 は凍結済みだが REVISING のまま＝L3 が出題の準備を保留にした（audit に quiz.pending）
            parts.append(views.panel(t("detail_quiz_pending_title"), Raw(f"<p>{e(quiz_pending_notice())}</p>")))
        if state == AttemptState.REVISING and is_owner:
            parts.append(views.panel(t("detail_freeze_p2"), views.freeze_p2_form(
                att, request_id, demo_request_id=common.new_request_id(),
                connected=services.spec.freeze_p2 is not None, **intake_flags)))

    # FROZEN：公開待ち
    if state == AttemptState.FROZEN:
        if for_professor:
            parts.append(views.panel(t("panel_release"), Raw(f"<p>{t('detail_release_prof_note')}</p>")))
        else:
            parts.append(views.panel(t("detail_card"), Raw(f"<p>{e(t('detail_frozen_wait'))}</p>")))

    # FROZEN 以降：P1 契約の Run が infra_error なら準備保留（凍結は済み。L3 は infra_error でも凍結を進める）
    if state in common.GRADING_STATES:
        infra = p1_contract_infra_error(conn, att.attempt_id)
        if infra is not None:
            parts.append(views.panel(t("detail_p1_pending"), views.p1_contract_pending(
                for_professor=for_professor, infra_reason=infra)))

    # CHANGE_OPEN 以降：カードと予測
    if state in common.CHANGE_VISIBLE_STATES:
        body = f'<p><a href="/ui/attempts/{e(att.attempt_id)}/change">{e(t("detail_open_card"))}</a></p>'
        pred = conn.execute(
            "SELECT change_set_json, keep_set_json, submitted_at_utc FROM predictions WHERE attempt_id=? ORDER BY submitted_at_utc LIMIT 1",
            (att.attempt_id,),
        ).fetchone()
        if pred is not None:
            body += f"<h3>{e(t('detail_submitted_prediction'))}</h3>" + str(views.prediction_summary(pred, stored_rule_texts(req, conn, att.attempt_id), own=is_owner))
        elif state == AttemptState.CHANGE_OPEN:
            body += f'<p class="hint">{e(t("detail_prediction_hint"))}</p>'
        parts.append(views.panel(t("detail_card_and_prediction"), Raw(body)))

    # PREDICTING 以降：変異の問題、口頭、成績（判定と計算は L4・L5）
    if state in common.QUIZ_VISIBLE_STATES:
        parts.extend(quiz_parts(conn, services, att, request_id, is_owner=is_owner))
    if for_professor and state in common.GRADING_STATES:
        parts.extend(professor_grading_parts(req, conn, services, att, request_id))
    if is_owner:
        final = services.grading.final_grade(conn, att.attempt_id) if services.grading.final_grade is not None else None
        parts.append(views.panel(t("detail_grade"), views.student_grade(state.value, final)))

    # 実行の記録（偽の実行は明示する）
    runs = conn.execute(
        "SELECT purpose, phase, status, result_json, created_at_utc FROM runs WHERE attempt_id=? ORDER BY created_at_utc",
        (att.attempt_id,),
    ).fetchall()
    if not for_professor:
        # P1 の snapshot に付く p2_contract は、教授の比較用（interfaces §9.17）。学生には出さない
        runs = [r for r in runs if not (r["purpose"] == "p2_contract" and r["phase"] == "P1")]
    if runs:
        parts.append(views.panel(t("detail_runs"), views.runs_table(runs)))

    # 版の比較（変わった決まりだけ）、版の一覧、初稿・凍結版の並列表示（折りたたみ）
    parts.append(views.panel(t("vc_title"), version_compare_view(stored_specs)))
    parts.append(views.panel(t("detail_snapshots"), views.snapshots_table(snaps)))
    labelled = [(t("detail_spec_of", phase=views.phase_label(phase)), spec) for phase, spec in stored_specs.items()]
    if labelled:
        parts.append(f'<details class="panel card full-versions" data-vc-full><summary>{e(t("vc_full"))}</summary>'
                     f'{views.spec_views(labelled)}</details>')

    title = t("student_detail_title")
    return common.html_response(title, join_raw(parts), user=user, notice=notice)
