"""仕様ゲート F01–F14（設計 §4 M7、interfaces.md §7）。

規則ごとの状態（pass・missing・flag・na）と位置・根拠・提案だけを返し、総合評点は返さない。
表示は "Format gate, not a grade."。曖昧語は減点に使わない。
"""

from __future__ import annotations

import json
import re
import unicodedata

from n1.contracts import InvalidRequest

from . import assets as assets_mod
from .spec import FIELD_NAMES, SpecDoc
from .textscan import scan_terms, sentences

PHASES = ("draft", "p1", "p2")
GATE_LABEL = "Format gate, not a grade."

# F08 が「ID を含む文」とみなす形。R・A の番号は資産に形の定めがないので、
# 資産の F10 の ID 形式（T-・C-）に R1・A2 の形を足して使う。
_RA_ID = r"(?<![A-Za-z0-9])(?:R|A)\d+"


def _loc(path, start=0, end=0):
    return {"path": path, "start": start, "end": end}


def _whole(path, text):
    return _loc(path, 0, len(text or ""))


def _text(item, key="text"):
    return item.get(key) or ""


def _ac_path(a):
    return "acceptance_criteria[%s].text" % a["id"]


def _req_path(r):
    return "requirements[%s].text" % r["id"]


def _slots(d):
    for name in FIELD_NAMES:
        yield "fields." + name, d["fields"][name]
    for r in d["requirements"]:
        yield _req_path(r), _text(r)
    for a in d["acceptance_criteria"]:
        yield _ac_path(a), _text(a)


def _result(status, locations=(), evidence=None):
    return status, list(locations), dict(evidence or {})


def _f01(d, phase):
    tables = {
        "purpose": [],
        "io": d["io_defs"],
        "classes": d["classes_def"] + d["terms"],
        "acceptance": d["requirements"] + d["acceptance_criteria"],
        "tradeoffs": d["out_of_scope"] + d["tradeoff_items"],
    }
    if phase == "draft":
        return _result("na")
    empty = [n for n in FIELD_NAMES if not d["fields"][n].strip() and not tables[n]]
    if empty:
        return _result("missing", [_whole("fields." + n, d["fields"][n]) for n in empty], {"empty_fields": empty})
    return _result("pass")


def _f02(d, a):
    acs = d["acceptance_criteria"]
    if not acs:
        return _result("na")
    bad = []
    for ac in acs:
        t = unicodedata.normalize(a.normalization_form, _text(ac)).replace("\r\n", "\n")
        if not any(p.match(t) for p in a.ears_patterns):
            bad.append(ac)
    matched = len(acs) - len(bad)
    ev = {"matched": matched, "total": len(acs)}
    if matched * a.ears_min_rate.denominator >= a.ears_min_rate.numerator * len(acs):
        return _result("pass", (), ev)
    return _result("flag", [_whole(_ac_path(x), _text(x)) for x in bad], ev)


def _f03(d):
    if not d["io_defs"]:
        return _result("missing", [_whole("fields.io", d["fields"]["io"])])
    bad = [_loc("io_defs[%s]" % x["id"]) for x in d["io_defs"]
           if not (x.get("types") and x.get("range") and x.get("boundary_examples"))]
    return _result("missing", bad) if bad else _result("pass")


def _f04(d):
    if any(x.get("error_tag") and x.get("expected") for x in d["acceptance_criteria"]):
        return _result("pass")
    return _result("missing", [_loc("acceptance_criteria")])


def _f05(d):
    oos = d["out_of_scope"]
    if oos and all(str(x).strip() for x in oos):
        return _result("pass")
    return _result("missing", [_loc("out_of_scope")])


def _dict_hits(d, a, categories):
    entries = [e for e in a.entries if e["category"] in categories]
    hits = []
    for path, text in _slots(d):
        for s, e, ent in scan_terms(text, entries, a.normalization_form):
            hits.append((_loc(path, s, e), ent))
    return hits


def _hit_evidence(hits):
    return [{"entry": ent["id"], "term": ent["term"], "category": ent["category"],
             "suggestion": ent.get("suggestion")} for _, ent in hits]


def _f06(d, a):
    hits = _dict_hits(d, a, ("vague", "open_list"))
    if not hits:
        return _result("pass")
    return _result("flag", [h[0] for h in hits], {"hits": _hit_evidence(hits)})


def _f07(d, a):
    acs = d["acceptance_criteria"]
    if not acs:
        return _result("na")
    hits = _dict_hits(d, a, ("unverifiable",))
    empty = [x for x in acs if not x.get("expected")]
    if not hits and not empty:
        return _result("pass")
    locs = [h[0] for h in hits] + [_whole(_ac_path(x), _text(x)) for x in empty]
    return _result("flag", locs, {"hits": _hit_evidence(hits), "empty_expected": [x["id"] for x in empty]})


def _f08(d, a):
    defined = [t.get("name") or "" for t in d["terms"]]
    defined += [al for t in d["terms"] for al in (t.get("aliases") or [])]
    defined += [c.get("name") or "" for c in d["classes_def"]]
    defined = [x for x in defined if x]
    id_like = re.compile(_RA_ID + "|" + a.id_pattern.pattern)
    words = [{"lang": "ja", "term": w, "id": w} for w in a.deictic["ja"]]
    words += [{"lang": "en", "term": w, "id": w} for w in a.deictic["en"]]
    locs, found = [], []
    for path, text in _slots(d):
        for off, sent in sentences(text):
            if any(x in sent for x in defined) or id_like.search(sent):
                continue
            for s, e, ent in scan_terms(sent, words, a.normalization_form):
                locs.append(_loc(path, off + s, off + e))
                found.append(ent["term"])
    if not locs:
        return _result("pass")
    return _result("flag", locs, {"deictic": found})


def _key(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _f09(d):
    acs = d["acceptance_criteria"]
    if len(acs) < 2:
        return _result("na")
    groups: dict = {}
    for x in acs:
        if x.get("op"):
            groups.setdefault(_key([x["op"], x.get("given"), x.get("input")]), []).append(x)
    conflicts = []
    for g in groups.values():
        if len(g) < 2:
            continue
        expected_differ = len({_key(x.get("expected")) for x in g}) > 1
        modal_mixed = any("MAY" in _text(x) for x in g) and any("SHALL" in _text(x) for x in g)
        if expected_differ or modal_mixed:
            conflicts.append(g)
    if not conflicts:
        return _result("pass")
    locs = [_whole(_ac_path(x), _text(x)) for g in conflicts for x in g]
    ev = [{"acs": [x["id"] for x in g], "expected": [x.get("expected") for x in g]} for g in conflicts]
    return _result("flag", locs, {"counterexamples": ev})


def _f10(d, a):
    if not d["classes_def"]:
        return _result("missing", [_loc("classes_def")])
    known = {t["id"] for t in d["terms"]} | {c["id"] for c in d["classes_def"]}
    locs, ids = [], []
    for path, text in _slots(d):
        for m in a.id_pattern.finditer(text):
            if m.group() not in known:
                locs.append(_loc(path, m.start(), m.end()))
                ids.append(m.group())
    if not locs:
        return _result("pass")
    return _result("flag", locs, {"undefined_ids": ids})


def _f11(d):
    with_op = [x for x in d["acceptance_criteria"] if x.get("op")]
    if not with_op:
        return _result("na")
    io_ids = {x["id"] for x in d["io_defs"]}
    bad = [x for x in with_op if x.get("io_ref") not in io_ids]
    if not bad:
        return _result("pass")
    return _result("flag", [_whole(_ac_path(x), _text(x)) for x in bad], {"dangling": [x["id"] for x in bad]})


def _f12(d):
    items = d["tradeoff_items"]
    if not items:
        return _result("missing", [_loc("tradeoff_items")])
    bad = [i for i, it in enumerate(items)
           if not (it.get("choice") and it.get("alternatives") and str(it.get("cost") or "").strip())]
    return _result("flag", [_loc("tradeoff_items[%d]" % i) for i in bad]) if bad else _result("pass")


def _f13(d):
    reqs, acs = d["requirements"], d["acceptance_criteria"]
    if not reqs:
        return _result("missing", [_loc("requirements")])
    ids = [r["id"] for r in reqs] + [x["id"] for x in acs]
    blocking = len(set(ids)) != len(ids)
    referenced = {r for x in acs for r in (x.get("requirements") or [])}
    known = {r["id"] for r in reqs}
    locs = [_whole(_req_path(r), _text(r)) for r in reqs if r["id"] not in referenced]
    locs += [_whole(_ac_path(x), _text(x)) for x in acs
             if any(r not in known for r in (x.get("requirements") or []))]
    if locs or blocking:
        return _result("flag", locs, {"blocking": blocking})
    return _result("pass")


def _f14(d, phase):
    if phase == "draft":
        return _result("na")
    rev = d["revision"]
    if rev.get("parent_spec_sha") and str(rev.get("note") or "").strip():
        return _result("pass")
    return _result("missing", [_loc("revision")])


def _suggestion(rule_id, status, evidence, a):
    if status in ("pass", "na"):
        return None
    hits = evidence.get("hits") or []
    tips = []
    for h in hits:
        if h.get("suggestion") and h["suggestion"] not in tips:
            tips.append(h["suggestion"])
    if tips:
        return " / ".join(tips)
    rule = a.rules.get(rule_id, {})
    return rule.get("check")


def run_gate(spec: SpecDoc, *, phase: str, ruleset_version: str, dictionary_version: str,
             assets: assets_mod.Assets | None = None) -> dict:
    """F01–F14 を判定して GateResult を返す。版が資産と違えば InvalidRequest。"""
    a = assets or assets_mod.default()
    phase = str(phase).lower()
    if phase == "draft0":
        phase = "draft"
    if phase not in PHASES:
        raise InvalidRequest(f"phase は {PHASES} のどれか")
    if ruleset_version != a.ruleset_version:
        raise InvalidRequest(f"ruleset_version が資産と違う: {ruleset_version} != {a.ruleset_version}")
    if dictionary_version != a.dictionary_version:
        raise InvalidRequest(f"dictionary_version が資産と違う: {dictionary_version} != {a.dictionary_version}")

    d = spec.data
    computed = {
        "F01": _f01(d, phase), "F02": _f02(d, a), "F03": _f03(d), "F04": _f04(d),
        "F05": _f05(d), "F06": _f06(d, a), "F07": _f07(d, a), "F08": _f08(d, a),
        "F09": _f09(d), "F10": _f10(d, a), "F11": _f11(d), "F12": _f12(d),
        "F13": _f13(d), "F14": _f14(d, phase),
    }
    missing = [rid for rid in a.rule_order if rid not in computed]
    if missing:
        raise assets_mod.AssetError(f"実装のない規則が資産にある: {missing}")

    rules = []
    for rid in a.rule_order:
        status, locs, ev = computed[rid]
        rules.append({
            "rule_id": rid,
            "status": status,
            "locations": locs,
            "evidence": ev,
            "suggestion": _suggestion(rid, status, ev, a),
        })
    return {
        "rules": rules,
        "ruleset_version": a.ruleset_version,
        "dictionary_version": a.dictionary_version,
        "format_rate": format_rate(rules, a),
    }


def format_rate(rules, a: assets_mod.Assets | None = None):
    """m8-rules.json の分母の規則のうち pass の数 / na を除いた数。分母が空なら None。"""
    a = a or assets_mod.default()
    counted = [r for r in rules if r["rule_id"] in a.format_rate_rule_ids and r["status"] != "na"]
    if not counted:
        return None
    return {"num": sum(1 for r in counted if r["status"] == "pass"), "den": len(counted)}
