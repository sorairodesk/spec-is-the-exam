"""学生の画面 1・2・5 段階目（Submit your repo、It runs、Submit again）の表示。

確かめていない項目は成功と表示しない。ここで「Checked」と出すのは、呼び出し側が事実として渡したものだけ。
"""

from __future__ import annotations

import json
from typing import Any

from n1.api.render import escape as e
from n1.web.components import (advance_button, button, card, card_rows, field_label, hidden, kv_table, link_button,
                               not_connected, status_badge, text_input, textarea)
from n1.web.pages.student_spec import SPEC_FIELDS, _spec_text, _table_text
from n1.web.pages.submit_form import stored_artifact_form
from n1.web.format import jst, short
from n1.web.strings import t

MAIN_BRANCH = "main"

CHECKED, NOT_CHECKED, FAILED = "checked", "not_checked", "failed"
BADGE_KIND = {CHECKED: "ok", NOT_CHECKED: "na", FAILED: "bad"}
BADGE_TEXT = {CHECKED: "submit_runs_ok", NOT_CHECKED: "submit_runs_not_checked", FAILED: "submit_runs_failed"}


def deadline_line(att: Any) -> str:
    text = jst(att.deadline_utc) if att.deadline_utc else t("submit_no_deadline")
    return f'<p class="submit-deadline"><span>{e(t("submit_deadline"))}</span> <strong>{e(text)}</strong></p>'


def _file_input(name: str, label: str, extra: str = "") -> str:
    return (f'<label class="field" for="submit-{e(name)}">{e(label)}</label>'
            f'<input id="submit-{e(name)}" type="file" name="{e(name)}"{extra}>')


def source_fields(*, upload_connected: bool, github_connected: bool) -> str:
    """GitHub の URL とブランチ、フォルダ・ZIP の欄（どれか 1 つだけを使う）。"""
    parts = []
    if github_connected:
        parts.append(
            f'<label class="field" for="submit-url">{e(t("submit_repo_url"))}</label>'
            + text_input("github_url", kind="url", size=48, maxlength=200, placeholder="https://github.com/owner/repo",
                         aria_label=t("submit_repo_url")).replace("<input ", '<input id="submit-url" ', 1)
            + f'<label class="field" for="submit-ref">{e(t("submit_repo_branch"))}</label>'
            + text_input("github_ref", value=MAIN_BRANCH, size=24, maxlength=200,
                         aria_label=t("submit_repo_branch")).replace("<input ", '<input id="submit-ref" ', 1))
    else:
        parts.append(str(not_connected(t("submit_repo_url"))))
    if upload_connected:
        parts.append(f'<p class="hint">{e(t("submit_repo_or"))}</p>'
                     + _file_input("folder", t("submit_repo_folder"), " multiple webkitdirectory")
                     + _file_input("zip", t("submit_repo_zip"), ' accept=".zip,application/zip"'))
    return "".join(parts)


def prereq_card(att: Any, request_id: str, prereq: dict) -> str:
    """提出の前に書くもの。L5 は凍結後の記述と判断を受け付けないので、提出の前の 1 段階目に置く。

    prereq は {"stack_done": 選定理由を書いたか, "decisions": P1 の判断の件数}。
    """
    attempt = e(att.attempt_id)
    stack_badge = (status_badge("ok", t("submit_prereq_written")) if prereq.get("stack_done")
                   else status_badge("na", t("submit_prereq_not_written")))
    stack = (f'<h2>{e(t("submit_prereq_stack"))}</h2><p>{stack_badge}</p>'
             + link_button(t("submit_prereq_stack_link"), f"/ui/attempts/{attempt}/stack"))
    count = int(prereq.get("decisions") or 0)
    decision_badge = (status_badge("ok", t("submit_prereq_decisions_n", n=count)) if count
                      else status_badge("na", t("submit_prereq_decisions_none")))
    form = (f'<form method="post" action="/ui/attempts/{attempt}/decision">'
            f'{hidden("request_id", request_id)}{hidden("revision", att.revision)}'
            f'<label class="field" for="decision-reason">{e(t("submit_decision_reason"))}</label>'
            + textarea("reason", rows=3, field_id="decision-reason", maxlength=4000)
            + f'<label class="field" for="decision-alt">{e(t("submit_decision_alternative"))}</label>'
            + textarea("rejected_alternative", rows=2, field_id="decision-alt", maxlength=4000)
            + f'<label class="field" for="decision-cost">{e(t("submit_decision_cost"))}</label>'
            + textarea("cost", rows=2, field_id="decision-cost", maxlength=4000)
            + f'<p>{button(t("submit_decision_save"))}</p></form>')
    decisions = f'<h2>{e(t("submit_prereq_decisions"))}</h2><p>{decision_badge}</p>{form}'
    return card(stack) + card(decisions)


def repo_page(att: Any, request_id: str, *, demo_request_id: str, can_submit: bool, connected: bool,
              upload_connected: bool, github_connected: bool, submitted: bool, prereq: dict | None = None) -> str:
    """1 段階目。提出できるときはフォーム、済んでいるときは結果への道。"""
    head = f'<h1>{e(t("submit_repo_title"))}</h1>{deadline_line(att)}'
    attempt = e(att.attempt_id)
    if submitted:
        body = card(f'<p>{status_badge("ok", t("submit_repo_done"))}</p>'
                    + link_button(t("submit_repo_see_runs"), f"/ui/attempts/{attempt}/runs"))
        return head + body
    if not can_submit:
        body = card(f'<p>{status_badge("na", t("submit_repo_not_open"))}</p>'
                    + link_button(t("submit_repo_back"), f"/ui/attempts/{attempt}"))
        return head + body
    if not connected:
        return head + card(str(not_connected(t("submit_repo_what"))))
    enctype = ' enctype="multipart/form-data"' if upload_connected else ""
    form = (f'<form method="post" action="/ui/attempts/{attempt}/freeze"{enctype}>'
            f'{hidden("request_id", request_id)}{hidden("revision", att.revision)}{hidden("next", "runs")}'
            + source_fields(upload_connected=upload_connected, github_connected=github_connected)
            + f'<p>{advance_button(t("submit_repo_button"))}</p></form>')
    demo = stored_artifact_form(att, demo_request_id, action=f"/ui/attempts/{att.attempt_id}/freeze",
                                next_page="runs")
    out = head + (prereq_card(att, request_id, prereq) if prereq is not None else "")
    return out + card(form) + card(demo)


def run_row(label: str, status: str, detail: str = "") -> str:
    """1 行：項目名、状態の札、補足。status は CHECKED・NOT_CHECKED・FAILED。"""
    badge = status_badge(BADGE_KIND[status], t(BADGE_TEXT[status]))
    extra = f' <span class="submit-detail">{e(detail)}</span>' if detail else ""
    return f'<span class="submit-run-name">{e(label)}</span> {badge}{extra}'


def static_row(label: str, found: bool | None, yes_key: str, no_key: str) -> str:
    """justfile の静的な確認の 1 行。found が None なら確かめていない（Not checked）。実行した結果ではない。"""
    if found is None:
        return run_row(label, NOT_CHECKED)
    kind, text = ("ok", t(yes_key)) if found else ("bad", t(no_key))
    return f'<span class="submit-run-name">{e(label)}</span> {status_badge(kind, text)}'


def runs_page(att: Any, facts: dict | None) -> str:
    """2 段階目。facts は runs_facts() の結果。None は P1 をまだ提出していない。"""
    head = f'<h1>{e(t("submit_runs_title"))}</h1>'
    if facts is None:
        body = card(f'<p>{status_badge("na", t("submit_runs_not_submitted"))}</p>'
                    + link_button(t("submit_runs_go_submit"), f"/ui/attempts/{e(att.attempt_id)}/submit"))
        return head + body
    rows = [
        run_row(t("submit_runs_branch"), facts["branch"], facts["branch_detail"]),
        static_row(t("submit_runs_justfile"), facts.get("justfile"), "submit_runs_found", "submit_runs_not_found"),
        static_row(t("submit_runs_recipe_setup"), facts.get("recipe_setup"),
                   "submit_runs_defined_static", "submit_runs_missing"),
        static_row(t("submit_runs_recipe_run"), facts.get("recipe_run"),
                   "submit_runs_defined_static", "submit_runs_missing"),
        run_row(t("submit_runs_setup"), NOT_CHECKED),
        run_row(t("submit_runs_run"), NOT_CHECKED),
        run_row(t("submit_runs_contract"), facts["contract"], facts["contract_detail"]),
    ]
    out = head + card(card_rows(rows))
    if facts["commit"]:
        out += card(str(kv_table([(t("submit_runs_commit"), f'<span class="mono">{e(facts["commit"])}</span>')])))
    return out


def runs_facts(source: dict | None, contract_run: Any) -> dict:
    """確かめた事実だけを表の形にする。source は submission_source.json、contract_run は runs の行（なければ None）。

    just setup・just run は、まだ実行する仕組みがないので呼び出し側でも常に Not checked にする。
    """
    source = source if isinstance(source, dict) else {}
    kind, ref = source.get("kind"), source.get("ref")
    if kind == "github" and ref == MAIN_BRANCH:
        branch, branch_detail = CHECKED, ""
    elif kind == "github":
        branch, branch_detail = FAILED, t("submit_runs_other_branch", ref=str(ref)[:64])
    else:
        branch, branch_detail = NOT_CHECKED, ""
    commit = source.get("commit_sha") if kind == "github" else None
    contract, contract_detail = NOT_CHECKED, ""
    if contract_run is not None:
        status, runner = contract_run["status"], _runner_of(contract_run["result_json"])
        if runner == "fake":
            contract, contract_detail = NOT_CHECKED, t("submit_runs_fake")
        elif status == "ok":
            contract, contract_detail = CHECKED, runner or ""
        elif status == "infra_error":
            contract, contract_detail = FAILED, t("submit_runs_infra")
        else:
            contract, contract_detail = FAILED, str(status)
    jf = source.get("justfile")
    recipes = source.get("recipes")
    recipes = recipes if isinstance(recipes, dict) else {}
    return {"justfile": jf if isinstance(jf, bool) else None,
            "recipe_setup": _flag(recipes.get("setup")), "recipe_run": _flag(recipes.get("run")),
            "branch": branch, "branch_detail": branch_detail,
            "commit": short(commit, 40) if isinstance(commit, str) else "",
            "contract": contract, "contract_detail": contract_detail}


def _flag(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _runner_of(result_json: Any) -> str:
    try:
        data = json.loads(result_json or "")
    except (TypeError, ValueError):
        return ""
    runner = data.get("runner") if isinstance(data, dict) else None
    return runner if isinstance(runner, str) else ""


def spec_card(att: Any, request_id: str, spec: dict | None, *, save_connected: bool) -> str:
    """P2 の仕様の保存（REVISING）。5 欄と欄の中の表を、保存済みの値で埋めて送る（表を空で送ると消えるため）。"""
    attempt = e(att.attempt_id)
    if not save_connected:
        return card(f'<h2>{e(t("submit_again_spec"))}</h2>{not_connected(t("submit_again_spec"))}')
    parts = [f'<h2>{e(t("submit_again_spec"))}</h2>',
             f'<form method="post" action="/ui/attempts/{attempt}/spec">',
             hidden("request_id", request_id), hidden("revision", att.revision), hidden("next", "again")]
    for key, label_key, tables in SPEC_FIELDS:
        label = t(label_key)
        parts.append(field_label(label, f"again-{key}"))
        parts.append(textarea(key, value=_spec_text(spec, key), rows=3, field_id=f"again-{key}"))
        for tkey, tlabel_key in tables:
            parts.append(field_label(f"{label}: {t(tlabel_key)}", f"again-{tkey}"))
            parts.append(textarea(tkey, value=_table_text(spec, tkey), rows=3, field_id=f"again-{tkey}", mono=True))
    revision = (spec or {}).get("revision")
    revision = revision if isinstance(revision, dict) else {}
    parts.append(field_label(t("spec_revision_note"), "again-note"))
    parts.append(textarea("revision_note", value=str(revision.get("note") or ""), rows=2, field_id="again-note"))
    parts.append(f'<p>{button(t("submit_again_spec_button"))}</p></form>')
    return card("".join(parts))


def again_page(att: Any, request_id: str, *, demo_request_id: str, code_open: bool, code_connected: bool, slides_open: bool,
               slides_connected: bool, slides: dict | None, upload_connected: bool, github_connected: bool,
               spec: dict | None = None, spec_open: bool = False, spec_connected: bool = True,
               ticket_missing: bool = False, code_done: bool = False) -> str:
    """5 段階目。code_done は P2 のコードを提出（凍結）済みであること。P2 の仕様、main の再提出（P2）、発表用スライドの PDF。変更票が先（interfaces §9.10）。"""
    attempt = e(att.attempt_id)
    head = f'<h1>{e(t("submit_again_title"))}</h1>{deadline_line(att)}'
    spec_block = spec_card(att, request_id, spec, save_connected=spec_connected) if spec_open else ""

    # コード
    if code_open and ticket_missing:
        code = (f'<h2>{e(t("submit_again_code"))}</h2>'
                f'<p><a class="btn btn-advance" href="/ui/attempts/{attempt}/ticket">{e(t("student_ticket_link"))}</a></p>')
    elif not code_open and code_done:
        code = f'<h2>{e(t("submit_again_code"))}</h2><p>{status_badge("ok", t("submit_repo_done"))}</p>'
    elif not code_open:
        code = f'<h2>{e(t("submit_again_code"))}</h2><p>{status_badge("na", t("submit_repo_not_open"))}</p>' \
               f'<p class="hint">{e(t("submit_again_code_state"))}</p>'
    elif not code_connected:
        code = f'<h2>{e(t("submit_again_code"))}</h2>{not_connected(t("submit_again_code"))}'
    else:
        enctype = ' enctype="multipart/form-data"' if upload_connected else ""
        code = (f'<h2>{e(t("submit_again_code"))}</h2>'
                f'<form method="post" action="/ui/attempts/{attempt}/freeze_p2"{enctype}>'
                f'{hidden("request_id", request_id)}{hidden("revision", att.revision)}{hidden("next", "again")}'
                + source_fields(upload_connected=upload_connected, github_connected=github_connected)
                + f'<p>{advance_button(t("submit_again_code_button"))}</p></form>'
                + stored_artifact_form(att, demo_request_id, action=f"/ui/attempts/{att.attempt_id}/freeze_p2",
                                       next_page="again"))

    # スライド
    slides_body = f'<h2>{e(t("submit_again_slides"))}</h2>'
    if slides is not None:
        slides_body += (f'<p>{status_badge("ok", t("submit_repo_done"))} '
                        f'{e(t("submit_again_slides_done", when=jst(slides.get("uploaded_at")), size=slides.get("size")))}</p>'
                        + str(kv_table([(t("submit_again_slides_sha"),
                                         f'<span class="mono">{e(slides.get("sha256"))}</span>')])))
    else:
        slides_body += f'<p class="hint">{e(t("submit_again_slides_none"))}</p>'
    if not slides_open:
        slides_body += f'<p>{status_badge("na", t("submit_again_slides_closed"))}</p>'
    elif not slides_connected:
        slides_body += str(not_connected(t("submit_again_slides_what")))
    else:
        slides_body += (f'<form method="post" action="/ui/attempts/{attempt}/slides" enctype="multipart/form-data">'
                        f'{hidden("request_id", request_id)}{hidden("revision", att.revision)}'
                        + _file_input("slides", t("submit_again_slides_file"), ' accept=".pdf,application/pdf"')
                        + f'<p>{advance_button(t("submit_again_slides_button"))}</p></form>')
    return head + spec_block + card(code) + card(slides_body)

