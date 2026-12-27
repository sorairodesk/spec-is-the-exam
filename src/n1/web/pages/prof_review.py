"""教授の 1 人分の画面。点・記述の答え・AI の主張の確かめ（参考）・Right/Partly/Wrong・Oral・Finalize。

AI の確かめは保存済みの結果の再生を表示するだけで、点にならない。点になるのは教授が選んだ判定だけ（L5 が決める）。
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any, Mapping

from n1.web.render import Raw, escape as e
from n1.web.components import (MARK_KINDS, advance_button, button, card, chip, code_file, hidden, hint, panel,
                               pending_chip, review_comment, select, stats)
from n1.web.display_en import staff_text
from n1.web.format import jst, state_label
from n1.web.pages.student_change import id_with_text
from n1.web.pages.prof_grade import ORAL_LEVELS, ORAL_MODES, MAX_ORAL_MEMO, professor_grade
from n1.web.pages.prof_reasons import reason_text, score_label as score_text
from n1.web.services import get
from n1.web.strings import t

CHOICE_KEYS = (("right", "prof_right"), ("partly", "prof_partly"), ("wrong", "prof_wrong"))
DECIDE_STATES = ("FROZEN", "CHANGE_OPEN", "PREDICTING", "REVISING", "ORAL_PENDING", "READY")
# Part 2 の枠（Spec revision・Turn decision）を保存できる状態。影響予測の確定が前提（L5 の grade.py）。
P2_INPUT_STATES = ("REVISING", "ORAL_PENDING", "READY")
P2_FIELDS = ("p2_revision.spec_revision", "p2_turn_decision")
ITEM_LABELS = {
    "behavior": "prof_item_behavior", "spec": "prof_item_spec", "written": "prof_item_written",
    "change": "prof_item_change", "quick_check": "prof_item_quick_check", "slides": "prof_item_slides",
    "oral": "prof_item_oral",
}
WRITTEN_LABELS = {"stack_rationale": "prof_written_stack_rationale", "design_intent": "prof_written_design_intent"}
SLIDE_LABELS = {"craft": "prof_slides_craft", "delivery": "prof_slides_delivery"}
PART_LABELS = {"score": "prof_oral_score", "result": "prof_oral_result", "basis": "prof_oral_basis"}


def _choice_form(action: str, att: Any, request_id: str, extra: dict[str, str], choice: str, label: str, *,
                 chosen: bool, enabled: bool) -> str:
    fields = "".join(hidden(k, v) for k, v in extra.items())
    cls = "btn is-chosen" if chosen else "btn"
    mark = "✓ " if chosen else ""
    return (f'<form method="post" action="{e(action)}">{hidden("request_id", request_id)}'
            f'{hidden("revision", att.revision)}{fields}{hidden("choice", choice)}'
            f'<button type="submit" class="{cls}"{"" if enabled else " disabled"}>{e(mark + label)}</button></form>')


# 記述の判定が点になる割合。L5 の grading/written.py の CHOICES（right＝満点、partly＝半分、wrong＝0）と同じ
CHOICE_SHARE = {"right": Fraction(1), "partly": Fraction(1, 2), "wrong": Fraction(0)}


def _points_text(max_score: Any, key: str) -> str:
    """選ぶと付く点。最大点が数で読めるときだけ。読めなければ空（点は作らない）。"""
    if not isinstance(max_score, dict) or max_score.get("pending") or not isinstance(max_score.get("num"), int) \
            or not isinstance(max_score.get("den"), int) or max_score["den"] <= 0:
        return ""
    value = Fraction(max_score["num"], max_score["den"]) * CHOICE_SHARE[key]
    shown = str(value.numerator) if value.denominator == 1 else f"{float(value):g}"
    return t("prof_choice_points", points=shown)


def _decide_buttons(action: str, att: Any, request_id: str, extra: dict[str, str], current: str | None,
                    max_score: Any = None) -> str:
    enabled = att.state.value in DECIDE_STATES
    return '<div class="prof-decide">' + "".join(
        _choice_form(action, att, request_id, extra, key, t(label) + _points_text(max_score, key),
                     chosen=current == key, enabled=enabled)
        for key, label in CHOICE_KEYS) + "</div>"


def _score_cell(value: Any) -> str:
    """点の値。未定のときは Pending の札だけ（理由は title）。"""
    if isinstance(value, dict) and value.get("pending"):
        return pending_chip(reason_text(value.get("reason")) if value.get("reason") else "")
    return e(score_text(value))


def scores_block(grade: dict) -> str:
    view = grade["view"]
    return stats([(t("prof_before"), _score_cell(view.get("p1"))), (t("prof_after"), _score_cell(view.get("p2"))),
                  (t("prof_total"), _score_cell(view.get("total")))])


def items_table(grade: dict) -> Raw:
    rows = []
    for it in grade["items"]:
        rows.append(f'<tr><td>{e(t(ITEM_LABELS[it["item"]]))}</td>'
                    f'<td class="num">{_score_cell(it["earned"])} / {e(score_text(it["max"]))}</td></tr>')
    return Raw('<table class="prof-items">' + "".join(rows) + "</table>")


# 残りの決めることを、画面の区画へ振り分ける。L5 の理由（日本語の文字列）の先頭で見分ける
SECTIONS = (("written", "prof_written_head"), ("slides", "prof_slides_head"), ("scores", "prof_inputs_head"),
            ("quick", "prof_quick_head"), ("oral", "prof_oral_head"))
_SECTION_WORDS = (("口頭", "oral"), ("Quiz", "quick"), ("p1_judgment.stack_rationale", "written"),
                  ("p1_judgment.design_intent", "written"), ("p2_presentation", "slides"))


def section_of(reason: Any) -> str | None:
    text = str(reason)
    for word, section in _SECTION_WORDS:
        if word in text:
            return section
    if any(word in text for word in ("p1_judgment", "p2_revision", "p2_turn_decision", "影響予測")):
        return "scores"
    return None


STATE_KINDS = {"ORAL_PENDING": "warn", "READY": "info", "FINAL": "ok"}  # 一覧（Students）と同じ札の色


def top_row(att: Any) -> str:
    """見出しのすぐ下の 1 行：状態の札と、一覧へ戻るリンク。"""
    label = state_label(att.state.value)
    label = label[:1].upper() + label[1:]
    return (f'<div class="prof-toprow">{chip(STATE_KINDS.get(att.state.value, "na"), label)}'
            f'<a class="prof-back" href="/ui/roster">{e(t("prof_back"))}</a></div>')


def todo_block(review: dict, *, oral_shown: bool = True) -> str:
    """残りの決めること。件数だけを 1 行に出し、区画ごとの内訳は畳む（内部の理由の文は出さない）。

    口頭の区画をまだ描かない状態では、口頭の件数は飛び先のない文字だけにする。
    """
    missing = review.get("missing") or []
    if not missing:
        return f'<p class="prof-todo-none">{e(t("prof_todo_none"))}</p>'
    counts: dict[str, int] = {}
    for m in missing:
        counts[section_of(m) or "other"] = counts.get(section_of(m) or "other", 0) + 1
    links = []
    for key, label in SECTIONS:
        if key not in counts:
            continue
        inner = f'{e(t(label))} {chip("warn", str(counts[key]))}'
        links.append(f'<span class="todo-link">{inner}</span>' if key == "oral" and not oral_shown
                     else f'<a class="todo-link" href="#sec-{key}">{inner}</a>')
    if "other" in counts:
        links.append(f'<span class="todo-link">{e(t("prof_todo_other"))} {chip("warn", str(counts["other"]))}</span>')
    return (f'<details class="prof-todo"><summary>{e(t("prof_missing_head"))} {chip("warn", str(len(missing)))}</summary>'
            f'<div class="prof-todo-links">{"".join(links)}</div></details>')


def score_band(grade: dict) -> str:
    """Before・After・Total を 1 行に。名前と値を並べるだけ（内訳は下の「点の内訳」にある）。"""
    view = grade["view"]
    cells = [(t("prof_before"), view.get("p1")), (t("prof_after"), view.get("p2")), (t("prof_total"), view.get("total"))]
    return '<div class="prof-band-scores">' + "".join(
        f'<span class="prof-band-cell"><span class="prof-band-name">{e(k)}</span> <b>{_score_cell(v)}</b></span>'
        for k, v in cells) + "</div>"


def _max_total(grade: dict) -> str:
    """配点の合計（各項目の最大点が数で読めるときだけ）。"""
    total = Fraction(0)
    for it in grade["items"]:
        m = it.get("max")
        if not isinstance(m, dict) or m.get("pending") or not isinstance(m.get("num"), int) \
                or not isinstance(m.get("den"), int) or m["den"] <= 0:
            return ""
        total += Fraction(m["num"], m["den"])
    return str(total.numerator) if total.denominator == 1 else f"{float(total):g}"


def result_card(grade: dict) -> str:
    """採点が終わった答案：合計を大きく、7 項目の内訳を並べる。"""
    total = _score_cell((grade["view"] or {}).get("total"))
    cap = _max_total(grade)
    big = f'<span class="prof-result-total"><b>{total}</b>' + (f' <span class="prof-result-of">/ {e(cap)}</span>' if cap else "") + "</span>"
    cells = "".join(
        f'<li><span class="prof-result-name">{e(t(ITEM_LABELS[it["item"]]))}</span>'
        f'<span class="prof-result-pts">{_score_cell(it["earned"])} <span class="hint">/ {e(score_text(it["max"]))}</span></span></li>'
        for it in grade["items"])
    return card(f'<div class="prof-result"><div class="prof-result-head"><span class="prof-result-label">{e(t("prof_final_total"))}</span>{big}{chip("ok", t("prof_finalized"))}</div>'
                f'<ul class="prof-result-items">{cells}</ul></div>', cls="prof-summary prof-final")


def summary_card(att: Any, grade: dict, review: dict, request_id: str, m9_classified: bool | None,
                 *, oral_shown: bool = True) -> str:
    """最初の範囲を低く保つ：点と残りの件数は 1 行の帯、進むボタンは同じ段。"""
    if att.state.value == "FINAL" and grade.get("items"):
        return result_card(grade)
    return card(f'<div class="prof-sum-main">{score_band(grade)}{todo_block(review, oral_shown=oral_shown)}</div>'
                + action_section(att, review, request_id, m9_classified), cls="prof-summary")


VERDICTS = {"supported": "prof_claim_supported", "contradicted": "prof_claim_contradicted", "unverifiable": "prof_claim_unverifiable"}
VERDICT_KIND = {"supported": "ok", "contradicted": "bad", "unverifiable": "na"}
VERDICT_COUNT = {"supported": "prof_claim_n_supported", "contradicted": "prof_claim_n_contradicted",
                 "unverifiable": "prof_claim_n_unverifiable"}


_MARK_RANK = {"na": 0, "ok": 1, "bad": 2}


def _squash(text: Any) -> str:
    return " ".join(str(text).split())


def _evidence_html(ev: Any) -> str:
    if not isinstance(ev, dict):
        return ""
    return (f'<div class="claim-evidence"><div class="claim-evidence-ref">{e(ev.get("file"))}:{e(ev.get("line"))}</div>'
            f'<code>{e(ev.get("quote"))}</code></div>')


def _answer_quote(c: dict, answer: str | None) -> str:
    """学生の答えにある引用だけ。保存済みの結果は AI の返事のままなので、表示の時にも答えと照合する。"""
    quote = c.get("answer_quote")
    if not isinstance(quote, str) or not _squash(quote):
        return ""
    if answer is not None and _squash(quote) not in _squash(answer):
        return ""
    return quote


def _downgrade_note(c: dict) -> str:
    reasons = c.get("downgrade_reasons") if isinstance(c.get("downgrade_reasons"), list) else []
    quote_missing = "answer_quote_not_found" in reasons
    evidence_missing = "evidence_not_found" in reasons
    if quote_missing and evidence_missing:
        return t("prof_claim_downgraded_both")
    if quote_missing:
        return t("prof_claim_downgraded_quote")
    return t("prof_claim_downgraded")


def _dropped_note(c: dict) -> str:
    """コードに見つからず外した根拠の数。判定ごと下げたときは、下げた理由の文に任せる。"""
    dropped = c.get("dropped_evidence")
    if type(dropped) is not int or dropped <= 0 or c.get("downgrade_reasons"):
        return ""
    return t("prof_claim_dropped", n=dropped)


def _claim_texts(c: dict, answer: str | None, *, reason: bool = True, found: bool = False) -> list[str]:
    """主張の原文・学生の引用・理由・外した根拠の数。信用できない入力なので、すべて e() を通す。"""
    out = [f'<p class="claim-text">{e(c.get("claim"))}</p>']
    quote = _answer_quote(c, answer)
    if quote and _squash(quote) != _squash(c.get("claim")):
        out.append(f'<p class="claim-quote">{e(t("prof_claim_quote"))} <q>{e(quote)}</q></p>')
    if c.get("downgrade_reasons"):
        out.append(f'<p class="claim-downgraded">{e(_downgrade_note(c))}</p>')
    elif reason and c.get("reason") and _squash(c.get("reason")) != _squash(c.get("claim")):
        out.append(f'<p class="claim-reason">{e(c.get("reason"))}</p>')
    if _dropped_note(c):
        out.append(f'<p class="claim-dropped hint">{e(_dropped_note(c))}</p>')
    if found and not c.get("downgrade_reasons"):
        out.append(f'<p class="claim-found hint">{e(t("prof_claim_found"))}</p>')
    return out


def _verdict_label(verdict: str, downgraded: bool = False) -> str:
    """判定を付けたのは AI。コードに引用の行があるかを確かめるのはプログラム、点を決めるのは教授。

    引用が見つからずプログラムが Unverifiable に置き換えた主張（downgraded）だけ、AI の判定ではないと札で示す。
    """
    if downgraded:
        return t("prof_claim_program_unverifiable")
    return t("prof_claim_ai_verdict", verdict=t(VERDICTS[verdict]))


def _label_of(c: dict) -> str:
    return _verdict_label(_verdict_of(c), bool(c.get("downgrade_reasons")))


def _verdict_of(c: dict) -> str:
    return c.get("verdict") if c.get("verdict") in VERDICTS else "unverifiable"


def _claim_html(c: Any, answer: str | None = None) -> str:
    """主張 1 件（引用だけの形）。コードを読めないときと、根拠をコードに置けない主張に使う。"""
    c = c if isinstance(c, dict) else {}
    verdict = _verdict_of(c)
    evidence = c.get("evidence") if isinstance(c.get("evidence"), list) else []
    left = [f'<div class="claim-head"><span class="claim-verdict">{e(_label_of(c))}</span></div>']
    left += _claim_texts(c, answer)
    right = "".join(_evidence_html(ev) for ev in evidence)
    proof = f'<div class="claim-proof">{right}</div>' if right else ""
    return f'<div class="claim claim-{verdict}"><div class="claim-main">{"".join(left)}</div>{proof}</div>'


def _resolve_evidence(c: dict, files: Mapping[str, str]) -> list[dict]:
    """コードの本文と一致する根拠だけ（ファイルと行が実在し、行の文字が保存した引用と同じもの）。"""
    found = []
    evidence = c.get("evidence") if isinstance(c.get("evidence"), list) else []
    for ev in evidence:
        if not isinstance(ev, dict) or type(ev.get("line")) is not int or ev.get("file") not in files:
            continue
        lines = files[ev["file"]].split("\n")
        n = ev["line"]
        if 1 <= n <= len(lines) and lines[n - 1].strip() == str(ev.get("quote")).strip():
            found.append({"file": ev["file"], "line": n})
    return found


def _sort_claims(claims: list, files: Mapping[str, str]):
    """主張を、コードに置けるもの・根拠のないもの・引用だけのものに分ける。"""
    placed, no_evidence, quote_only = [], [], []
    for n, c in enumerate(claims, 1):
        c = c if isinstance(c, dict) else {}
        found = _resolve_evidence(c, files)
        has_evidence = isinstance(c.get("evidence"), list) and bool(c.get("evidence"))
        if found:
            placed.append((n, c, found))
        elif has_evidence:
            quote_only.append(c)
        else:
            no_evidence.append((n, c))
    return placed, no_evidence, quote_only


def _ref(ev: dict, here_file: str) -> str:
    """同じファイルの根拠は「line 13」、別のファイルは「ファイル:行」。"""
    return t("prof_claim_line", n=ev["line"]) if ev["file"] == here_file else f'{ev["file"]}:{ev["line"]}'


def _file_order(placed: list) -> list[str]:
    """食い違いの根拠があるファイルを先に、あとは名前順。最初の画面で食い違いのコードが見える。"""
    bad = {ev["file"] for _, c, found in placed if _verdict_of(c) == "contradicted" for ev in found}
    return sorted({ev["file"] for _, _, found in placed for ev in found}, key=lambda p: (p not in bad, p))


def _first_comments(placed: list, prefix: str) -> dict[str, str]:
    """判定ごとの、コードの並びで最初のコメントの id（件数の札のリンク先）。"""
    paths = _file_order(placed)
    best: dict[str, tuple[int, int, str]] = {}
    for n, c, found in placed:
        verdict = _verdict_of(c)
        for k, ev in enumerate(found, 1):
            key = (paths.index(ev["file"]), ev["line"], f"{prefix}-c{n}-e{k}")
            if verdict not in best or key < best[verdict]:
                best[verdict] = key
    return {v: key[2] for v, key in best.items()}


def _contradicted_list(placed: list, prefix: str, files: Mapping[str, str]) -> str:
    """学生の書いたことと食い違った主張だけの、赤みのある箱。1 主張 1 行と、根拠へのリンク。"""
    rows = []
    for n, c, found in placed:
        if _verdict_of(c) != "contradicted":
            continue
        ev = found[0]
        shown = files[ev["file"]].split("\n")[ev["line"] - 1].strip()
        rows.append(f'<li><span class="claim-no">{e(t("prof_claim_number", n=n))}</span> '
                    f'<span class="claim-bad-text">{e(_squash(c.get("claim"))[:160])}</span> '
                    f'<a class="claim-bad-refs" href="#{e(prefix)}-c{n}-e1">{e(t("prof_claim_view_evidence"))}</a>'
                    f'<span class="claim-bad-code"><span class="claim-bad-loc">{e(ev["file"])}:{ev["line"]}</span>'
                    f'<code>{e(shown)}</code></span></li>')
    if not rows:
        return ""
    return (f'<div class="claim-bad-list" role="group"><h5>{e(t("prof_claim_bad_list"))} ({len(rows)})</h5>'
            f'<ul>{"".join(rows)}</ul></div>')


def _supported_line(c: dict, n: int, body: str, anchor: str) -> Raw:
    """Supported のコメントは 1 行にたたむ。開くと主張・引用・理由が読める。外した根拠があることは、たたんだままでも見える。"""
    dropped = (f' <span class="claim-one-dropped">{e(t("prof_claim_dropped_short", n=c["dropped_evidence"]))}</span>'
               if _dropped_note(c) else "")
    return Raw(f'<details class="claim-one" id="{e(anchor)}"><summary>{chip("ok", _verdict_label("supported"))} '
               f'<span class="claim-no">{e(t("prof_claim_number", n=n))}</span> '
               f'<span class="claim-one-text">{e(_squash(c.get("claim")))}</span>{dropped}</summary>'
               f'<div class="claim-one-body">{body}</div></details>')


def claim_review(claims: list, files: Mapping[str, str], answer: str | None, prefix: str, parts: list | None = None) -> str:
    """GitHub のインラインレビューの形。根拠の行に色、そのすぐ下に主張のコメント。

    - 根拠をコードに置ける主張：ファイルごとにまとめ、根拠の行の下にコメントを置く。複数の根拠は互いにリンクする。
      2 つ目以降の根拠は、枠のない細い帯にする。
    - 根拠のない主張：別の枠に「No evidence in the code」と出す。
    - 根拠はあるがコードに置けない主張：引用だけの形で出す。
    """
    placed, no_evidence, quote_only = parts or _sort_claims(claims, files)
    paths = _file_order(placed)
    anchors = {path: f"{prefix}-f{i}" for i, path in enumerate(paths, 1)}
    marks = {p: {} for p in paths}
    comments: dict[str, dict[int, list]] = {p: {} for p in paths}
    supported_at: dict[str, dict[int, list[int]]] = {p: {} for p in paths}
    for n, c, found in placed:
        verdict = _verdict_of(c)
        if verdict == "supported":
            for ev in found:
                supported_at[ev["file"]].setdefault(ev["line"], []).append(n)
        kind, label = VERDICT_KIND[verdict], _label_of(c)
        ids = [f"{prefix}-c{n}-e{k}" for k in range(1, len(found) + 1)]
        for k, ev in enumerate(found, 1):
            here = marks[ev["file"]].get(ev["line"])
            if here is None:
                marks[ev["file"]][ev["line"]] = kind
            elif here != kind:
                # 同じ行に別の判定が混ざる行は中立の "mix"。components が未対応の間は、重いほうの色にする
                marks[ev["file"]][ev["line"]] = "mix" if "mix" in MARK_KINDS else max(here, kind, key=_MARK_RANK.get)
            head = f'<span class="claim-no">{e(t("prof_claim_number", n=n))}</span>'
            if k == 1:
                texts = _claim_texts(c, answer, found=True)
                more = ""
                if len(found) > 1:
                    also = " ".join(f'<a href="#{e(ids[j - 1])}">{e(_ref(f, ev["file"]))}</a>'
                                    for j, f in enumerate(found, 1) if j != 1)
                    more = f'<p class="claim-links">{e(t("prof_claim_also"))} {also}</p>'
                if verdict == "supported":
                    item = _supported_line(c, n, "".join(texts[1:]) + more, ids[k - 1])
                else:
                    item = review_comment(kind, label, "".join(texts) + more, head_extra=head, anchor=ids[k - 1])
            else:
                nxt = ids[k % len(found)]
                item = Raw(f'<div class="claim-more" id="{e(ids[k - 1])}">{chip(kind, label)} {head} '
                           f'<span class="claim-more-of">{e(t("prof_claim_evidence_of", k=k, n=len(found)))}</span> '
                           f'<a href="#{e(ids[0])}">{e(t("prof_claim_back"))}</a> '
                           f'<a href="#{e(nxt)}">{e(t("prof_claim_next"))}</a></div>')
            comments[ev["file"]].setdefault(ev["line"], []).append(item)
    out = ['<div class="claim-files">']
    for path in paths:
        # 注釈が Supported だけの行は畳む（別の判定が同じ行にあれば、その行の印は ok でなくなる）
        quiet = {ln: ns for ln, ns in supported_at[path].items() if marks[path].get(ln) == "ok"}
        out.append(str(code_file(path, files[path], marks[path], comments[path], anchor=anchors[path], quiet=quiet)))
    out.append("</div>")
    if no_evidence:
        body = "".join(
            f'<div class="claim-none-item"><span class="claim-no">{e(t("prof_claim_number", n=n))}</span> '
            f'{chip(VERDICT_KIND[_verdict_of(c)], _label_of(c))}'
            + "".join(_claim_texts(c, answer)) + "</div>" for n, c in no_evidence)
        out.append(f'<div class="claim-no-evidence"><h5>{e(t("prof_claim_no_evidence"))}</h5>'
                   f'<p class="hint">{e(t("prof_claim_no_evidence_note"))}</p>{body}</div>')
    if quote_only:
        out.append("".join(_claim_html(c, answer) for c in quote_only))
    return "".join(out)


def _count_chips(claims: list, links: Mapping[str, str] | None = None) -> str:
    """判定ごとの件数の札。コードに置けた判定は、その最初のコメントへのリンクにする。"""
    counts = {v: 0 for v in VERDICTS}
    for c in claims:
        counts[_verdict_of(c if isinstance(c, dict) else {})] += 1
    out = []
    for v in VERDICTS:
        if not counts[v]:
            continue
        label = chip(VERDICT_KIND[v], t(VERDICT_COUNT[v], n=counts[v]))
        out.append(f'<a class="claim-count-link" href="#{e(links[v])}">{label}</a>' if links and v in links else label)
    return '<div class="claim-counts">' + "".join(out) + "</div>"


def claim_check_block(att: Any, item_id: str, check: Any, request_id: str, *, mode: str, has_answer: bool,
                      answer: str | None = None, files: Mapping[str, str] | None = None) -> str:
    """AI が分けた主張ごとの確かめ。保存済みの結果の再生で、点にならない。判定が見た目で先に選ばれることもない。

    files はこの結果の根拠になったコード全体。あれば GitHub のインラインレビューの形に、なければ引用だけを出す。
    """
    head = f'<h4>{e(t("prof_claim_head"))}</h4>'
    enabled = att.state.value in DECIDE_STATES
    button_html = ""
    if mode != "off" and has_answer and enabled:  # 今は使えない（採点後など）ときは出さない
        action = f"/ui/roster/{att.attempt_id}/claim-check/{item_id}"
        button_html = (f'<form method="post" action="{e(action)}" class="claim-form">{hidden("request_id", request_id)}'
                       f'{hidden("revision", att.revision)}<button type="submit" class="btn claim-check-run">'
                       f'{e(t("prof_claim_run"))}</button></form>')
    out = [f'<div class="claim-check" data-item="{e(item_id)}">']
    tail: list[str] = []
    counts = ""
    if not isinstance(check, dict):
        tail.append(f'<p class="claim-none hint">{e(t("prof_claim_off") if mode == "off" else t("prof_claim_none"))}</p>')
    elif check.get("outcome") != "ok":
        tail.append(f'<p class="claim-none hint">{e(t("prof_claim_unavailable"))}</p>')
    else:
        live = check.get("mode") == "live"
        claims = check.get("claims") if isinstance(check.get("claims"), list) else []
        parts = _sort_claims(claims, files) if files else None
        if parts:
            out.append(_contradicted_list(parts[0], f"cc-{item_id}", files))
        if claims:
            counts = _count_chips(claims, _first_comments(parts[0], f"cc-{item_id}") if parts else None)
        meta = t("prof_claim_meta", model=check.get("model") or "?", when=jst(check.get("generated_at_utc")))
        tail.append(f'<details class="{"claim-live" if live else "claim-replayed"}"><summary>'
                    f'{e(t("prof_claim_live" if live else "prof_claim_replayed"))}</summary>'
                    f'<p class="claim-meta hint">{e(meta)}</p></details>')
        if not claims:
            tail.append(f'<p class="claim-none hint">{e(t("prof_claim_empty"))}</p>')
        elif files:
            tail.append(claim_review(claims, files, answer, f"cc-{item_id}", parts))
        else:
            tail.append("".join(_claim_html(c, answer) for c in claims))
    out.append(f'<div class="claim-check-head">{head}{counts}{button_html}</div>')
    out += tail
    out.append(f'<p class="claim-note hint">{e(t("prof_claim_note"))}</p></div>')
    return "".join(out)


def _answer_peek(body: str, lines: int = 1) -> tuple[str, bool]:
    """答えの先頭の数行（空行は飛ばす）と、それより後ろがあるか。"""
    rows = [r for r in str(body).splitlines() if r.strip()]
    return "\n".join(rows[:lines]), len(rows) > lines or any(len(r) > 160 for r in rows[:lines])


def _answer_html(answer: Any, *, folded: bool) -> str:
    """学生の答え。AI の判定とコードを先に見せたいときは、先頭 2 行だけを見せて残りは畳む（本文は HTML に残る）。"""
    if not answer:
        return hint(t("prof_no_answer"))
    box = f'<div class="prof-answer">{e(answer["body"])}</div>'
    if not folded:
        return box
    peek, more = _answer_peek(answer["body"])
    if not more:
        return box
    return (f'<details class="prof-answer-fold"><summary><span class="prof-answer-peek">{e(peek)}</span>'
            f'<span class="prof-answer-more">{e(t("prof_answer_fold"))}</span></summary>{box}</details>')


def written_section(att: Any, review: dict, request_id: str, code: Mapping[str, Mapping[str, str]] | None = None) -> str:
    """記述の答えと AI の確かめ（主役）。code は {項目: {パス: コード全体}}。教授の判定ボタンは主張と同じ項目の中に置く。"""
    parts = []
    for item in review["items"]:
        item_id = item["item_id"]
        answer, decision = item["answer"], item["decision"]
        current = decision.get("choice") if isinstance(decision, dict) else None
        body = [f'<section class="written-item" id="sec-written-{e(item_id)}"><h3>{e(t(WRITTEN_LABELS[item_id]))} '
                f'<span class="hint">{_score_cell(item["points"])} / {e(score_text(item["max"]))}</span></h3>']
        check = item.get("claim_check")
        shown_ok = isinstance(check, dict) and check.get("outcome") == "ok"
        body.append(_answer_html(answer, folded=shown_ok and bool((code or {}).get(item_id))))
        body.append(claim_check_block(att, item_id, check, request_id, mode=review.get("claim_check_mode") or "off",
                                      has_answer=bool(answer), answer=answer["body"] if answer else None,
                                      files=(code or {}).get(item_id) if shown_ok else None))
        action = f"/ui/roster/{att.attempt_id}/decision/{item_id}"
        extra = {"claim_check_sha256": str(check["result_sha256"])} if shown_ok and check.get("result_sha256") else {}
        sticky = " is-sticky" if att.state.value in DECIDE_STATES else ""
        body.append(f'<div class="prof-decide-bar{sticky}"><span class="prof-decide-label">'
                    f'{e(t("prof_decide_label", item=t(WRITTEN_LABELS[item_id])))}</span>'
                    + _decide_buttons(action, att, request_id, extra, current, item["max"]) + "</div></section>")
        parts.append("".join(body))
    return (f'<section class="panel card" id="sec-written"><h2>{e(t("prof_written_head"))}</h2>'
            f'{"".join(parts)}</section>')


def _sec(key: str, heading: str, body: str) -> str:
    """見出しつきのカード。画面の上の「残りの決めること」から # のリンクで飛べるよう id を付ける。"""
    return f'<section class="panel card" id="sec-{e(key)}"><h2>{e(heading)}</h2>{body}</section>'


def items_table_section(grade: dict) -> str:
    return f'<section class="panel card"><h2>{e(t("prof_items_head"))}</h2>{items_table(grade)}</section>'


def more_details(body: str) -> str:
    """診断・読み取りの記録・時間の入力などの補助。判定のじゃまにならないよう畳む。"""
    return (f'<details class="prof-more"><summary>{e(t("prof_more_head"))}</summary>'
            f'<div class="prof-more-body">{body}</div></details>')


def slides_section(att: Any, review: dict, request_id: str, slide_levels: dict[str, dict]) -> str:
    """slide_levels: 欄 → {right, partly, wrong の level 文字列, current: 選んだ判定か None}"""
    parts = []
    for field in ("craft", "delivery"):
        info = slide_levels.get(field)
        if info is None:
            continue
        action = f"/ui/roster/{att.attempt_id}/presentation"
        current_score = review["presentation"].get(field)
        parts.append(f'<h3>{e(t(SLIDE_LABELS[field]))} <span class="hint">{e(score_text(current_score)) if current_score else e(t("prof_not_decided"))}</span></h3>'
                     + _decide_buttons(action, att, request_id, {"field": field}, info["current"]))
    return _sec("slides", t("prof_slides_head"), "".join(parts))


def oral_section(att: Any, card_data: dict, parts_by_q: dict, request_id: str) -> str:
    target = card_data.get("target") or {}
    variants = card_data.get("variants") or {}
    questions = card_data.get("questions") or {}
    open_ = att.state.value == "ORAL_PENDING"
    out = []
    for q, names in parts_by_q.items():
        status = questions.get(q) or {}
        out.append(f'<h3>{e(t("prof_oral_question", q=q.lstrip("q")))} <span class="hint">{e(t("prof_oral_current"))} {_score_cell(status.get("score"))}</span></h3>')
        if not open_:
            continue
        form = [f'<form method="post" class="prof-form" action="/ui/roster/{e(att.attempt_id)}/oral">',
                hidden("request_id", request_id), hidden("revision", att.revision), hidden("question_id", q),
                hidden("clause_id", card_data.get("clause_id") or ""),
                hidden("target_spec_sha", target.get("spec_sha") or ""),
                hidden("target_code_sha", target.get("code_sha") or ""),
                hidden("target_student_test_sha", target.get("student_test_sha") or "")]
        form.append(f'<fieldset><legend>{e(t("prof_oral_variant"))}</legend>')
        for v in variants.get(q) or []:
            form.append(f'<label class="prof-variant"><input type="radio" name="question_variant_id" value="{e(get(v, "id"))}"> {e(staff_text(get(v, "text")))}</label>')
        form.append("</fieldset>")
        for name in names:
            form.append(f'<label class="prof-field"><span>{e(t(PART_LABELS.get(name, "prof_oral_score")))}</span>{select("part_" + name, ORAL_LEVELS)}</label>')
        modes = [(v, t(k.replace("oral_mode_", "prof_oral_"))) for v, k in ORAL_MODES]
        form.append(f'<label class="prof-field"><span>{e(t("prof_oral_mode"))}</span>{select("mode", modes)}</label>')
        form.append(f'<label class="prof-field"><span>{e(t("prof_oral_memo"))}</span><textarea class="input" name="memo" rows="2" maxlength="{MAX_ORAL_MEMO}"></textarea></label>')
        form.append(button(t("prof_oral_record", q=q.lstrip("q"))) + "</form>")
        out.append("".join(form))
    return _sec("oral", t("prof_oral_head"), "".join(out))


def _selected_options(options: list[tuple[str, str]], current: str | None, blank: str) -> str:
    opts = [f'<option value=""{" selected" if current is None else ""}>{e(blank)}</option>']
    opts += [f'<option value="{e(v)}"{" selected" if v == current else ""}>{e(label)}</option>' for v, label in options]
    return "".join(opts)


def _affected_html(ids: list[str], texts: Mapping[str, str] | None) -> str:
    """学生が挙げた影響の番号（台帳の番号）。学生の Part 1 の仕様に同じ番号の文があれば、学生の仕様の文だと分かる形で添える。"""
    if not texts:
        return e(" ".join(ids))
    return '<ul class="rule-id-list">' + "".join(f"<li>{id_with_text(i, texts, own=False)}</li>" for i in ids) + "</ul>"


def ticket_rows(ticket: dict | None, texts: Mapping[str, str] | None = None) -> str:
    """学生の変更票（転換判断の根拠）。Turn decision の行の下に出す。"""
    if ticket is None:
        return f'<tr><td colspan="2" class="hint">{e(t("prof_ticket_none"))}</td></tr>'
    rows = [(t("student_ticket_variant"), ticket["variant"]), (t("student_ticket_invariant"), ticket["invariant"]),
            (t("student_ticket_affected"), Raw(_affected_html(ticket["affected"], texts)))]
    for n, option in enumerate(ticket["options"], 1):
        mark = " ✓" if n == ticket["recommendation"] else ""
        rows.append((t("student_ticket_option", n=n) + mark, f'{option["title"]} / {option["cost"]}'))
    rows += [(t("student_ticket_reason"), ticket["reason"]), (t("student_ticket_cost"), ticket["cost"])]
    inner = "".join(f"<tr><th>{e(k)}</th><td>{v if isinstance(v, Raw) else e(v)}</td></tr>" for k, v in rows)
    return (f'<tr><td colspan="2"><div class="ticket-view"><strong>{e(t("prof_ticket_head"))}</strong>'
            f'<table>{inner}</table></div></td></tr>')


def inputs_section(att: Any, fields: list[dict], request_id: str, ticket: dict | None = None,
                   texts: Mapping[str, str] | None = None) -> str:
    """Spec revision・Turn decision などの教授の枠。選べる段階と今の値は L5 の rubric から来る。"""
    if not fields:
        return ""
    in_state = att.state.value in DECIDE_STATES
    rows = []
    open_count = 0
    for f in fields:
        # Part 2 の枠は、影響予測が確定する REVISING から。それより前は L5 が 409 にする。
        field_open = in_state and (f["key"] not in P2_FIELDS or att.state.value in P2_INPUT_STATES)
        open_count += field_open
        select_html = (f'<select class="input" name="{e(f["key"])}"{"" if field_open else " disabled"}>'
                       + _selected_options(f["options"], f["current"], t("prof_input_unchanged")) + "</select>")
        rows.append(f'<tr><th>{e(t(f["label"]))}</th><td>{select_html}</td></tr>')
        if f["key"] == "p2_turn_decision":
            rows.append(ticket_rows(ticket, texts))
    form = (f'<form method="post" action="/ui/roster/{e(att.attempt_id)}/inputs">{hidden("request_id", request_id)}'
            f'{hidden("revision", att.revision)}<table class="prof-fields">' + "".join(rows) + "</table>"
            + button(t("prof_input_save"), disabled=not open_count) + "</form>")
    if not in_state:
        note = hint(t("prof_input_locked"))
    elif open_count < len(fields):
        note = hint(t("prof_input_p2_locked"))
    else:
        note = ""
    return _sec("scores", t("prof_inputs_head"), note + form)


def quick_check_section(att: Any, rows: list[dict], q4_options: list[tuple[str, str]], request_id: str) -> str:
    """Quick check の答え（Q4）と、教授の採点。Q4 を採点できるのは ORAL_PENDING の間だけ（L5）。"""
    if not rows:
        return _sec("quick", t("prof_quick_head"), hint(t("prof_quick_none")))
    open_ = att.state.value == "ORAL_PENDING"
    parts = []
    for r in rows:
        record = r["record"] if isinstance(r["record"], dict) else None
        parts.append(f'<h3>{e(t("prof_quick_slot", n=r["slot"]))}</h3>'
                     f'<h4>{e(t("prof_quick_answer"))}</h4><pre class="answer">{e(r["q4_text"])}</pre>')
        if record is not None:
            parts.append(hint(t("prof_quick_scored", a=record.get("q4_a"), b=record.get("q4_b"))))
        if not open_:
            continue
        current_a = None if record is None else _q4_value(record.get("q4_a"))
        current_b = None if record is None else _q4_value(record.get("q4_b"))
        parts.append(
            f'<form method="post" class="prof-form" action="/ui/roster/{e(att.attempt_id)}/quizzes/{e(r["quiz_id"])}/q4">'
            f'{hidden("request_id", request_id)}{hidden("revision", att.revision)}{hidden("answer_id", r["answer_id"])}'
            f'<label class="prof-field"><span>{e(t("prof_quick_a"))}</span><select class="input" name="q4_a">'
            + _selected_options(q4_options, current_a, "—") + "</select></label>"
            f'<label class="prof-field"><span>{e(t("prof_quick_b"))}</span><select class="input" name="q4_b">'
            + _selected_options(q4_options, current_b, "—") + "</select></label>"
            + button(t("prof_quick_save")) + "</form>")
    if not open_:
        parts.append(hint(t("prof_quick_oral_only")))
    return _sec("quick", t("prof_quick_head"), "".join(parts))


def _q4_value(stored: Any) -> str | None:
    """DB の "0.5" をフォームの値 "1/2" に戻す。それ以外は 0・1 のまま。"""
    if stored is None:
        return None
    text = str(stored)
    return "1/2" if text in ("0.5", "1/2") else text


def m9_section(att: Any, classification: Any, batches: list, request_id: str, *, connected: bool,
               batch_form: Any) -> str:
    """M9 の区分と、バッチを走らせる口。Finalize の前に、この答案が M9 のバッチに入っている必要がある（L5）。"""
    from n1.web.pages.prof_m9 import m9_batches, m9_classification

    if not connected:
        return panel(t("prof_m9_head"), batch_form)
    body = [m9_classification(classification)]
    if not isinstance(classification, dict) and att.state.value == "READY":
        body.append(hint(t("prof_m9_needed")))
    body.append(f'<h3>{e(t("prof_m9_batches"))}</h3>')
    body += [m9_batches(batches), batch_form]
    return panel(t("prof_m9_head"), "".join(str(b) for b in body))


BLOCKER_KEYS = {"m9_unclassified": "prof_blocker_m9_unclassified",
                "amendment_pending": "prof_blocker_amendment_pending"}


def finalize_decision(review: dict, m9_classified: bool | None) -> tuple[bool, list[str]]:
    """Finalize を押せるか、押せない理由（文言）。L5 の finalize_blockers があればそれだけを見る。

    ない（古い L5）ときは can_finalize に M9 の分類の確認を足す。m9_classified が None なら分類を読めなかったので、
    サーバーの判定に任せる。
    """
    blockers = review.get("finalize_blockers")
    if isinstance(blockers, (list, tuple)):
        reasons = [t(BLOCKER_KEYS[c]) if c in BLOCKER_KEYS else t("prof_blocker_other", code=c) for c in blockers]
        return not blockers and bool(review.get("can_finalize", True)), reasons
    can = bool(review.get("can_finalize"))
    if can and m9_classified is False:
        return False, [t(BLOCKER_KEYS["m9_unclassified"])]
    return can, []


def action_section(att: Any, review: dict, request_id: str, m9_classified: bool | None = None) -> str:
    base = f"/ui/roster/{att.attempt_id}"
    state = att.state.value
    missing = review.get("missing") or []
    body = []
    if state == "FINAL":
        body.append(f'<p>{e(t("prof_finalized"))}</p>')
    elif state == "READY":
        can, reasons = finalize_decision(review, m9_classified)
        if reasons:
            body.append('<ul class="hint">' + "".join(f"<li>{e(r)}</li>" for r in reasons) + "</ul>")
        body.append(_post(f"{base}/finalize", request_id, att.revision, t("prof_finalize"), enabled=can,
                          why=t("prof_finalize_why_ready")))
    elif state == "ORAL_PENDING":
        body.append(_post(f"{base}/ready", request_id, att.revision, t("prof_mark_ready"), enabled=not missing,
                          why=t("prof_ready_why")))
    else:
        body.append(_post(f"{base}/finalize", request_id, att.revision, t("prof_finalize"), enabled=False,
                          why=t("prof_finalize_why_state")))
    return '<div class="prof-action">' + "".join(body) + "</div>"


def _post(action: str, request_id: str, revision: Any, label: str, *, enabled: bool, why: str = "") -> str:
    """押せないときは、ボタンを薄くし、理由を 1 行添える（サーバー側の検査は変えない）。"""
    reason = "" if enabled or not why else f'<p class="hint disabled-reason">{e(why)}</p>'
    return (f'<form method="post" action="{e(action)}">{hidden("request_id", request_id)}{hidden("revision", revision)}'
            f'{advance_button(label, disabled=not enabled)}{reason}</form>')


def v1_body(grade: dict, att: Any) -> str:
    return (scores_block(grade) + str(professor_grade(grade["view"], None))
            + f'<p><a class="btn" href="/ui/attempts/{e(att.attempt_id)}">{e(t("prof_open_record"))}</a></p>')
