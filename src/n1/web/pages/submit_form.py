"""コードとテストの提出フォーム（P1・P2 の凍結）と、取り込みの結果の表示。

提出の方法は、貼り付け、フォルダか ZIP のアップロード、GitHub の 3 つで、同時に使えるのは 1 つ（interfaces §9.8）。
貼り付けの上限は UI で先に検め、L3 の _text_files（件数・型）にも通す。1 ファイルの上限は intake の
1 ファイルの上限（256 KiB）にそろえる。合計は 4 欄（コード 1・テスト 3）のうち 3 欄分の 768 KiB にする。
アップロードがつながっていないとフォームは application/x-www-form-urlencoded で送り、非 ASCII の文字は
1 バイトが 3 文字（%XX）に膨らむ。最悪でも 4 欄 × 256 KiB × 3 = 3 MiB で、本文の上限（L1 の
Config.max_body_bytes、既定 12 MiB）に収まる。
アップロードと GitHub の上限と検査は L3 の intake が持つ（UI は理由をそのまま見せる）。
"""

from __future__ import annotations

from typing import Any

from n1.api.render import Raw, escape as e
from n1.web.components import advance_button, button as plain_button, hidden, not_connected
from n1.web.services import get
from n1.web.strings import t

SUBMISSION_CODE_FILE = "library_submission.py"
DEFAULT_TEST_FILE = "test_library_submission.py"
SUBMISSION_TEST_SLOTS = 3
MAX_SUBMISSION_FILE_BYTES = 256 * 1024
MAX_SUBMISSION_TOTAL_BYTES = 768 * 1024

SOURCE_KINDS = {"folder": "submit_source_folder", "zip": "submit_source_zip", "github": "submit_source_github"}


def stored_artifact_form(att: Any, request_id: str, *, action: str, next_page: str = "") -> str:
    """保存済みの生成物で凍結する操作（デモ用）。提出フォームとは別の <form> にし、その後ろに置く（§9.19）。

    request_id は提出フォームと別の値を渡す。進むボタンの見た目は使わない。
    """
    return (f'<form method="post" action="{e(action)}">'
            f'{hidden("request_id", request_id)}{hidden("revision", att.revision)}'
            f'{hidden("use_stored_artifact", "1")}'
            + (str(hidden("next", next_page)) if next_page else "")
            + f'<p>{plain_button(t("submit_demo_button"))}</p></form>')


def freeze_form(att: Any, request_id: str, *, demo_request_id: str, connected: bool,
                upload_connected: bool = False, github_connected: bool = False) -> Raw:
    """Part 1 の提出。仕様と判断ログは保存済みのものを使い、コードとテストはここで渡す。"""
    if not connected:
        return not_connected(t("submit_p1_what"))
    action = f"/ui/attempts/{att.attempt_id}/freeze"
    main = submission_form(
        att, request_id, action=action, intro=t("submit_p1_intro"), button=t("submit_p1_button"),
        upload_connected=upload_connected, github_connected=github_connected,
    )
    return Raw(str(main) + stored_artifact_form(att, demo_request_id, action=action))


def freeze_p2_form(att: Any, request_id: str, *, demo_request_id: str, connected: bool,
                   upload_connected: bool = False, github_connected: bool = False) -> Raw:
    if not connected:
        return not_connected(t("submit_p2_what"))
    action = f"/ui/attempts/{att.attempt_id}/freeze_p2"
    main = submission_form(
        att, request_id, action=action, intro=t("submit_p2_intro"), button=t("submit_p2_button"),
        upload_connected=upload_connected, github_connected=github_connected,
    )
    return Raw(str(main) + stored_artifact_form(att, demo_request_id, action=action))


def submission_form(att: Any, request_id: str, *, action: str, intro: str, button: str,
                    upload_connected: bool, github_connected: bool) -> Raw:
    """P1・P2 共通の提出フォーム。貼り付け、フォルダか ZIP、GitHub のうち 1 つを使う（§9.8）。

    アップロードがつながっていれば multipart/form-data で送る。つながっていなければ urlencoded のままにし、
    アップロードの欄は「未接続」と出す（L1 の multipart がないと本文を読めないため）。
    """
    kib = MAX_SUBMISSION_FILE_BYTES // 1024
    code_name = f'<span class="mono">{SUBMISSION_CODE_FILE}</span>'
    tests = []
    for i in range(1, SUBMISSION_TEST_SLOTS + 1):
        name = DEFAULT_TEST_FILE if i == 1 else ""
        tests.append(
            f'<p><label>{e(t("submit_test_name", n=i))} '
            f'<input type="text" name="test_name_{i}" value="{e(name)}" size="36" maxlength="64"></label><br>'
            f'<textarea name="test_body_{i}" rows="{8 if i == 1 else 3}" class="input mono" '
            f'aria-label="{e(t("submit_test_body", n=i))}"></textarea></p>'
        )
    paste = (
        f'<fieldset><legend>{e(t("submit_paste_legend"))}</legend>'
        f'<p class="hint">{t("submit_paste_hint", code=code_name, kib=kib, total=MAX_SUBMISSION_TOTAL_BYTES // 1024)}</p>'
        f'<p><label>{t("submit_code_label", code=code_name)}<br>'
        '<textarea name="code" rows="12" class="input mono"></textarea></label></p>'
        + "".join(tests) + '</fieldset>'
    )
    if upload_connected:
        upload = (
            f'<fieldset><legend>{e(t("submit_upload_legend"))}</legend>'
            f'<p class="hint">{t("submit_upload_hint", code=code_name)}</p>'
            f'<p><label>{e(t("submit_folder"))} <input type="file" name="folder" multiple webkitdirectory></label></p>'
            f'<p><label>{e(t("submit_zip"))} <input type="file" name="zip" accept=".zip,application/zip"></label></p>'
            '</fieldset>'
        )
    else:
        upload = (f'<fieldset><legend>{e(t("submit_upload_legend"))}</legend>'
                  f'{not_connected(t("submit_upload_what"))}</fieldset>')
    if github_connected:
        github = (
            f'<fieldset><legend>{e(t("submit_github_legend"))}</legend>'
            f'<p class="hint">{e(t("submit_github_hint"))}</p>'
            f'<p><label>{e(t("submit_github_url"))} <input type="url" name="github_url" size="48" maxlength="200" '
            'placeholder="https://github.com/owner/repo"></label></p>'
            f'<p><label>{e(t("submit_github_ref"))} <input type="text" name="github_ref" size="40" maxlength="200" '
            'placeholder="main"></label></p>'
            '</fieldset>'
        )
    else:
        github = (f'<fieldset><legend>{e(t("submit_github_legend"))}</legend>'
                  f'{not_connected(t("submit_github_what"))}</fieldset>')
    enctype = ' enctype="multipart/form-data"' if upload_connected else ""
    return Raw(
        f'<form method="post" action="{e(action)}"{enctype}>'
        f'{hidden("request_id", request_id)}{hidden("revision", att.revision)}'
        f'<p><a href="/ui/attempts/{e(att.attempt_id)}/{"submit" if "/freeze_p2" not in action else "again"}">'
        f'{e(t("submit_step_link"))}</a></p>'
        f'<p class="hint">{e(intro)}</p>'
        f'<p class="hint"><strong>{e(t("submit_one_method_head"))}</strong>{e(t("submit_one_method_body"))}</p>'
        + paste + upload + github +
        f'<p>{advance_button(button)}</p></form>'
    )


def intake_result(heading_phase: str, submission: Any) -> Raw:
    """取り込みの結果（§9.8）。コードとテストのファイルの一覧、skipped、取り込み元（GitHub の SHA など）。

    ファイルの本文は出さず、パスだけを出す。
    """
    code = sorted(get(submission, "code_files") or {})
    tests = sorted(get(submission, "test_files") or {})
    skipped = list(get(submission, "skipped") or [])
    source = get(submission, "source") or {}
    kind = get(source, "kind")
    kind_label = t(SOURCE_KINDS[kind]) if kind in SOURCE_KINDS else (kind or "—")
    rows = [f'<tr><th>{e(t("intake_source"))}</th><td>{e(kind_label)}</td></tr>']
    if kind == "github":
        rows.append(f'<tr><th>{e(t("intake_repo"))}</th><td class="mono">{e(get(source, "repo"))}</td></tr>')
        rows.append(f'<tr><th>{e(t("intake_ref"))}</th><td class="mono">{e(get(source, "ref"))}</td></tr>')
        rows.append(f'<tr><th>{e(t("intake_commit"))}</th><td class="mono">{e(get(source, "commit_sha"))}</td></tr>')
        rows.append(f'<tr><th>{e(t("intake_zip_sha"))}</th><td class="mono">{e(get(source, "zip_sha256"))}</td></tr>')
    elif kind == "zip":
        rows.append(f'<tr><th>{e(t("intake_zip_sha"))}</th><td class="mono">{e(get(source, "sha256"))}</td></tr>')

    def listing(paths: list[str]) -> str:
        if not paths:
            return "—"
        return "<ul>" + "".join(f'<li class="mono">{e(p)}</li>' for p in paths) + "</ul>"

    rows.append(f'<tr><th>{e(t("intake_code", n=len(code)))}</th><td>{listing(code)}</td></tr>')
    rows.append(f'<tr><th>{e(t("intake_tests", n=len(tests)))}</th><td>{listing(tests)}</td></tr>')
    rows.append(f'<tr><th>{e(t("intake_skipped", n=len(skipped)))}</th><td>{listing([str(p) for p in skipped])}</td></tr>')
    return Raw(f'<p>{e(t("intake_frozen_with", phase=heading_phase))}</p><table>' + "".join(rows) + '</table>')
