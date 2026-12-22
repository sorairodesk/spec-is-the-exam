"""F01-F14 の教材担当版オラクル（G2 の期待値を作るためのもの）。

L3 の実装とは独立に書いた判定で、fixture 3件に対する期待値を機械的に作り、
build_assets.py が手書きの意図（INTENDED）と照合する。L3 はこれを import しない。
位置は {"path", "start", "end"}。本文のない表の問題は start=end=0 とする。
"""

from __future__ import annotations

import json
import re
import unicodedata

EARS_EN = re.compile(r"^\s*(WHEN|WHILE|IF|WHERE)\b.+\bSHALL\b.+")
EARS_JA = re.compile(r"^.+(とき|場合|間)[、,].+(しなければならない|すること|する)。?\s*$")
ID_TOKEN = re.compile(r"(?<![A-Za-z0-9])(?:T|C)-[A-Za-z0-9_]+")
FIELD_ORDER = ("purpose", "io", "classes", "acceptance", "tradeoffs")


def loc(path, start=0, end=0):
    return {"path": path, "start": start, "end": end}


def span_of(path, text):
    return loc(path, 0, len(text))


def text_slots(spec):
    """F06 などが走査する本文の (path, text) を決まった順序で返す。"""
    for name in FIELD_ORDER:
        yield "fields." + name, spec["fields"].get(name, "")
    for r in spec["requirements"]:
        yield "requirements[%s].text" % r["id"], r["text"]
    for a in spec["acceptance_criteria"]:
        yield "acceptance_criteria[%s].text" % a["id"], a["text"]


def _nfkc_lf(text):
    return unicodedata.normalize("NFKC", text).replace("\r\n", "\n").replace("\r", "\n")


def _segments(text):
    """NFKC を区間ごとにかけても全文にかけた結果と同じになる区間 [s, e) に分ける。

    区切ってよいのは、次の文字が結合文字でなく（combining == 0）、その文字を前の区間に
    つないでも正規化の結果が「前の区間の結果 + その文字の結果」と変わらない位置だけ。
    結合濁点（U+3099）のような後続の結合文字や、合成し合う starter の並びは同じ区間に入る。
    CR LF も1つの区間にする（LF 1文字に直すため）。
    """
    segs, start = [], 0
    for i in range(1, len(text)):
        ch = text[i]
        if text[i - 1] == "\r" and ch == "\n":
            continue
        if unicodedata.combining(ch) != 0:
            continue
        if _nfkc_lf(text[start:i + 1]) != _nfkc_lf(text[start:i]) + _nfkc_lf(ch):
            continue
        segs.append((start, i))
        start = i
    if text:
        segs.append((start, len(text)))
    return segs


def normalize_with_map(text):
    """文字列全体を NFKC・LF に正規化し、正規化後の各文字に元の区間 [s, e) を対応させる。

    戻り値は (正規化後の文字列, 開始位置の表, 終了位置の表)。正規化後の位置 p..q-1 の一致は、
    元の文字列の starts[p]..ends[q-1] に戻す。
    """
    chars, starts, ends = [], [], []
    for s, e in _segments(text):
        for n in _nfkc_lf(text[s:e]):
            chars.append(n)
            starts.append(s)
            ends.append(e)
    norm = "".join(chars)
    assert norm == _nfkc_lf(text), "区間ごとの正規化が全文の正規化と一致しない"
    return norm, starts, ends


def _is_word(ch):
    return ch.isascii() and (ch.isalnum() or ch == "_")


def scan_terms(text, entries):
    """辞書語を最長一致・重複なしで探し、元の文字列の位置で返す。"""
    norm, starts, ends = normalize_with_map(text)
    folded = norm.casefold()
    if len(folded) != len(norm):
        folded = norm  # 長さが変わる文字は教材の fixture に無い
    found = []
    for e in entries:
        term = unicodedata.normalize("NFKC", e["term"])
        if e["lang"] == "en":
            term = term.casefold()
            hay = folded
        else:
            hay = norm
        start = 0
        while True:
            p = hay.find(term, start)
            if p < 0:
                break
            q = p + len(term)
            ok = True
            if e["lang"] == "en":
                if p > 0 and _is_word(hay[p - 1]):
                    ok = False
                if q < len(hay) and _is_word(hay[q]):
                    ok = False
            if ok:
                found.append((p, q, e))
            start = p + 1
    found.sort(key=lambda t: (-(t[1] - t[0]), t[0]))
    taken, used = [], set()
    for p, q, e in found:
        if any(k in used for k in range(p, q)):
            continue
        used.update(range(p, q))
        taken.append((p, q, e))
    taken.sort()
    return [(starts[p], ends[q - 1], e) for p, q, e in taken]


def _sentences(text):
    pos = 0
    for m in re.finditer(r"[^。.\n]+[。.]?", text):
        yield m.start(), m.group()
        pos = m.end()


def run_rules(spec, dictionary, phase="p1"):
    out = {}
    fields = spec["fields"]
    reqs, acs = spec["requirements"], spec["acceptance_criteria"]

    # F01
    tables = {
        "purpose": [], "io": spec["io_defs"], "classes": list(spec["classes_def"]) + list(spec["terms"]),
        "acceptance": list(reqs) + list(acs), "tradeoffs": list(spec["out_of_scope"]) + list(spec["tradeoff_items"]),
    }
    empty = [n for n in FIELD_ORDER if fields.get(n, "").strip() == "" and not tables[n]]
    if phase == "draft":
        out["F01"] = ("na", [], {})
    elif empty:
        out["F01"] = ("missing", [span_of("fields." + n, fields.get(n, "")) for n in empty], {"empty_fields": empty})
    else:
        out["F01"] = ("pass", [], {})

    # F02
    if not acs:
        out["F02"] = ("na", [], {})
    else:
        bad = []
        for a in acs:
            t = unicodedata.normalize("NFKC", a["text"]).replace("\r\n", "\n")
            if not (EARS_EN.match(t) or EARS_JA.match(t)):
                bad.append(a)
        rate_ok = (len(acs) - len(bad)) * 5 >= 4 * len(acs)
        out["F02"] = ("pass" if rate_ok else "flag",
                      [] if rate_ok else [span_of("acceptance_criteria[%s].text" % a["id"], a["text"]) for a in bad],
                      {"matched": len(acs) - len(bad), "total": len(acs)})

    # F03
    bad = []
    for d in spec["io_defs"]:
        if not (d.get("types") and d.get("range") and d.get("boundary_examples")):
            bad.append(loc("io_defs[%s]" % d["id"]))
    if not spec["io_defs"]:
        out["F03"] = ("missing", [span_of("fields.io", fields.get("io", ""))], {})
    elif bad:
        out["F03"] = ("missing", bad, {})
    else:
        out["F03"] = ("pass", [], {})

    # F04
    ok = any(a.get("error_tag") and a.get("expected") for a in acs)
    out["F04"] = ("pass", [], {}) if ok else ("missing", [loc("acceptance_criteria")], {})

    # F05
    oos = spec["out_of_scope"]
    ok = bool(oos) and all(str(x).strip() for x in oos)
    out["F05"] = ("pass", [], {}) if ok else ("missing", [loc("out_of_scope")], {})

    # F06 / F07
    vague = [e for e in dictionary["entries"] if e["category"] in ("vague", "open_list")]
    unver = [e for e in dictionary["entries"] if e["category"] == "unverifiable"]
    hits6, hits7 = [], []
    for path, text in text_slots(spec):
        for s, e, ent in scan_terms(text, vague):
            hits6.append((loc(path, s, e), ent["id"]))
        for s, e, ent in scan_terms(text, unver):
            hits7.append((loc(path, s, e), ent["id"]))
    out["F06"] = ("flag", [h[0] for h in hits6], {"entries": [h[1] for h in hits6]}) if hits6 else ("pass", [], {})
    empty_exp = [a for a in acs if not a.get("expected")]
    if not acs:
        out["F07"] = ("na", [], {})
    elif hits7 or empty_exp:
        locs = [h[0] for h in hits7] + [span_of("acceptance_criteria[%s].text" % a["id"], a["text"]) for a in empty_exp]
        out["F07"] = ("flag", locs, {"entries": [h[1] for h in hits7], "empty_expected": [a["id"] for a in empty_exp]})
    else:
        out["F07"] = ("pass", [], {})

    # F08
    defined = [t["name"] for t in spec["terms"]] + [al for t in spec["terms"] for al in t.get("aliases", [])]
    defined += [c["name"] for c in spec["classes_def"]]
    id_like = re.compile(r"(?<![A-Za-z0-9])(?:[RA]\d+|(?:T|C)-[A-Za-z0-9_]+)")
    deictic = [{"lang": "ja", "term": w} for w in dictionary["deictic"]["ja"]]
    deictic += [{"lang": "en", "term": w} for w in dictionary["deictic"]["en"]]
    hits8 = []
    for path, text in text_slots(spec):
        for off, sent in _sentences(text):
            if any(d and d in sent for d in defined) or id_like.search(sent):
                continue
            for s, e, ent in scan_terms(sent, deictic):
                hits8.append(loc(path, off + s, off + e))
    out["F08"] = ("flag", hits8, {}) if hits8 else ("pass", [], {})

    # F09
    groups = {}
    for a in acs:
        if not a.get("op"):
            continue
        key = json.dumps([a["op"], a.get("given"), a.get("input")], sort_keys=True, ensure_ascii=False)
        groups.setdefault(key, []).append(a)
    conflicts = []
    for g in groups.values():
        if len(g) < 2:
            continue
        exps = {json.dumps(a.get("expected"), sort_keys=True, ensure_ascii=False) for a in g}
        modal = {("SHALL" in a["text"]) for a in g} | {("MAY" in a["text"]) for a in g}
        if len(exps) > 1 or (any("MAY" in a["text"] for a in g) and any("SHALL" in a["text"] for a in g)):
            conflicts.append(g)
    if len(acs) < 2:
        out["F09"] = ("na", [], {})
    elif conflicts:
        locs = [span_of("acceptance_criteria[%s].text" % a["id"], a["text"]) for g in conflicts for a in g]
        ev = [{"acs": [a["id"] for a in g], "expected": [a.get("expected") for a in g]} for g in conflicts]
        out["F09"] = ("flag", locs, {"counterexamples": ev})
    else:
        out["F09"] = ("pass", [], {})

    # F10
    defined_ids = {t["id"] for t in spec["terms"]} | {c["id"] for c in spec["classes_def"]}
    undefined = []
    for path, text in text_slots(spec):
        for m in ID_TOKEN.finditer(text):
            if m.group() not in defined_ids:
                undefined.append(loc(path, m.start(), m.end()))
    if not spec["classes_def"]:
        out["F10"] = ("missing", [loc("classes_def")], {})
    elif undefined:
        out["F10"] = ("flag", undefined, {})
    else:
        out["F10"] = ("pass", [], {})

    # F11
    io_ids = {d["id"] for d in spec["io_defs"]}
    with_op = [a for a in acs if a.get("op")]
    if not with_op:
        out["F11"] = ("na", [], {})
    else:
        bad = [a for a in with_op if a.get("io_ref") not in io_ids]
        out["F11"] = ("flag", [span_of("acceptance_criteria[%s].text" % a["id"], a["text"]) for a in bad], {}) if bad else ("pass", [], {})

    # F12
    items = spec["tradeoff_items"]
    if not items:
        out["F12"] = ("missing", [loc("tradeoff_items")], {})
    else:
        bad = [i for i, it in enumerate(items)
               if not (it.get("choice") and it.get("alternatives") and str(it.get("cost", "")).strip())]
        out["F12"] = ("flag", [loc("tradeoff_items[%d]" % i) for i in bad], {}) if bad else ("pass", [], {})

    # F13
    if not reqs:
        out["F13"] = ("missing", [loc("requirements")], {})
    else:
        locs, blocking = [], False
        ids = [r["id"] for r in reqs] + [a["id"] for a in acs]
        if len(set(ids)) != len(ids):
            blocking = True
        referenced = {r for a in acs for r in a["requirements"]}
        for r in reqs:
            if r["id"] not in referenced:
                locs.append(span_of("requirements[%s].text" % r["id"], r["text"]))
        rid = {r["id"] for r in reqs}
        for a in acs:
            if any(r not in rid for r in a["requirements"]):
                locs.append(span_of("acceptance_criteria[%s].text" % a["id"], a["text"]))
        if locs or blocking:
            out["F13"] = ("flag", locs, {"blocking": blocking})
        else:
            out["F13"] = ("pass", [], {})

    # F14
    rev = spec["revision"]
    if phase == "draft":
        out["F14"] = ("na", [], {})
    elif rev.get("parent_spec_sha") and str(rev.get("note", "")).strip():
        out["F14"] = ("pass", [], {})
    else:
        out["F14"] = ("missing", [loc("revision")], {})
    return out
