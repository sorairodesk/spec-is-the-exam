"""画面の共通の部品（L6）。ページの枠は layout.py。色と文字の変数は static/tokens.css、部品の CSS は static/app.css。

値はすべて escape を通す。組み立て済みの断片だけを Raw にする。文言は strings.py の t() で引く。
U1 の担当は、ここに部品を足すだけにする（既存の部品の書き換えはアセンブラに報告する）。
"""

from __future__ import annotations

from typing import Any, Collection, Iterable, Mapping, Sequence

from n1.web.render import Raw, escape as e, join_raw
from n1.web.format import STATE_ORDER, state_label
from n1.web.services import NOT_CONNECTED
from n1.web.strings import t

STUDENT_STAGES = 8  # 学生の画面の段階の数（ui.md §4）


# ---------------------------------------------------------------- フォームの小物

def hidden(name: str, value: Any) -> str:
    return f'<input type="hidden" name="{e(name)}" value="{e(value)}">'


def not_connected(what: str) -> Raw:
    return Raw(f'<p class="not-connected">{e(what)}: {e(NOT_CONNECTED)}</p>')


def hint(text: str) -> str:
    return f'<p class="hint">{e(text)}</p>'


# ---------------------------------------------------------------- ボタン

def button(label: str, *, formaction: str | None = None, disabled: bool = False, kind: str = "submit") -> str:
    """通常のボタン（塗りの面、角丸 6px、縁は透明）。"""
    action = f' formaction="{e(formaction)}"' if formaction else ""
    return f'<button type="{e(kind)}" class="btn"{action}{" disabled" if disabled else ""}>{e(label)}</button>'


def advance_button(label: str, *, formaction: str | None = None, disabled: bool = False) -> str:
    """進むボタン。画面の中で次へ進む操作だけに使う。押せないときは薄くなる。"""
    action = f' formaction="{e(formaction)}"' if formaction else ""
    return f'<button type="submit" class="btn btn-advance"{action}{" disabled" if disabled else ""}>{e(label)}</button>'


def link_button(label: str, href: str) -> str:
    return f'<a class="btn" href="{e(href)}">{e(label)}</a>'


# ---------------------------------------------------------------- 入力欄

def field_label(label: str, for_id: str, extra: str = "") -> str:
    return f'<label class="field" for="{e(for_id)}">{e(label)}{extra}</label>'


def text_input(name: str, *, value: str = "", size: int | None = None, maxlength: int | None = None,
               kind: str = "text", placeholder: str = "", aria_label: str = "") -> str:
    attrs = f' size="{size}"' if size else ""
    attrs += f' maxlength="{maxlength}"' if maxlength else ""
    attrs += f' placeholder="{e(placeholder)}"' if placeholder else ""
    attrs += f' aria-label="{e(aria_label)}"' if aria_label else ""
    return f'<input class="input" type="{e(kind)}" name="{e(name)}" value="{e(value)}"{attrs}>'


def textarea(name: str, *, value: str = "", rows: int = 3, field_id: str = "", mono: bool = False,
             maxlength: int | None = None, aria_label: str = "") -> str:
    attrs = f' id="{e(field_id)}"' if field_id else ""
    attrs += f' maxlength="{maxlength}"' if maxlength else ""
    attrs += f' aria-label="{e(aria_label)}"' if aria_label else ""
    cls = "input mono" if mono else "input"
    return f'<textarea class="{cls}" name="{e(name)}" rows="{rows}"{attrs}>{e(value)}</textarea>'


def select(name: str, levels: Iterable[tuple[str, str]], *, blank: str | None = None) -> str:
    opts = [f'<option value="">{e(blank)}</option>'] if blank is not None else []
    opts += [f'<option value="{e(v)}">{e(label)}</option>' for v, label in levels]
    return f'<select class="input" name="{e(name)}">' + "".join(opts) + "</select>"


def choice(label: str, *, name: str, value: str, input_type: str = "radio", checked: bool = False,
           required: bool = False, extra: str = "") -> str:
    """選択肢。選んだものはアクセントの縁、太字、先頭に ✓（CSS の :has(input:checked) で出す）。"""
    return (f'<label class="choice"><input type="{e(input_type)}" name="{e(name)}" value="{e(value)}"'
            f'{" checked" if checked else ""}{" required" if required else ""}><span class="choice-label">{e(label)}</span>{extra}</label>')


def choice_static(label: str, *, selected: bool) -> str:
    """入力ではなく、選択の結果を見せるだけの選択肢。"""
    return (f'<span class="choice{" is-selected" if selected else ""}"><span class="choice-label">{e(label)}</span></span>')


# ---------------------------------------------------------------- カードと見出し

def panel(heading: str | None, body: Any) -> str:
    """見出しつきのカード（角丸 8px）。画面の h1 と同じ見出しになるときは None を渡して省く。"""
    head = f"<h2>{e(heading)}</h2>" if heading else ""
    return f'<section class="panel card">{head}{body}</section>'


def card(body: Any, *, cls: str = "") -> str:
    extra = f" {e(cls)}" if cls else ""
    return f'<section class="card{extra}">{body}</section>'


def card_rows(rows: Sequence[Any]) -> str:
    """カードの中の行。行の間は細い線で区切る。"""
    return '<div class="rows">' + "".join(f'<div class="row">{r}</div>' for r in rows) + "</div>"


def kv_table(rows: Iterable[tuple[str, Any]]) -> Raw:
    """見出しと値の 2 列の表。値は呼び出し側で escape 済み（Raw か e() を通した文字列）にする。"""
    return Raw("<table>" + "".join(f"<tr><th>{e(k)}</th><td>{v}</td></tr>" for k, v in rows) + "</table>")


def post_button(action: str, request_id: str, revision: Any, label: str, hint_text: str = "") -> Raw:
    """状態を変えるだけのボタン（本文なし）。要求 ID と revision を隠し欄で持つ。"""
    return Raw(
        f'<form method="post" action="{e(action)}">{hidden("request_id", request_id)}{hidden("revision", revision)}'
        + (hint(hint_text) if hint_text else "")
        + f'{advance_button(label)}</form>'
    )


# ---------------------------------------------------------------- 状態の表示

STATUS_CLASSES = {"ok": "status-pass", "warn": "status-flag", "bad": "status-missing", "na": "status-na"}


def status_badge(kind: str, label: str) -> str:
    """色だけに頼らず、必ず文字を付ける状態の表示。kind は ok・warn・bad・na。"""
    css = STATUS_CLASSES.get(kind, "status-na")
    return f'<span class="badge {css}">{e(label)}</span>'


CHIP_KINDS = ("ok", "warn", "bad", "info", "violet", "na")


def chip(kind: str, label: str, *, title: str = "") -> str:
    """小さな札。kind は ok・warn・bad・info・violet・na。長い説明は title か、本文の別の行に置く。"""
    css = kind if kind in CHIP_KINDS else "na"
    tip = f' title="{e(title)}"' if title else ""
    return f'<span class="chip chip-{css}"{tip}>{e(label)}</span>'


def pending_chip(reason: str = "") -> str:
    """まだ決まっていない値。表や見出しではこの札だけを出し、理由は詳細に書く。"""
    return chip("na", t("common_pending"), title=reason)


def stats(items: Iterable[tuple[str, Any]]) -> str:
    """数字の見出し。items は (名前, 値)。値は呼び出し側で escape 済みにする。"""
    return '<div class="stats">' + "".join(
        f'<div class="stat"><div class="stat-label">{e(k)}</div><div class="stat-value">{v}</div></div>'
        for k, v in items) + "</div>"


def _label(key: Any) -> str:
    """欄の名前を見出しにする。仕様の欄は読める名前（spec_key_*）に直す。そうでなければ 2文字目からは変えない（I/O などの略語を保つ）。"""
    try:
        return t(f"spec_key_{key}")
    except KeyError:
        pass
    text = str(key).replace("_", " ")
    return text[:1].upper() + text[1:]


def _stability(value: Any) -> str:
    """requirements の stability（stable・volatile）を読める言葉にする。ほかの値はそのまま。"""
    try:
        return e(t(f"spec_stability_{value}"))
    except KeyError:
        return readable(value)


def readable(value: Any) -> str:
    """JSON の値を、波かっこを使わずに見せる。dict は見出しと値、list は箇条書き。"""
    if isinstance(value, Mapping):
        return '<dl class="readable">' + "".join(
            f'<dt>{e(_label(k))}</dt><dd>{_stability(v) if k == "stability" else readable(v)}</dd>'
            for k, v in value.items()) + "</dl>"
    if isinstance(value, (list, tuple)):
        return '<ul class="readable">' + "".join(f"<li>{readable(v)}</li>" for v in value) + "</ul>"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return "&ndash;" if value is None or value == "" else e(value)


def check_mark() -> str:
    """表で確認が要る行に付ける小さな印。"""
    return f'<span class="check-mark">{e(t("common_check"))}</span>'


def state_steps(state: str) -> Raw:
    """Attempt の状態を 9 個の札で示す（教授と学生の詳細で使う）。"""
    index = STATE_ORDER.index(state) if state in STATE_ORDER else -1
    items = []
    for i, name in enumerate(STATE_ORDER):
        if i == index:
            items.append(f'<li class="current" aria-current="step">▶ {e(state_label(name))} {e(t("state_current"))}</li>')
        elif i < index:
            items.append(f'<li class="done">✓ {e(state_label(name))}</li>')
        else:
            items.append(f'<li>{e(state_label(name))}</li>')
    return Raw(f'<ol class="steps" aria-label="{e(t("state_steps_label"))}">' + "".join(items) + "</ol>")


def stage_bar(current: int, total: int = STUDENT_STAGES, links: Mapping[int, str] | None = None,
              done: Collection[int] | None = None) -> Raw:
    """学生の画面の上に置く、段階を示す細い線と「Step 4 of 8」。左の欄に段階が並ぶ PC の幅では CSS で隠す。current 番目（1 始まり）まで色を付ける。

    done（終わった段階の番号）があれば、線の完了印はそれだけに付ける。なければ current より前を完了とする。
    links は {段階の番号: URL}（開ける段階だけ。判定はサーバー側）。あれば、その段の線を URL へのリンクにする。
    """
    bars = []
    for i in range(1, total + 1):
        is_done = (i in done) if done is not None else i < current
        css = "stage done" if is_done else ("stage current" if i == current else "stage")
        href = (links or {}).get(i)
        if href:
            name = e(t(f"stage_name_{i}"))
            aria = ' aria-current="step"' if i == current else ""
            bars.append(f'<li class="{css}"><a href="{e(href)}" title="{name}" aria-label="{name}"{aria}></a></li>')
        else:
            bars.append(f'<li class="{css}"></li>')
    label = t("student_stage_label", current=current, total=total)
    role = "" if links else ' role="img"'
    return Raw(f'<div class="stage-line"><ol class="stage-bar"{role} aria-label="{e(label)}">' + "".join(bars)
               + f'</ol><span class="stage-note" aria-hidden="true">{e(label)}</span></div>')


# ---------------------------------------------------------------- 表

def table(headers: Sequence[str], rows: Iterable[Sequence[Any]], *, mono_cols: Sequence[int] = ()) -> Raw:
    """ふつうの表。セルは呼び出し側で escape 済みにする。"""
    head = "".join(f"<th>{e(h)}</th>" for h in headers)
    body = []
    for row in rows:
        cells = "".join(
            f'<td class="mono">{c}</td>' if i in mono_cols else f"<td>{c}</td>" for i, c in enumerate(row)
        )
        body.append(f"<tr>{cells}</tr>")
    return Raw(f"<table><tr>{head}</tr>{''.join(body)}</table>")


def link_table(headers: Sequence[str], rows: Iterable[tuple[str, Sequence[Any], bool]], *,
               sort_hrefs: Sequence[str | None] | None = None) -> Raw:
    """行全体を押せる表。rows の各要素は (行き先の URL, セル, 要確認か)。

    先頭のセルのリンクを行全体に広げ（CSS）、右端に > を置く。要確認の行は左に赤い帯と Check の印。
    sort_hrefs があれば、その見出しを並べ替えのリンクにする。
    """
    head_cells = []
    for i, h in enumerate(headers):
        href = sort_hrefs[i] if sort_hrefs and i < len(sort_hrefs) else None
        head_cells.append(f'<th><a class="sort" href="{e(href)}">{e(h)}</a></th>' if href else f"<th>{e(h)}</th>")
    head = "".join(head_cells) + '<th class="chev-col"></th>'
    body = []
    for href, cells, flagged in rows:
        tds = []
        for i, c in enumerate(cells):
            if i == 0:
                tds.append(f'<td><a class="row-anchor" href="{e(href)}">{c}</a></td>')
            else:
                tds.append(f"<td>{c}</td>")
        mark = check_mark() if flagged else ""
        css = "row-link flagged" if flagged else "row-link"
        body.append(f'<tr class="{css}">{"".join(tds)}<td class="chev">{mark}<span aria-hidden="true">&gt;</span></td></tr>')
    return Raw(f'<table class="link-table"><tr>{head}</tr>{"".join(body)}</table>')


# ---------------------------------------------------------------- コードの行につくコメント

CODE_CONTEXT = 3  # 印のある行の前後に、たたまずに見せる行数
MARK_KINDS = ("ok", "bad", "na", "mix")  # mix は、1 行に別々の判定が付いているとき


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def code_file(path: str, source: str, marks: Mapping[int, str], comments: Mapping[int, Sequence[Any]], *,
              anchor: str, head_extra: Any = "", context: int = CODE_CONTEXT,
              quiet: Mapping[int, Sequence[int]] | None = None) -> Raw:
    """1 つのファイルを行番号つきで見せ、印のある行のすぐ下にコメントを置く。

    marks は {行番号（1 始まり）: ok・bad・na・mix}、comments は {行番号: [escape 済みの HTML]}。
    印もコメントもない行は、前後 context 行を残して折りたたむ。各行の id は「{anchor}-L{行番号}」。
    quiet は {行番号: [主張の番号]}。注釈が Supported だけの行で、その範囲は「Lines a–b · n supported claims」に畳む
    （中の行の順は変えない。#id へのリンクでブラウザが開く）。連続して見せる行は、共通の字下げを外す。
    実在しない行番号は捨てるので、呼び出し側で先に確かめて別に見せる。
    """
    lines = source.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    total = len(lines)
    quiet = quiet or {}
    annotated = {m for m in {*marks, *comments} if 1 <= m <= total}

    def around(found: Any) -> set[int]:
        return {n for m in found for n in range(max(1, m - context), min(total, m + context) + 1)}

    keep = around(m for m in annotated if m not in quiet)
    quiet_keep = around(m for m in annotated if m in quiet) - keep

    def rows(first: int, last: int) -> str:
        texts = [lines[n - 1] for n in range(first, last + 1) if lines[n - 1].strip()]
        cut = min((_indent(x) for x in texts), default=0)
        out = []
        for n in range(first, last + 1):
            kind = marks.get(n)
            css = f"code-line mark mark-{kind if kind in MARK_KINDS else 'na'}" if kind else "code-line"
            body = "".join(str(c) for c in comments.get(n, ()))
            out.append(f'<div class="{css}" id="{e(anchor)}-L{n}"><span class="ln">{n}</span>'
                       f'<code>{e(lines[n - 1][cut:])}</code></div>{body}')
        return "".join(out)

    out: list[str] = []
    n = 1
    while n <= total:
        end = n
        if n in keep:
            while end < total and end + 1 in keep:
                end += 1
            out.append(rows(n, end))
        elif n in quiet_keep:
            while end < total and end + 1 in quiet_keep:
                end += 1
            claims = {c for m in range(n, end + 1) for c in quiet.get(m, ())}
            if claims:
                label = t("common_supported_lines" if len(claims) != 1 else "common_supported_lines_one",
                          first=n, last=end, count=len(claims))
                css = "code-fold code-quiet"
            else:  # 注釈のない前後の行だけの範囲
                label, css = t("common_show_lines", count=end - n + 1), "code-fold"
            out.append(f'<details class="{css}"><summary>{e(label)}</summary>{rows(n, end)}</details>')
        else:
            while end < total and end + 1 not in keep and end + 1 not in quiet_keep:
                end += 1
            out.append(f'<details class="code-fold"><summary>{e(t("common_show_lines", count=end - n + 1))}</summary>'
                       f'{rows(n, end)}</details>')
        n = end + 1
    return Raw(f'<div class="code-file"><div class="code-file-head"><span>{e(path)}</span>{head_extra}</div>'
               f'<div class="code-scroll"><div class="code-rows">{"".join(out)}</div></div></div>')


def review_comment(kind: str, label: str, body: Any, *, head_extra: Any = "", anchor: str = "") -> Raw:
    """コードの行の下に置くコメントの枠。kind と label は判定の札。body は escape 済みにする。"""
    ident = f' id="{e(anchor)}"' if anchor else ""
    return Raw(f'<div class="review-comment"{ident}><div class="review-comment-head">{chip(kind, label)}{head_extra}</div>{body}</div>')


def join(parts: list[str]) -> Raw:
    return join_raw(parts)
