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


def exam_version_rows(rows: Iterable[dict], *, release_connected: bool) -> Raw:
    """教授だけに出す。選定カードと公開の状態、公開ボタン（L4）。"""
    body = []
    for r in rows:
        if r["release"] is not None:
            status = f'公開済み（{e(r["release"]["card"])}、{e(jst(r["release"]["released_at_utc"]))}）'
            action = ""
        elif not release_connected:
            status = "未公開"
            action = str(not_connected("変更カードの公開（L4）"))
        elif r["frozen_count"] == 0:
            status = "未公開"
            action = '<span class="hint">凍結済みの Attempt がまだありません。</span>'
        else:
            status = "未公開"
            action = (
                f'<form method="post" action="/ui/exam_versions/{e(r["exam_version_id"])}/release">'
                f'<button type="submit">変更カード {e(r["selected_card"])} をクラスに公開する</button></form>'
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


def freeze_form(att: Any, request_id: str, *, connected: bool) -> Raw:
    if not connected:
        return not_connected("Part 1 提出（凍結、L3）")
    return Raw(
        f'<form method="post" action="/ui/attempts/{e(att.attempt_id)}/freeze">'
        f'{hidden("request_id", request_id)}{hidden("revision", att.revision)}'
        '<p class="hint">保存済みの仕様・判断ログ・コード・テストの版を確定します。戻せません。</p>'
        '<button type="submit">Part 1 を提出して凍結する</button></form>'
    )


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
