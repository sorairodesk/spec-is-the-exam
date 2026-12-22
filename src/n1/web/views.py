"""HTML の組み立て（L6）。値はすべて escape を通し、組み立て済みの断片だけを Raw にする。

学生向けの画面に出すものは、ここで許可リストに載せた項目だけにする。L3・L4 の戻り値や DB の JSON を
そのまま流さない（非公開の期待値・鍵・職員用の資産・YES/NO の区別を出さないため。設計 §3.2・§5.1）。
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path
from typing import Any, Iterable

from n1.api.render import Raw, escape as e, join_raw, render_file
from n1.web.services import NOT_CONNECTED, get

TEMPLATES = Path(__file__).resolve().parent / "templates"
STATIC = Path(__file__).resolve().parent / "static"

JST = datetime.timezone(datetime.timedelta(hours=9), "JST")

STATE_ORDER = ["DRAFT", "AUTHORING", "FROZEN", "CHANGE_OPEN", "REVISING", "PREDICTING", "ORAL_PENDING", "READY", "FINAL"]
STATE_LABELS = {
    "DRAFT": "初稿前",
    "AUTHORING": "作成中（Part 1）",
    "FROZEN": "凍結（Part 1 提出済み）",
    "CHANGE_OPEN": "変更カード公開",
    "REVISING": "改訂中（Part 2）",
    "PREDICTING": "変異の問題",
    "ORAL_PENDING": "口頭待ち",
    "READY": "確定待ち",
    "FINAL": "確定",
}

# 5 欄（interfaces §2）と、欄の中に出す表
SPEC_FIELDS = [
    ("purpose", "目的", []),
    ("io", "公開 I/O", [("io_defs", "I/O 定義の表")]),
    ("classes", "クラスと責務", [("classes_def", "クラスの表"), ("terms", "用語の表")]),
    ("acceptance", "受け入れ条件", [("requirements", "要件の表"), ("acceptance_criteria", "受け入れ条件（AC）の表"), ("trace", "対応表（要件→AC→実装→テスト）")]),
    ("tradeoffs", "トレードオフ", [("out_of_scope", "作らない範囲"), ("tradeoff_items", "選択・別案・代償の表")]),
]
SPEC_TABLES = [name for _, _, tables in SPEC_FIELDS for name, _ in tables]

GATE_STATUS = {
    "pass": ("○", "pass", "status-pass"),
    "flag": ("△", "flag（要確認。減点ではない）", "status-flag"),
    "missing": ("×", "missing", "status-missing"),
    "na": ("－", "N/A", "status-na"),
}


# ---------------------------------------------------------------- 小物

def jst(utc_text: str | None) -> str:
    """UTC の ISO 8601 を JST で表示する（保存は UTC のまま。interfaces 冒頭）。"""
    if not utc_text:
        return "—"
    try:
        value = datetime.datetime.fromisoformat(utc_text.replace("Z", "+00:00"))
    except ValueError:
        return utc_text
    if value.tzinfo is None:
        value = value.replace(tzinfo=datetime.timezone.utc)
    return value.astimezone(JST).strftime("%Y-%m-%d %H:%M JST")


def hidden(name: str, value: Any) -> str:
    return f'<input type="hidden" name="{e(name)}" value="{e(value)}">'


def not_connected(what: str) -> Raw:
    return Raw(f'<p class="not-connected">{e(what)}：{e(NOT_CONNECTED)}</p>')


def short(sha: str | None, n: int = 12) -> str:
    return (sha or "")[:n] or "—"


def pretty_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True)


# ---------------------------------------------------------------- 枠

def layout(title: str, main: Raw, *, user: Any = None, notice: str | None = None) -> str:
    return render_file(
        TEMPLATES / "base.html",
        title=title,
        user_bar=user_bar(user),
        notice=Raw(f'<p class="notice" role="status">{e(notice)}</p>') if notice else Raw(""),
        main=main,
    )


def user_bar(user: Any) -> Raw:
    if user is None:
        return Raw('<span class="user"><a href="/ui/login">ログイン</a></span>')
    role_label = "教授" if user.role == "professor" else "学生"
    other = "student" if user.role == "professor" else "professor"
    other_label = "学生" if other == "student" else "教授"
    return Raw(
        '<span class="user">'
        f'<span>{e(user.display_name)}（{e(role_label)}）</span>'
        f'<form class="inline" method="post" action="/ui/switch">{hidden("role", other)}'
        f'<button type="submit">{e(other_label)}の画面へ切り替え</button></form>'
        '<form class="inline" method="post" action="/ui/logout"><button type="submit">ログアウト</button></form>'
        '</span>'
    )


def login_page() -> Raw:
    return Raw(
        '<section class="panel">'
        '<p>合成デモです。ログインするたびに、新しい合成コース（教授1人・学生1人・Attempt 1件）を作ります。'
        'ほかの訪問者のコースには入れません。</p>'
        '<div class="side-by-side">'
        '<form method="post" action="/ui/login"><h2>学生の入口</h2>'
        f'{hidden("role", "student")}<button type="submit">学生としてログイン</button></form>'
        '<form method="post" action="/ui/login"><h2>教授の入口</h2>'
        f'{hidden("role", "professor")}<button type="submit">教授としてログイン</button></form>'
        '</div></section>'
    )


ERROR_TITLES = {
    401: "ログインが必要です",
    403: "この操作の権限がありません",
    404: "見つかりません",
    409: "今の状態ではこの操作はできません",
    422: "入力を受け付けられません",
    503: "この機能はまだつながっていません",
}


def error_body(status: int, code: str, message: str) -> Raw:
    parts = [
        '<section class="panel" role="alert">',
        f'<p>{e(message)}</p>',
        f'<p class="error-code">HTTP {e(status)} / {e(code)}</p>',
    ]
    if status == 401:
        parts.append('<p><a href="/ui/login">ログイン画面へ</a></p>')
    elif status == 409:
        parts.append('<p>画面を開き直して、今の状態と版（revision）を確かめてください。</p>')
    parts.append('<p><a href="/ui/">Attempt の一覧へ戻る</a></p></section>')
    return join_raw(parts)


def state_steps(state: str) -> Raw:
    index = STATE_ORDER.index(state) if state in STATE_ORDER else -1
    items = []
    for i, name in enumerate(STATE_ORDER):
        if i == index:
            items.append(f'<li class="current" aria-current="step">▶ {e(name)}（現在）</li>')
        elif i < index:
            items.append(f'<li class="done">✓ {e(name)}</li>')
        else:
            items.append(f'<li>{e(name)}</li>')
    return Raw('<ol class="steps" aria-label="Attempt の状態">' + "".join(items) + "</ol>")


# ---------------------------------------------------------------- 一覧

def attempt_rows(rows: Iterable[Any], *, show_student: bool) -> Raw:
    head = "<tr><th>Attempt</th>" + ("<th>学生</th>" if show_student else "") + "<th>状態</th><th>版</th><th>期限</th></tr>"
    body = []
    for r in rows:
        body.append(
            "<tr>"
            f'<td><a class="mono" href="/ui/attempts/{e(r["attempt_id"])}">{e(r["attempt_id"])}</a></td>'
            + (f'<td>{e(r["student_name"])}</td>' if show_student else "")
            + f'<td>{e(r["state"])}（{e(STATE_LABELS.get(r["state"], ""))}）</td>'
            f'<td>{e(r["revision"])}</td><td>{e(jst(r["deadline_utc"]))}</td>'
            "</tr>"
        )
    if not body:
        return Raw("<p>Attempt はありません。</p>")
    return Raw("<table>" + head + "".join(body) + "</table>")


def exam_version_rows(rows: Iterable[dict], *, release_connected: bool, request_id: str) -> Raw:
    """教授だけに出す。選定カードと公開の状態、公開ボタン（L4）。

    公開のフォームは HTTP の公開と同じく、要求 ID（X-Request-Id）と公開の件数（If-Match。0 か 1）を持つ。
    """
    body = []
    for r in rows:
        if r["release"] is not None:
            status = f'公開済み（{e(r["release"]["card"])}、{e(jst(r["release"]["released_at_utc"]))}）'
            action = ""
        elif not release_connected:
            status = "未公開"
            action = str(not_connected("変更カードの公開（L4）"))
        else:
            status = "未公開"
            hint = ('<p class="hint">凍結済みの Attempt はまだありませんが、公開はできます。</p>'
                    if r["frozen_count"] == 0 else "")
            action = (
                f'<form method="post" action="/ui/exam_versions/{e(r["exam_version_id"])}/release">'
                f'{hidden("request_id", request_id)}{hidden("revision", 0)}'
                f'{hint}<button type="submit">変更カード {e(r["selected_card"])} をクラスに公開する</button></form>'
            )
        body.append(
            f'<tr><td class="mono">{e(r["exam_version_id"])}</td><td>{e(r["selected_card"])}</td>'
            f'<td>{status}</td><td>{e(r["frozen_count"])} / {e(r["total"])}</td><td>{action}</td></tr>'
        )
    return Raw(
        '<table><tr><th>ExamVersion</th><th>選定カード</th><th>公開</th><th>凍結済み / 全体</th><th>操作</th></tr>'
        + "".join(body) + "</table>"
    )


# ---------------------------------------------------------------- 詳細

def attempt_summary(att: Any, *, viewer_role: str) -> Raw:
    return Raw(
        '<section class="panel">'
        f'{state_steps(att.state.value)}'
        '<table>'
        f'<tr><th>Attempt</th><td class="mono">{e(att.attempt_id)}</td></tr>'
        f'<tr><th>状態</th><td>{e(att.state.value)}（{e(STATE_LABELS.get(att.state.value, ""))}）</td></tr>'
        f'<tr><th>版（revision）</th><td>{e(att.revision)}</td></tr>'
        f'<tr><th>期限</th><td>{e(jst(att.deadline_utc))}</td></tr>'
        f'<tr><th>見ている人</th><td>{"教授" if viewer_role == "professor" else "学生（本人）"}</td></tr>'
        '</table></section>'
    )


def snapshots_table(snaps: list[Any]) -> Raw:
    if not snaps:
        return Raw('<p>保存した版はまだありません。</p>')
    rows = "".join(
        f'<tr><td>{e(s["phase"])}</td><td class="mono">{e(s["snapshot_id"])}</td>'
        f'<td class="mono">{e(short(s["spec_sha"]))}</td><td class="mono">{e(short(s["code_sha"]))}</td>'
        f'<td class="mono">{e(short(s["student_test_sha"]))}</td><td>{e(jst(s["created_at_utc"]))}</td></tr>'
        for s in snaps
    )
    return Raw(
        '<table><tr><th>段階</th><th>snapshot</th><th>仕様 SHA</th><th>コード SHA</th><th>テスト SHA</th><th>受領</th></tr>'
        + rows + "</table>"
    )


def spec_views(specs: list[tuple[str, Any]]) -> Raw:
    """初稿・凍結版を並べて読む（設計 §3.2「教員は初稿／凍結版を並べて読める」）。"""
    if not specs:
        return Raw("")
    cells = []
    for label, spec in specs:
        if isinstance(spec, dict):
            body = f'<pre class="spec">{e(pretty_json(spec))}</pre>'
        else:
            body = f'<p class="hint">{e(spec)}</p>'
        cells.append(f"<div><h3>{e(label)}</h3>{body}</div>")
    return Raw('<div class="side-by-side">' + "".join(cells) + "</div>")


def _spec_text(spec: dict | None, key: str) -> str:
    fields = (spec or {}).get("fields") or {}
    value = fields.get(key, "")
    return value if isinstance(value, str) else ""


def _table_text(spec: dict | None, key: str) -> str:
    value = (spec or {}).get(key)
    if not value:
        return ""
    return json.dumps(value, ensure_ascii=False, indent=1)


def draft_form(att: Any, request_id: str, spec: dict | None = None) -> Raw:
    """DRAFT0（初稿）。5 欄だけ。粗い初稿でよい（設計 §3.2・M2）。"""
    parts = [
        f'<form method="post" action="/ui/attempts/{e(att.attempt_id)}/draft">',
        hidden("request_id", request_id),
        hidden("revision", att.revision),
        '<p class="hint">5 欄のどれか 1 つに書けば保存できます。保存すると初稿（DRAFT0）として固定され、作成中（AUTHORING）に進みます。</p>',
    ]
    for key, label, _ in SPEC_FIELDS:
        parts.append(f'<label class="field" for="f-{key}">{e(label)}</label>')
        parts.append(f'<textarea id="f-{key}" name="{key}" rows="4">{e(_spec_text(spec, key))}</textarea>')
    parts.append('<p><button type="submit">初稿を保存する</button></p></form>')
    return join_raw(parts)


def spec_editor(att: Any, spec: dict | None, request_id: str, *, gate_connected: bool, save_connected: bool,
                generate_connected: bool) -> Raw:
    """5 欄＋欄の中の表（JSON）。形式ゲート・保存・生成はそれぞれのボタンで送る。"""
    aid = e(att.attempt_id)
    parts = [
        f'<form method="post" action="/ui/attempts/{aid}/gate">',
        hidden("request_id", request_id),
        hidden("revision", att.revision),
        '<p class="hint">表は JSON の配列で書きます（形式は interfaces §2）。空欄は空の表として扱います。</p>',
    ]
    for key, label, tables in SPEC_FIELDS:
        parts.append(f'<label class="field" for="s-{key}">{e(label)}</label>')
        parts.append(f'<textarea id="s-{key}" name="{key}" rows="4">{e(_spec_text(spec, key))}</textarea>')
        for tkey, tlabel in tables:
            parts.append(f'<label class="field" for="s-{tkey}">{e(label)}：{e(tlabel)} <code>{e(tkey)}</code></label>')
            parts.append(f'<textarea id="s-{tkey}" name="{tkey}" rows="3">{e(_table_text(spec, tkey))}</textarea>')
    revision = (spec or {}).get("revision") or {}
    parts.append('<label class="field" for="s-note">改訂メモ</label>')
    parts.append(f'<textarea id="s-note" name="revision_note" rows="2">{e(revision.get("note", "") if isinstance(revision, dict) else "")}</textarea>')
    parts.append(hidden("parent_spec_sha", revision.get("parent_spec_sha") or "" if isinstance(revision, dict) else ""))
    buttons = []
    buttons.append('<button type="submit">形式ゲートを実行（保存しない）</button>' if gate_connected
                   else f'<span class="not-connected">形式ゲート（L3）：{e(NOT_CONNECTED)}</span>')
    buttons.append(f'<button type="submit" formaction="/ui/attempts/{aid}/spec">仕様を保存</button>' if save_connected
                   else f'<span class="not-connected">仕様の保存（L3）：{e(NOT_CONNECTED)}</span>')
    buttons.append(f'<button type="submit" formaction="/ui/attempts/{aid}/generate">この仕様からコードを得る（保存済み生成物の再生）</button>'
                   if generate_connected else f'<span class="not-connected">コード生成（L3）：{e(NOT_CONNECTED)}</span>')
    parts.append("<p>" + " ".join(buttons) + "</p></form>")
    return join_raw(parts)


def _locations(locs: Any) -> str:
    if not isinstance(locs, (list, tuple)):
        return ""
    out = []
    for loc in locs:
        path, start, end = get(loc, "path"), get(loc, "start"), get(loc, "end")
        out.append(f'<code>{e(path)}</code> [{e(start)}–{e(end)}]')
    return "<br>".join(out)


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def gate_panel(result: Any, *, heading: str, for_professor: bool) -> Raw:
    """M7 の表示：規則 ID・状態・位置・根拠・改善例・規則版。総合評点は出さない。"""
    rules = get(result, "rules") or []
    rows = []
    for rule in rules:
        status = str(get(rule, "status") or "")
        icon, label, css = GATE_STATUS.get(status, ("?", status, "status-na"))
        rows.append(
            f'<tr><td class="mono">{e(get(rule, "rule_id"))}</td>'
            f'<td class="{css}">{e(icon)} {e(label)}</td>'
            f'<td>{_locations(get(rule, "locations"))}</td>'
            f'<td>{e(_text(get(rule, "evidence")))}</td>'
            f'<td>{e(_text(get(rule, "suggestion")))}</td></tr>'
        )
    parts = [
        f'<h3>{e(heading)}</h3>',
        '<p><strong>Format gate, not a grade.</strong> 形式の観測です。点数ではありません。曖昧語などの疑い（flag）では減点しません。</p>',
        f'<p class="hint">規則版 <code>{e(get(result, "ruleset_version"))}</code> ／ 辞書版 <code>{e(get(result, "dictionary_version"))}</code></p>',
    ]
    if for_professor:
        rate = get(result, "format_rate")
        if rate:
            parts.append(f'<p class="hint">形式充足率（M8① の入力。点数ではない）：{e(get(rate, "num"))} / {e(get(rate, "den"))}</p>')
    parts.append(
        '<table><tr><th>規則</th><th>状態</th><th>位置</th><th>根拠</th><th>改善例</th></tr>'
        + "".join(rows) + "</table>"
    )
    return join_raw(parts)


def generation_panel(*, artifacts: list[Any], generated: Any, connected: bool, allowed: bool) -> Raw:
    """生成結果は保存済み生成物の再生であることを必ず表示する（設計 §8 G6、layers §0 D1）。"""
    parts = ['<p class="hint">この環境のコード生成は「保存済み生成物の再生」です。新しく生成したコードではありません。</p>']
    if not allowed:
        parts.append('<p class="hint">生成は作成中（AUTHORING）と改訂中（REVISING）だけ使えます。</p>')
    elif not connected:
        parts.append(str(not_connected("コード生成（L3 generate）")))
    if generated is not None:
        parts.append(_artifact_block(generated, "今回の結果"))
    if artifacts:
        rows = "".join(
            f'<tr><td>{e(a["provider"])}</td><td class="mono">{e(short(a["artifact_sha"]))}</td>'
            f'<td>{_replay_label(a["is_replay"])}</td><td>{e(jst(a["created_at_utc"]))}</td></tr>'
            for a in artifacts
        )
        parts.append('<h3>記録済みの生成物</h3><table><tr><th>提供元</th><th>SHA</th><th>方式</th><th>時刻</th></tr>' + rows + "</table>")
    return join_raw(parts)


def _replay_label(is_replay: Any) -> str:
    if is_replay in (True, 1):
        return '<span class="replay">⟲ 保存済み生成物の再生</span>'
    return "新規生成"


ARTIFACT_META_ROWS = (("phase", "段階"), ("spec_sha", "仕様 SHA"), ("artifact_id", "記録 ID"))


def _artifact_block(artifact: Any, heading: str) -> str:
    files = get(artifact, "files")
    names = sorted(files) if isinstance(files, dict) else []
    meta = get(artifact, "meta")
    meta = meta if isinstance(meta, dict) else {}
    meta_rows = "".join(
        f'<tr><th>{e(label)}</th><td class="mono">{e(meta[key])}</td></tr>'
        for key, label in ARTIFACT_META_ROWS if meta.get(key) is not None
    )
    resent = ('<p class="hint">同じ要求の再送です。記録済みの生成物を返しました（記録は増えていません）。</p>'
              if meta.get("replayed") is True else "")
    return (
        f'<h3>{e(heading)}</h3>'
        f'<p>{_replay_label(get(artifact, "is_replay"))}</p>'
        + resent +
        '<table>'
        f'<tr><th>提供元</th><td>{e(get(artifact, "provider"))}</td></tr>'
        f'<tr><th>生成物 SHA</th><td class="mono">{e(get(artifact, "artifact_sha"))}</td></tr>'
        f'<tr><th>ファイル</th><td>{e(", ".join(names)) if names else "—"}</td></tr>'
        + meta_rows +
        '</table>'
    )


# 提出するコードとテスト（P1・P2 の凍結）。提出の方法は、貼り付け、フォルダか ZIP のアップロード、
# GitHub の 3 つで、同時に使えるのは 1 つ（interfaces §9.8）。
# 貼り付けの上限は UI で先に検め、L3 の _text_files（件数・型）にも通す。1 ファイルの上限は intake の
# 1 ファイルの上限（256 KiB）にそろえる。合計は 4 欄（コード 1・テスト 3）のうち 3 欄分の 768 KiB にする。
# アップロードがつながっていないとフォームは application/x-www-form-urlencoded で送り、非 ASCII の文字は
# 1 バイトが 3 文字（%XX）に膨らむ。最悪でも 4 欄 × 256 KiB × 3 = 3 MiB で、本文の上限（L1 の
# Config.max_body_bytes、既定 12 MiB）に収まる。
# アップロードと GitHub の上限と検査は L3 の intake が持つ（UI は理由をそのまま見せる）。
SUBMISSION_CODE_FILE = "library_submission.py"
DEFAULT_TEST_FILE = "test_library_submission.py"
SUBMISSION_TEST_SLOTS = 3
MAX_SUBMISSION_FILE_BYTES = 256 * 1024
MAX_SUBMISSION_TOTAL_BYTES = 768 * 1024


def freeze_form(att: Any, request_id: str, *, connected: bool, upload_connected: bool = False,
                github_connected: bool = False) -> Raw:
    """Part 1 の提出。仕様と判断ログは保存済みのものを使い、コードとテストはここで渡す。"""
    if not connected:
        return not_connected("Part 1 提出（凍結、L3）")
    return submission_form(
        att, request_id, action=f"/ui/attempts/{att.attempt_id}/freeze",
        intro="保存済みの仕様・判断ログと、ここで出したコード・テストの版を確定します。戻せません。",
        button="Part 1 を提出して凍結する",
        upload_connected=upload_connected, github_connected=github_connected,
    )


def submission_form(att: Any, request_id: str, *, action: str, intro: str, button: str,
                    upload_connected: bool, github_connected: bool) -> Raw:
    """P1・P2 共通の提出フォーム。貼り付け、フォルダか ZIP、GitHub のうち 1 つを使う（§9.8）。

    アップロードがつながっていれば multipart/form-data で送る。つながっていなければ urlencoded のままにし、
    アップロードの欄は「未接続」と出す（L1 の multipart がないと本文を読めないため）。
    """
    kib = MAX_SUBMISSION_FILE_BYTES // 1024
    tests = []
    for i in range(1, SUBMISSION_TEST_SLOTS + 1):
        name = DEFAULT_TEST_FILE if i == 1 else ""
        tests.append(
            f'<p><label>テストファイル {i} の名前 '
            f'<input type="text" name="test_name_{i}" value="{e(name)}" size="36" maxlength="64"></label><br>'
            f'<textarea name="test_body_{i}" rows="{8 if i == 1 else 3}" class="mono" '
            f'aria-label="テストファイル {i} の本文"></textarea></p>'
        )
    paste = (
        '<fieldset><legend>方法 1：貼り付け（1 ファイルのコード）</legend>'
        f'<p class="hint">コードは <span class="mono">{SUBMISSION_CODE_FILE}</span> として、テストは '
        f'<span class="mono">test_</span> で始まる <span class="mono">.py</span> の名前で固定します。'
        f'1 ファイル {kib} KiB、合計 {MAX_SUBMISSION_TOTAL_BYTES // 1024} KiB まで。</p>'
        f'<p><label>コード（<span class="mono">{SUBMISSION_CODE_FILE}</span>）<br>'
        '<textarea name="code" rows="12" class="mono"></textarea></label></p>'
        + "".join(tests) + '</fieldset>'
    )
    if upload_connected:
        upload = (
            '<fieldset><legend>方法 2：フォルダか ZIP のアップロード</legend>'
            f'<p class="hint">最上位に <span class="mono">{SUBMISSION_CODE_FILE}</span> が要ります。'
            '<span class="mono">tests</span> フォルダの下と <span class="mono">test_*.py</span>・'
            '<span class="mono">*_test.py</span> をテスト、ほかの <span class="mono">.py</span> をコードとして固定します。'
            '<span class="mono">.py</span> 以外と隠しフォルダは取り込みません。フォルダと ZIP は、どちらか一方だけを選んでください。</p>'
            '<p><label>フォルダ <input type="file" name="folder" multiple webkitdirectory></label></p>'
            '<p><label>ZIP <input type="file" name="zip" accept=".zip,application/zip"></label></p>'
            '</fieldset>'
        )
    else:
        upload = ('<fieldset><legend>方法 2：フォルダか ZIP のアップロード</legend>'
                  f'{not_connected("アップロードの取り込み（L1・L3）")}</fieldset>')
    if github_connected:
        github = (
            '<fieldset><legend>方法 3：GitHub の公開リポジトリ</legend>'
            '<p class="hint">公開リポジトリだけを受け付けます。取得した時点のコミットの版で固定し、'
            'そのあとに push しても提出した版は変わりません。トークンやパスワードは入力しないでください。</p>'
            '<p><label>リポジトリの URL <input type="url" name="github_url" size="48" maxlength="200" '
            'placeholder="https://github.com/owner/repo"></label></p>'
            '<p><label>ブランチ・タグ・コミット <input type="text" name="github_ref" size="40" maxlength="200" '
            'placeholder="main"></label></p>'
            '</fieldset>'
        )
    else:
        github = ('<fieldset><legend>方法 3：GitHub の公開リポジトリ</legend>'
                  f'{not_connected("GitHub からの取り込み（L3）")}</fieldset>')
    enctype = ' enctype="multipart/form-data"' if upload_connected else ""
    return Raw(
        f'<form method="post" action="{e(action)}"{enctype}>'
        f'{hidden("request_id", request_id)}{hidden("revision", att.revision)}'
        f'<p class="hint">{e(intro)}</p>'
        '<p class="hint"><strong>同時に使える提出方法は 1 つだけです。</strong>'
        'どの方法も使わずに提出すると、保存済みの生成物のコードとテストで固定します。</p>'
        + paste + upload + github +
        f'<button type="submit">{e(button)}</button></form>'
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
    rows = [f'<tr><th>取り込み元</th><td>{e(SOURCE_KINDS.get(kind, kind or "—"))}</td></tr>']
    if kind == "github":
        rows.append(f'<tr><th>リポジトリ</th><td class="mono">{e(get(source, "repo"))}</td></tr>')
        rows.append(f'<tr><th>指定した ref</th><td class="mono">{e(get(source, "ref"))}</td></tr>')
        rows.append(f'<tr><th>コミット SHA</th><td class="mono">{e(get(source, "commit_sha"))}</td></tr>')
        rows.append(f'<tr><th>ZIP の SHA-256</th><td class="mono">{e(get(source, "zip_sha256"))}</td></tr>')
    elif kind == "zip":
        rows.append(f'<tr><th>ZIP の SHA-256</th><td class="mono">{e(get(source, "sha256"))}</td></tr>')

    def listing(paths: list[str]) -> str:
        if not paths:
            return "—"
        return "<ul>" + "".join(f'<li class="mono">{e(p)}</li>' for p in paths) + "</ul>"

    rows.append(f'<tr><th>コード（{len(code)} 件）</th><td>{listing(code)}</td></tr>')
    rows.append(f'<tr><th>テスト（{len(tests)} 件）</th><td>{listing(tests)}</td></tr>')
    rows.append(f'<tr><th>取り込まなかったもの（{len(skipped)} 件）</th><td>{listing([str(p) for p in skipped])}</td></tr>')
    return Raw(f'<p>{e(heading_phase)} は、次のファイルで凍結しました。</p><table>' + "".join(rows) + '</table>')


SOURCE_KINDS = {"folder": "フォルダのアップロード", "zip": "ZIP のアップロード", "github": "GitHub"}


# 学生に見せてよいカードの項目。L4 の card_for_attempt（STUDENT_CARD_FIELDS）と同じ。
# 影響集合 affected_acs・keep_acs、適格性の内訳、公開範囲は出さない。
CARD_PUBLIC_KEYS = ("card_id", "title", "variant", "invariant")
EXAMPLE_PUBLIC_KEYS = ("input", "before", "after")
# 変更票の案は予測の確定後だけ見せる（L4 の AFTER_PREDICTION_FIELDS）。推奨の印と代償もこのときだけ。
OPTION_PUBLIC_KEYS = ("id", "title", "recommended", "cost")
MAX_REASON_CHARS = 4000  # L4 の上限と同じ


def change_card(card: Any) -> Raw:
    parts = [f'<h3><span class="mono">{e(get(card, "card_id") or "")}</span> {e(get(card, "title"))}</h3>', "<table>"]
    for key, label in (("variant", "変えること"), ("invariant", "変えないこと")):
        parts.append(f'<tr><th>{e(label)}</th><td>{e(get(card, key))}</td></tr>')
    parts.append("</table>")
    examples = get(card, "examples") or []
    if isinstance(examples, (list, tuple)) and examples:
        rows = "".join(
            "<tr>" + "".join(f"<td>{e(get(ex, k))}</td>" for k in EXAMPLE_PUBLIC_KEYS) + "</tr>" for ex in examples
        )
        parts.append('<h3>例</h3><table><tr><th>入力</th><th>変更前</th><th>変更後</th></tr>' + rows + "</table>")
    options = get(card, "options")
    if get(card, "prediction_fixed") and isinstance(options, (list, tuple)) and options:
        rows = "".join(
            f'<tr><td class="mono">{e(get(o, "id"))}</td><td>{e(get(o, "title"))}</td>'
            f'<td>{"★ 推奨" if get(o, "recommended") is True else "—"}</td><td>{e(get(o, "cost"))}</td></tr>'
            for o in options
        )
        parts.append('<h3>変更票の案（予測の確定後に公開）</h3>'
                     '<table><tr><th>案</th><th>内容</th><th>推奨</th><th>代償</th></tr>' + rows + "</table>")
    return join_raw(parts)


def prediction_form(att: Any, choice_ids: list[str], request_id: str, *, connected: bool) -> Raw:
    """影響予測（M5）。ID ごとに「変更」「維持」「選ばない」の 1 つを選ぶので、両集合への重複は作れない。"""
    if not connected:
        return not_connected("影響予測の提出（L4）")
    if not choice_ids:
        return Raw('<p class="hint">選択肢がまだ示されていません。</p>')
    rows = []
    for cid in choice_ids:
        name = f"choice_{cid}"
        rows.append(
            f'<tr><td class="mono">{e(cid)}</td>'
            + "".join(
                f'<td><label><input type="radio" name="{e(name)}" value="{v}"{" checked" if v == "none" else ""}> {label}</label></td>'
                for v, label in (("change", "変更"), ("keep", "維持"), ("none", "選ばない"))
            )
            + f'<td><input type="text" name="reason_{e(cid)}" maxlength="{MAX_REASON_CHARS}" aria-label="{e(cid)} の理由"></td></tr>'
        )
    return Raw(
        f'<form method="post" action="/ui/attempts/{e(att.attempt_id)}/prediction">'
        f'{hidden("request_id", request_id)}{hidden("revision", att.revision)}'
        '<p class="hint">変更と維持のどちらかが空になるときは、下の「なし」を明示して選んでください。提出すると固定され、改訂（Part 2）が始まります。</p>'
        '<p class="hint"><strong>理由は1つ以上必須です。</strong>ID ごとの欄か、下の「変更の理由」「維持の理由」の少なくとも1つに書いてください。'
        f'1欄 {MAX_REASON_CHARS} 字まで。</p>'
        '<table><tr><th>ID</th><th colspan="3">選択</th><th>理由（ID ごと）</th></tr>' + "".join(rows) + "</table>"
        '<p><label><input type="checkbox" name="none_change" value="1"> 変更する ID は「なし」</label> '
        '<label><input type="checkbox" name="none_keep" value="1"> 維持する ID は「なし」</label></p>'
        f'<p><label>変更の理由<br><textarea name="reason_change" rows="2" maxlength="{MAX_REASON_CHARS}"></textarea></label></p>'
        f'<p><label>維持の理由<br><textarea name="reason_keep" rows="2" maxlength="{MAX_REASON_CHARS}"></textarea></label></p>'
        '<button type="submit">影響予測を提出する</button></form>'
    )


def prediction_summary(row: Any) -> Raw:
    change = json.loads(row["change_set_json"])
    keep = json.loads(row["keep_set_json"])
    return Raw(
        '<table>'
        f'<tr><th>変更する</th><td class="mono">{e(", ".join(change) or "なし")}</td></tr>'
        f'<tr><th>維持する</th><td class="mono">{e(", ".join(keep) or "なし")}</td></tr>'
        f'<tr><th>提出</th><td>{e(jst(row["submitted_at_utc"]))}</td></tr>'
        '</table>'
    )


def panel(heading: str, body: Any) -> str:
    return f'<section class="panel"><h2>{e(heading)}</h2>{body}</section>'


def post_button(action: str, request_id: str, revision: Any, label: str, hint: str = "") -> Raw:
    """状態を変えるだけのボタン（本文なし）。要求 ID と revision を隠し欄で持つ。"""
    return Raw(
        f'<form method="post" action="{e(action)}">{hidden("request_id", request_id)}{hidden("revision", revision)}'
        + (f'<p class="hint">{e(hint)}</p>' if hint else "")
        + f'<button type="submit">{e(label)}</button></form>'
    )


def freeze_p2_form(att: Any, request_id: str, *, connected: bool, upload_connected: bool = False,
                   github_connected: bool = False) -> Raw:
    if not connected:
        return not_connected("Part 2 提出（凍結、L3）")
    return submission_form(
        att, request_id, action=f"/ui/attempts/{att.attempt_id}/freeze_p2",
        intro="保存済みの改訂した仕様と、ここで出したコード・テストの版を確定し、変異の問題へ進みます。戻せません。",
        button="改訂を提出して Part 2 を凍結する",
        upload_connected=upload_connected, github_connected=github_connected,
    )


# ---------------------------------------------------------------- 実行の記録（Run）

RUN_PURPOSES = {
    "p1_contract": "P1 契約",
    "p2_contract": "P2 契約",
    "f2p": "F2P",
    "p2p": "P2P",
    "mutation": "変異",
}
FAKE_RUN_LABEL = "偽の実行（fake）"


def run_runner(result_json: str | None) -> str | None:
    try:
        result = json.loads(result_json or "")
    except ValueError:
        return None
    runner = result.get("runner") if isinstance(result, dict) else None
    return runner if isinstance(runner, str) else None


def runs_table(runs: list[Any]) -> Raw:
    """Run の記録。結果の中身（ケースごとの合否・期待値）は出さず、目的・状態・実行方式だけを示す。

    runner が "fake" の Run は、隔離 worker で学生コードを動かしていない偽の実行だと明示する（interfaces §9.6）。
    """
    if not runs:
        return Raw('<p class="hint">実行の記録はまだありません。</p>')
    rows = []
    any_fake = False
    for r in runs:
        runner = run_runner(r["result_json"])
        if runner == "fake":
            any_fake = True
            runner_cell = f'<strong class="fake-run">⚠ {e(FAKE_RUN_LABEL)}</strong>'
        else:
            runner_cell = e(runner or "—")
        rows.append(
            f'<tr><td>{e(RUN_PURPOSES.get(r["purpose"], r["purpose"]))}</td><td>{e(r["phase"] or "—")}</td>'
            f'<td>{e(r["status"])}</td><td>{runner_cell}</td><td>{e(jst(r["created_at_utc"]))}</td></tr>'
        )
    warn = ('<p class="fake-run" role="note"><strong>⚠ 偽の実行を含みます。</strong>'
            '偽の実行（fake）は隔離 worker で学生のコードを動かしていません。結果は動作確認用の作り物です。</p>'
            if any_fake else "")
    return Raw(
        warn + '<table><tr><th>目的</th><th>段階</th><th>状態</th><th>実行方式</th><th>時刻</th></tr>'
        + "".join(rows) + "</table>"
    )


# ---------------------------------------------------------------- 変異の問題（学生）

def _json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def quiz_problem(problem: Any) -> str:
    """学生向けの 1 問。L4 の student_view の項目のうち、ここに書いたものだけを出す。

    鍵・YES/NO の区別・case_id・AC・purpose は、L4 が入れていても出さない。
    """
    slot = get(problem, "slot")
    mutation = get(problem, "mutation") or {}
    steps = get(problem, "input") or []
    parts = [f'<h3>問題 {e(slot)}</h3>']
    parts.append(
        '<table>'
        f'<tr><th>ファイル</th><td class="mono">{e(get(mutation, "file"))}</td></tr>'
        f'<tr><th>行</th><td>{e(get(mutation, "line"))}</td></tr>'
        f'<tr><th>元の行</th><td><code>{e(get(mutation, "before"))}</code></td></tr>'
        f'<tr><th>変異後の行</th><td><code>{e(get(mutation, "after"))}</code></td></tr>'
        '</table>'
    )
    if isinstance(steps, (list, tuple)) and steps:
        rows = "".join(
            f'<tr><td>{i}</td><td class="mono">{e(get(s, "call"))}</td><td class="mono">{e(_json_text(get(s, "args")))}</td>'
            f'<td class="mono">{e(get(s, "bind") or "")}</td></tr>'
            for i, s in enumerate(steps)
        )
        parts.append('<h4>指定入力（手順）</h4><table><tr><th>#</th><th>呼び出し</th><th>引数</th><th>名前</th></tr>'
                     + rows + "</table>")
    return "".join(parts)


def _quiz_inputs(problem: Any) -> str:
    slot = get(problem, "slot")
    prefix = f"p{slot}"
    q1, q2, q3, q4 = (get(problem, k) or {} for k in ("q1", "q2", "q3", "q4"))
    choices = get(q1, "choices") or []
    parts = [f'<fieldset><legend>Q1 {e(get(q1, "prompt"))}</legend>']
    for c in choices:
        parts.append(f'<label><input type="radio" name="{prefix}_q1" value="{e(c)}"> {e(c)}</label> ')
    parts.append("</fieldset>")
    fmt = get(q2, "format") or {}
    items = get(fmt, "items") or []
    parts.append(f'<fieldset><legend>Q2 {e(get(q2, "prompt"))}</legend>')
    for i, item in enumerate(items):
        parts.append(f'<label>{e(item)} <input type="text" name="{prefix}_q2_{i}"></label><br>')
    parts.append("</fieldset>")
    parts.append(f'<fieldset><legend>Q3 {e(get(q3, "prompt"))}</legend>')
    for o in get(q3, "options") or []:
        op = get(o, "op")
        parts.append(
            f'<label><input type="radio" name="{prefix}_q3" value="{e(get(o, "id"))}"> '
            f'<span class="mono">{e(get(o, "id"))}</span>{" " + "<code>" + e(op) + "</code>" if op else ""} {e(get(o, "text"))}</label><br>'
        )
    parts.append("</fieldset>")
    parts.append(f'<fieldset><legend>Q4 {e(get(q4, "prompt"))}</legend>'
                 f'<textarea name="{prefix}_q4" rows="4" maxlength="{MAX_REASON_CHARS}"></textarea></fieldset>')
    return "".join(parts)


def quiz_form(att: Any, problems: list[Any], request_id: str, *, submit_connected: bool) -> Raw:
    parts = ['<p class="hint">2 問とも答えてから提出します。提出すると口頭試問の待ちに進み、答えは変えられません。'
             '点数と正誤はここには出しません。</p>']
    body = "".join(quiz_problem(p) + _quiz_inputs(p) for p in problems)
    if not submit_connected:
        return Raw("".join(parts) + body + str(not_connected("変異の問題の解答（L4）")))
    return Raw(
        "".join(parts)
        + f'<form method="post" action="/ui/attempts/{e(att.attempt_id)}/quiz">'
        f'{hidden("request_id", request_id)}{hidden("revision", att.revision)}'
        + body + '<p><button type="submit">2 問の答えを提出する</button></p></form>'
    )


def quiz_submitted(rows: list[Any]) -> Raw:
    if not rows:
        return Raw('<p class="hint">答えの記録はありません。</p>')
    items = "".join(f'<li>問題 {e(r["slot"])}：提出済み（{e(jst(r["submitted_at_utc"]))}）</li>' for r in rows)
    return Raw(f'<ul>{items}</ul><p class="hint">点数と正誤は成績の確定まで表示しません。</p>')


# ---------------------------------------------------------------- 成績

def score_text(score: Any) -> str:
    """L5 の score_json（{num, den, display} か {pending, reason}）を文字にする。計算はしない。"""
    if not isinstance(score, dict):
        return "—"
    if score.get("pending"):
        return f"未判定（{score.get('reason') or '理由なし'}）"
    if score.get("display") is not None:
        return str(score["display"])
    if "num" in score and "den" in score:
        return f"{score['num']}/{score['den']}"
    return "—"


def student_grade(state: str, final: Any) -> Raw:
    """学生の成績：FINAL の前は何も出さず、FINAL の後は合計だけ。"""
    if state != "FINAL" or not isinstance(final, dict):
        return Raw('<p>成績は教授が確定（FINAL）したあとに、合計だけを表示します。内訳は表示しません。</p>')
    total = (final.get("components") or {}).get("total")
    return Raw(
        '<table>'
        f'<tr><th>合計</th><td class="grade-total">{e(score_text(total))}</td></tr>'
        f'<tr><th>確定</th><td>{e(jst(final.get("finalized_at_utc")))}</td></tr>'
        '</table>'
    )


P1_TRACE_SLOT = "P1-TRACE"  # L5 の score.SLOTS の枠 ID
P1_TRACE_STATUS = {
    "confirmed": "確認できた",
    "pending": "保留（P1 が未凍結）",
}


def p1_trace_text(trace: Any) -> str:
    """L3 の p1_trace の結果を「確認 n / 必須 m」の 1 行にする。数えるのは L3。"""
    if not isinstance(trace, dict):
        return ""
    if trace.get("pending"):
        return f"保留（P1 が未凍結。必須 {trace.get('required')}）"
    return f"確認 {trace.get('confirmed')} / 必須 {trace.get('required')}"


def p1_trace_items(trace: Any) -> Raw:
    """確認できなかった必須の組（教授だけ）。status は L3 の理由をそのまま出す。"""
    items = [i for i in (trace.get("items") or []) if i.get("status") != "confirmed"] if isinstance(trace, dict) else []
    if not items:
        return Raw("")
    rows = "".join(
        f'<tr><td class="mono">{e(i.get("r_id"))}</td><td class="mono">{e(i.get("ac_id"))}</td>'
        f'<td>{e(P1_TRACE_STATUS.get(i.get("status"), i.get("status")))}</td></tr>'
        for i in items
    )
    return Raw('<h3>P1-TRACE：確認できなかった必須の組</h3>'
               '<table><tr><th>R</th><th>AC</th><th>理由</th></tr>' + rows + "</table>")


def professor_grade(view: dict, final: Any, *, trace: Any = None, trace_note: str | None = None) -> Raw:
    """教授向け：L5 の grade_view をそのまま表にする（値は L5 の計算結果）。

    P1-TRACE の行には、L3 の p1_trace の確認数と必須数（trace）か、読めなかった理由（trace_note）を添える。
    """
    slots = view.get("slots") or []
    rows = []
    for s in slots:
        sub = s.get("sub") or {}
        sub_text = "<br>".join(f'<span class="mono">{e(k)}</span>：{e(score_text(v))}' for k, v in sub.items())
        if s.get("slot_id") == P1_TRACE_SLOT and (trace is not None or trace_note):
            extra = p1_trace_text(trace) if trace is not None else f"P1-TRACE を読めない：{trace_note}"
            sub_text = (sub_text + "<br>" if sub_text else "") + f'<span class="p1-trace">{e(extra)}</span>'
        rows.append(
            f'<tr><td class="mono">{e(s.get("slot_id"))}</td><td>{e(s.get("part"))}</td><td>{e(s.get("points"))}</td>'
            f'<td>{e(score_text(s.get("value")))}</td><td>{sub_text}</td></tr>'
        )
    parts = [
        '<table><tr><th>枠</th><th>部</th><th>配点</th><th>値</th><th>内訳</th></tr>' + "".join(rows) + "</table>",
        '<table>'
        f'<tr><th>P1</th><td>{e(score_text(view.get("p1")))}</td></tr>'
        f'<tr><th>P2</th><td>{e(score_text(view.get("p2")))}</td></tr>'
        f'<tr><th>合計</th><td class="grade-total">{e(score_text(view.get("total")))}</td></tr>'
        f'<tr><th>正解鍵の版</th><td class="mono">{e(view.get("answer_key_version") or "—")}</td></tr>'
        '</table>',
    ]
    parts.append(str(p1_trace_items(trace)))
    pending = view.get("pending") or []
    if pending:
        parts.append("<h3>未判定の枠</h3><ul>" + "".join(f"<li>{e(p)}</li>" for p in pending) + "</ul>")
    if isinstance(final, dict):
        parts.append(f'<p>確定済み（{e(jst(final.get("finalized_at_utc")))}、{e(final.get("finalized_by"))}）。'
                     f'確定した合計：{e(score_text((final.get("components") or {}).get("total")))}</p>')
    return join_raw(parts)


P1_CONTRACT_PENDING_STUDENT = ("準備保留：Part 1 は凍結しました。P1 契約テストの実行が実行環境の障害で終わらず、"
                               "その点は準備保留です。あなたの操作は要りません。")
P1_CONTRACT_PENDING_PROFESSOR = ("準備保留：Part 1 は凍結済みです。P1 契約の Run が infra_error で終わったため、"
                                 "P1 契約の点は準備保留です（ほかの枠は採点できます）。")


def p1_contract_pending(*, for_professor: bool, infra_reason: str | None) -> Raw:
    """P1 契約の Run が infra_error のときの注記。障害の理由は教授にだけ出す。"""
    if not for_professor:
        return Raw(f'<p class="pending-notice">{e(P1_CONTRACT_PENDING_STUDENT)}</p>')
    reason = f'<p class="hint">障害の理由：<span class="mono">{e(infra_reason or "記録なし")}</span></p>'
    return Raw(f'<p class="pending-notice">{e(P1_CONTRACT_PENDING_PROFESSOR)}</p>{reason}')


# ---------------------------------------------------------------- M9（教授だけ）

M9_CATEGORIES = {"flag": "① 要確認（全件精読）", "sample_pool": "② 抽選の母集団", "excluded": "③ 対象外"}
M9_RULES = {
    "initial_sample": "初回の抽選",
    "later_bernoulli_initial_rate": "後続の抽選（初回の当選率）",
    "no_draw": "抽選なし（母集団が 0 件）",
}


def default_cutoff_jst(now: datetime.datetime | None = None, *, batch_count: int = 0) -> str:
    """M9 バッチの締切の既定値。

    初回（バッチが 0 件）は現在の JST の 1 分前（秒は 0）。2 回目以降は直前の 00:00 JST
    （L5 が 2 回目以降の締切を 00:00 JST に限るため）。
    """
    now = (now or datetime.datetime.now(datetime.timezone.utc)).astimezone(JST)
    if batch_count:
        cutoff = now.replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        cutoff = (now - datetime.timedelta(minutes=1)).replace(second=0, microsecond=0)
    return cutoff.strftime("%Y-%m-%dT%H:%M:%S+09:00")


def m9_batch_form(exam_version_id: str, request_id: str, batch_count: int, default_cutoff: str, *, connected: bool,
                  back: str = "") -> Raw:
    """M9 バッチを走らせるフォーム。revision はバッチの数（L5 の If-Match と同じ）。back は戻り先の Attempt。"""
    if not connected:
        return not_connected("M9 バッチ（L5）")
    later = ('<p class="hint">2 回目以降のバッチの締切は 00:00 JST で、前のバッチより後にします（L5 が検めます）。'
             '既定値は直前の 00:00 JST です。</p>'
             if batch_count else "")
    return Raw(
        f'<form method="post" action="/ui/exam_versions/{e(exam_version_id)}/m9/batches">'
        f'{hidden("request_id", request_id)}{hidden("revision", batch_count)}'
        + (hidden("back", back) if back else "")
        + ''
        '<p class="hint">締切の時点で READY の答案を分類し、抽選を固定します。同じ締切で走らせ直しても引き直しません。</p>'
        + later
        + f'<label>締切（JST、+09:00）<input type="text" name="cutoff_jst" value="{e(default_cutoff)}" size="28"></label> '
        '<button type="submit">M9 バッチを走らせる</button></form>'
    )


def m9_classification(cls: Any) -> Raw:
    if not isinstance(cls, dict):
        return Raw('<p class="hint">この答案はまだどの M9 バッチにも入っていません。</p>')
    selected = "当選（精読する）" if cls.get("selected") else "非当選"
    if cls.get("category") == "flag":
        selected = "全件精読"
    elif cls.get("category") == "excluded":
        selected = "—"
    return Raw(
        '<table>'
        f'<tr><th>区分</th><td>{e(M9_CATEGORIES.get(cls.get("category"), cls.get("category")))}</td></tr>'
        f'<tr><th>理由</th><td>{e(cls.get("reason") or "—")}</td></tr>'
        f'<tr><th>抽選</th><td>{e(selected)}</td></tr>'
        f'<tr><th>バッチの締切</th><td class="mono">{e(cls.get("cutoff_jst"))}</td></tr>'
        f'<tr><th>バッチ</th><td class="mono">{e(cls.get("batch_id"))}</td></tr>'
        '</table>'
    )


def m9_batches(batches: list[Any]) -> Raw:
    if not batches:
        return Raw('<p class="hint">M9 バッチはまだありません。</p>')
    rows = []
    for b in batches:
        pop = b.get("population") or {}
        selected = b.get("selected") or []
        rows.append(
            f'<tr><td class="mono">{e(b.get("cutoff_jst"))}</td>'
            f'<td>{e(M9_RULES.get(pop.get("rule"), pop.get("rule")))}</td>'
            f'<td>{len(pop.get("flag") or [])}</td><td>{len(pop.get("pool") or [])}</td>'
            f'<td>{len(pop.get("excluded") or [])}</td><td>{e(pop.get("k"))}</td>'
            f'<td class="mono">{e(", ".join(str(s) for s in selected) or "—")}</td></tr>'
        )
    return Raw(
        '<table><tr><th>締切</th><th>抽選</th><th>① 要確認</th><th>② 母集団</th><th>③ 対象外</th>'
        '<th>抽選数</th><th>当選した答案</th></tr>' + "".join(rows) + "</table>"
    )


Q4_LEVELS = (("0", "0"), ("1/2", "1/2"), ("1", "1"))  # L5 の Q4_PART_LEVELS（0・1/2・1）
ORAL_LEVELS = (("0", "0"), ("5/2", "2.5"), ("5", "5"))  # L5 の LEVELS_5
ORAL_PARTS = {"q1": (("score", "点"),), "q2": (("result", "結果"), ("basis", "根拠"))}  # L5 の ORAL_QUESTIONS
ORAL_MODES = (("in_person", "対面"), ("remote", "遠隔"), ("sync_written", "同期の筆記"))
MAX_ORAL_MEMO = 2000  # L5 の上限と同じ
PROFESSOR_FIELDS = (  # L5 の PROFESSOR_FIELDS と段階
    ("p1_judgment.reason_alternative", "P1 判断：理由と別案", (("0", "0"), ("5", "5"), ("10", "10")), False),
    ("p1_judgment.cost_responsibility", "P1 判断：代償と責任", (("0", "0"), ("5", "5"), ("10", "10")), False),
    ("p2_revision.spec_revision", "P2 改訂：仕様の改訂", ORAL_LEVELS, True),
    ("p2_turn_decision", "P2 転換判断", (("0", "0"), ("5", "5"), ("10", "10")), True),
)


def _select(name: str, levels: Iterable[tuple[str, str]], *, blank: str | None = None) -> str:
    opts = [f'<option value="">{e(blank)}</option>'] if blank is not None else []
    opts += [f'<option value="{e(v)}">{e(label)}</option>' for v, label in levels]
    return f'<select name="{e(name)}">' + "".join(opts) + "</select>"


def quiz_scoring(att: Any, view: dict, answers: dict, request_id: str, *, q4_connected: bool) -> Raw:
    """教授：Quiz 2 問の答えと採点の状態、Q4 の入力（ORAL_PENDING の間だけ）。"""
    quiz = view.get("quiz") or {}
    parts = []
    for slot in sorted(quiz, key=str):
        s = quiz[slot] or {}
        quiz_id = s.get("quiz_id")
        record = s.get("record")
        parts.append(f'<h3>Quiz {e(slot)}</h3><p>点：{e(score_text(s.get("score")))}</p>')
        answer = answers.get(quiz_id) if quiz_id else None
        if answer is not None:
            parts.append(
                '<table>'
                f'<tr><th>Q1</th><td>{e(answer["q1"])}</td></tr>'
                f'<tr><th>Q2</th><td class="mono">{e(answer["q2_json"])}</td></tr>'
                f'<tr><th>Q3</th><td class="mono">{e(answer["q3_json"])}</td></tr>'
                f'<tr><th>Q4</th><td><pre class="answer">{e(answer["q4_text"])}</pre></td></tr>'
                f'<tr><th>提出</th><td>{e(jst(answer["submitted_at_utc"]))}</td></tr>'
                '</table>'
            )
        if isinstance(record, dict):
            parts.append(f'<p class="hint">採点済み：Q1 {e(record.get("q1"))}・Q2 {e(record.get("q2"))}・Q3 {e(record.get("q3"))}・'
                         f'Q4 a {e(record.get("q4_a"))}・b {e(record.get("q4_b"))}（{e(record.get("scored_by"))}）</p>')
        elif answer is not None and att.state.value == "ORAL_PENDING":
            if not q4_connected:
                parts.append(str(not_connected("Q4 の採点（L5）")))
            else:
                parts.append(
                    f'<form method="post" action="/ui/attempts/{e(att.attempt_id)}/quizzes/{e(quiz_id)}/q4">'
                    f'{hidden("request_id", request_id)}{hidden("revision", att.revision)}{hidden("answer_id", answer["answer_id"])}'
                    f'<label>Q4 a {_select("q4_a", Q4_LEVELS)}</label> <label>Q4 b {_select("q4_b", Q4_LEVELS)}</label> '
                    '<button type="submit">Q4 を採点する（Q1–Q3 は機械採点）</button></form>'
                )
    return Raw("".join(parts) or '<p class="hint">Quiz はまだありません。</p>')


def oral_panel(att: Any, card: dict, request_id: str, *, record_connected: bool) -> Raw:
    """教授：口頭カード（対象 SHA・条項・質問版）と、問ごとの記録フォーム（ORAL_PENDING の間だけ）。"""
    target = card.get("target") or {}
    parts = [
        '<table>'
        f'<tr><th>カード</th><td class="mono">{e(card.get("card"))}</td></tr>'
        f'<tr><th>条項</th><td class="mono">{e(card.get("clause_id"))}</td></tr>'
        f'<tr><th>仕様 SHA</th><td class="mono">{e(target.get("spec_sha"))}</td></tr>'
        f'<tr><th>コード SHA</th><td class="mono">{e(target.get("code_sha"))}</td></tr>'
        f'<tr><th>テスト SHA</th><td class="mono">{e(target.get("student_test_sha"))}</td></tr>'
        '</table>'
    ]
    variants = card.get("variants") or {}
    questions = card.get("questions") or {}
    open_ = att.state.value == "ORAL_PENDING"
    for q, names in ORAL_PARTS.items():
        status = questions.get(q) or {}
        parts.append(f'<h3>問 {e(q)}</h3><p>今の記録：{e(score_text(status.get("score")))}</p>')
        for p in status.get("problems") or []:
            parts.append(f'<p class="not-connected">照合の問題：{e(p)}</p>')
        if not open_:
            continue
        if not record_connected:
            parts.append(str(not_connected("口頭の記録（L5）")))
            continue
        form = [
            f'<form method="post" action="/ui/attempts/{e(att.attempt_id)}/oral">',
            hidden("request_id", request_id), hidden("revision", att.revision), hidden("question_id", q),
            hidden("clause_id", card.get("clause_id") or ""),
            hidden("target_spec_sha", target.get("spec_sha") or ""),
            hidden("target_code_sha", target.get("code_sha") or ""),
            hidden("target_student_test_sha", target.get("student_test_sha") or ""),
            "<fieldset><legend>質問版</legend>",
        ]
        for v in variants.get(q) or []:
            form.append(f'<label><input type="radio" name="question_variant_id" value="{e(get(v, "id"))}"> '
                        f'<span class="mono">{e(get(v, "id"))}</span> {e(get(v, "text"))}</label><br>')
        form.append("</fieldset>")
        for name, label in names:
            form.append(f'<label>{e(label)} {_select("part_" + name, ORAL_LEVELS)}</label> ')
        form.append(f'<label>方式 {_select("mode", ORAL_MODES)}</label>')
        form.append(f'<p><label>メモ<br><textarea name="memo" rows="2" maxlength="{MAX_ORAL_MEMO}"></textarea></label></p>')
        form.append(f'<button type="submit">問 {e(q)} を記録する</button></form>')
        parts.append("".join(form))
    return Raw("".join(parts))


def professor_inputs_form(att: Any, request_id: str, *, include_p2: bool) -> Raw:
    rows = []
    for name, label, levels, is_p2 in PROFESSOR_FIELDS:
        if is_p2 and not include_p2:
            continue
        rows.append(f'<tr><th>{e(label)}</th><td>{_select(name, levels, blank="変えない")}</td></tr>')
    return Raw(
        f'<form method="post" action="/ui/attempts/{e(att.attempt_id)}/professor_inputs">'
        f'{hidden("request_id", request_id)}{hidden("revision", att.revision)}'
        '<p class="hint">選んだ枠だけを記録します。値の検査と合計は L5 が行います。</p>'
        '<table>' + "".join(rows) + '</table><button type="submit">教授の枠を記録する</button></form>'
    )
