"""L0 教材資産の生成器（鍵の版 K-2026.12.22-1）。

生成物: reference/{c2,c1,c6}、cases/、expected/cases/、mutation/templates/、
fixtures/quiz/、expected/g2/（57件）、expected/g4/g4.json。
参照実装は読み書きするだけで import / exec しない。

書き込みは write_frozen を通す。既にあるファイルと同じ内容なら何もせず、違えば
FrozenAssetError で止まる。したがってこのスクリプトを今走らせると、固定済みの
K-2026.12.22-1 の資産が1バイトも変わらずに再現できることの検査になる。
訂正は build_v2.py が新しい版のファイル（*.v2.json など）として足す。
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MAT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, MAT)

import canonical  # noqa: E402
import case_defs as cd  # noqa: E402
import gate_oracle  # noqa: E402
import library_contract  # noqa: E402
from teacher_model import simulate  # noqa: E402

KEY_VERSION = "K-2026.12.22-1"


def path(*p):
    return os.path.join(MAT, *p)


class FrozenAssetError(RuntimeError):
    """既にある資産ファイルへ、異なる内容を書こうとした。"""


def write_frozen(rel, data: bytes):
    """資産を書く。同じ内容なら何もしない。既にあって内容が違えば拒否する。

    固定した版（K-2026.12.22-1 など）は上書きしない（docs/plan/layers.md、設計 §3.1）。
    直すときは新しい版のファイル（*.v2.json など）を足す。
    """
    full = path(*rel.split("/"))
    if os.path.exists(full):
        with open(full, "rb") as f:
            old = f.read()
        if old == data:
            return rel
        raise FrozenAssetError("%s は既にあり、内容が違う。固定した版は上書きしない。新しい版のファイルを足すこと。" % rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as f:
        f.write(data)
    return rel


def json_bytes(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def write_json(rel, obj):
    return write_frozen(rel, json_bytes(obj))


def read_text(rel):
    with open(path(*rel.split("/")), encoding="utf-8") as f:
        return f.read()


def write_text(rel, text):
    return write_frozen(rel, text.encode("utf-8"))


def read_json(rel):
    return json.loads(read_text(rel))


def sha_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def replace_once(text, find, repl, what):
    n = text.count(find)
    assert n == 1, "%s: 置換元が %d 件（1件のはず）: %r" % (what, n, find)
    return text.replace(find, repl)


# ------------------------------------------------------------------ 1. 参照実装の派生
def build_references():
    p1 = read_text("reference/p1/library_submission.py")
    head = '"""P1 参照実装（旧版：標準14日、延滞料0円、0日貸出可）。'
    out = {}
    c2 = replace_once(p1, head, '"""C2 改訂版参照実装（P1 から標準期間を21日に変えたもの）。', "c2 head")
    out["c2"] = replace_once(c2, "STANDARD_DAYS = 14", "STANDARD_DAYS = 21", "c2")
    c1 = replace_once(p1, head, '"""C1 改訂版参照実装（P1 から延滞料を1日100円にしたもの）。', "c1 head")
    out["c1"] = replace_once(c1, "DAILY_YEN = 0", "DAILY_YEN = 100", "c1")
    c6 = replace_once(p1, head, '"""C6 改訂版参照実装（P1 から期間0日の貸出を ZeroPeriod で拒否するようにしたもの）。', "c6 head")
    out["c6"] = replace_once(
        c6, "    def check_period(self, days: int) -> None:\n        return None\n",
        '    def check_period(self, days: int) -> None:\n        if days == 0:\n            raise ZeroPeriod("period must not be zero")\n', "c6")
    for k, text in out.items():
        write_text("reference/%s/library_submission.py" % k, text)
    out["p1"] = p1
    return out


# ------------------------------------------------------------------ 2. ケース
CASE_INDEX = {}


def write_case(suite, case_id, purpose, card, ac_ids, steps, expected_steps, extra_expected=None):
    script = {"schema": "n1.case/v1", "case_id": case_id, "purpose": purpose, "card": card,
              "ac_ids": ac_ids, "steps": copy.deepcopy(steps)}
    write_json("cases/%s/%s.case.json" % (suite, case_id), script)
    exp = {"case_id": case_id, "answer_key_version": KEY_VERSION, "steps": expected_steps}
    if extra_expected:
        exp.update(extra_expected)
    write_json("expected/cases/%s/%s.expected.json" % (suite, case_id), exp)
    CASE_INDEX.setdefault(suite, []).append({"case_id": case_id, "purpose": purpose, "card": card, "ac_ids": ac_ids})


def build_p1_contract():
    ids = [c for tup in library_contract.CONTRACT_TEST_IDS.values() for c in tup]
    assert [c[0] for c in cd.P1_CONTRACT] == ids, "契約テスト ID が library_contract と一致しない"
    for case_id, rs, acs, steps in cd.P1_CONTRACT:
        base = simulate(steps, cd.P1)
        for name in ("C2", "C1", "C6"):
            assert simulate(steps, cd.MODELS[name]) == base, "%s は %s で期待値が変わる（版に依存）" % (case_id, name)
        write_case("p1_contract", case_id, "P2P", None, acs, steps, base)
    assert len(cd.P1_CONTRACT) == 30


def build_suites():
    for suite, (card, model, cases) in cd.SUITES.items():
        for case_id, purpose, acs, steps in cases:
            tgt = simulate(steps, model)
            p1 = simulate(steps, cd.P1)
            if purpose == "F2P":
                assert tgt != p1, "%s: F2P なのに P1 と同じ" % case_id
            else:
                assert tgt == p1, "%s: P2P なのに P1 と違う" % case_id
            write_case(suite, case_id, purpose, card, acs, steps, tgt)


# ------------------------------------------------------------------ 3. 射影（Q2）
def outcome(step):
    return step["exception"] if step["kind"] == "raise" else "success"


def project(steps, spec):
    k = spec["kind"]
    if k == "value":
        return [steps[spec["step"]]["value"]]
    if k == "field":
        return [steps[spec["step"]]["value"][spec["field"]]]
    if k == "outcome":
        return [outcome(steps[spec["step"]])]
    if k == "outcome_count":
        return [outcome(steps[spec["outcome_step"]]), len(steps[spec["count_step"]]["value"])]
    if k == "copy_ids":
        return [r["copy_id"] for r in steps[spec["step"]]["value"]]
    raise AssertionError(k)


REF_PATH = {"P1": "reference/p1/library_submission.py", "C2": "reference/c2/library_submission.py",
            "C1": "reference/c1/library_submission.py", "C6": "reference/c6/library_submission.py"}
LOCATION = {"MUT-C2-A2-01": "LoanPolicy.STANDARD_DAYS", "MUT-C1-A3-01": "FeePolicy.fee_yen",
            "MUT-C6-A4-01": "LoanPolicy.check_period", "MUT-SH-A5-01": "LoanRegister.active",
            "MUT-SH-A1-01": "borrow", "MUT-SH-A7-01": "return_book"}
TEMPLATE_DATA = {}


def build_mutation(refs):
    write_json("mutation/q3-pool.json", {"pool_id": "MUT-Q3-POOL", "answer_key_version": KEY_VERSION, "options": cd.Q3_POOL,
                                         "note": "発火分岐と不発ガードを同じ選択肢プールに混ぜる。表示順は固定（O1..O8）。"})
    for t in cd.TEMPLATES:
        tid = t["id"]
        roles = {}
        for role, purpose in (("yes", "MUT_YES"), ("no", "MUT_NO"), ("witness", "MUT_WITNESS")):
            steps = t[role]
            orig = mut = None
            for base in t["bases"]:
                bm = cd.MODELS[base]
                o, m = simulate(steps, bm), simulate(steps, t["mutator"](bm))
                if orig is None:
                    orig, mut = o, m
                assert (o, m) == (orig, mut), "%s %s: 基底 %s で期待値が変わる" % (tid, role, base)
            if role == "no":
                assert orig == mut, "%s NO: 変異で出力が変わる" % tid
            else:
                assert orig != mut, "%s %s: 変異で出力が変わらない" % (tid, role)
            case_id = "%s-%s" % (tid, role.upper())
            write_case("mutation", case_id, purpose, t["card"], [t["ac"]], steps, orig, {"x_mutant_steps": mut})
            roles[role] = {"case_id": case_id, "original": orig, "mutant": mut}
        # 位置一致と変異版 SHA
        base_text = refs[t["ref_base"].lower()]
        mutant_text = replace_once(base_text, t["from"], t["to"], tid)
        for b in t["bases"]:
            replace_once(refs[b.lower()], t["from"], t["to"], tid + "@" + b)
        q2 = t["q2"]
        keys = {r: project(roles[r]["mutant"], q2) for r in ("yes", "no")}
        origs = {r: project(roles[r]["original"], q2) for r in ("yes", "no")}
        assert keys["no"] == origs["no"], tid
        assert keys["yes"] != origs["yes"], tid
        doc = {
            "template_schema": "n1.mutation-template/v1", "answer_key_version": KEY_VERSION, "visibility": "staff",
            "template_id": tid, "ac_id": t["ac"], "card": t["card"], "target_op": t["op"],
            "ast_transform": {"kind": t["kind"], "from": t["from"], "to": t["to"]},
            "position_match": {"location": LOCATION[tid], "anchor": t["from"], "must_match_exactly_once": True,
                              "checked_references": [REF_PATH[b] for b in t["bases"]]},
            "pair_unit": {"unit": "pair", "mutations_per_template": 1, "scripts": ["yes", "no", "witness"],
                          "fallback_unit": "pair", "fallback_reasons": ["p2_contract_fail", "ast_unmatched", "witness_fail"],
                          "rule": "YES と NO は同じ変異の対で、1組として採用か参照問題への切替を決める。片方だけ学生版にしない。"},
            "scripts": {r: {"case_id": roles[r]["case_id"], "script": "cases/mutation/%s.case.json" % roles[r]["case_id"],
                            "expected": "expected/cases/mutation/%s.expected.json" % roles[r]["case_id"]} for r in roles},
            "expectations": {r: {"original_steps": roles[r]["original"], "mutant_steps": roles[r]["mutant"]} for r in roles},
            "q2": {"projection": q2, "yes_key": keys["yes"], "no_key": keys["no"],
                   "prompt": "変異版の出力は何か（両問とも同じ文面）"},
            "q3": {"condition_id": t["q3"]["condition_id"], "pool_ref": "mutation/q3-pool.json",
                   "accepted": {"yes": t["q3"]["yes"], "no": t["q3"]["no"]}},
            "q4_scale": {"levels": [0, 0.5, 1], "parts": {"yes": ["mechanism", "effect"], "no": ["invariance", "contrast"]},
                         "keys": t["q4"], "scorer": "professor"},
            "priority": t["priority"],
            "reference_pair": {"base_card": t["ref_base"], "base_reference": REF_PATH[t["ref_base"]],
                               "base_sha256": sha_text(base_text), "find": t["from"], "replace": t["to"],
                               "mutant_sha256": sha_text(mutant_text), "same_ac_pair": True},
        }
        write_json("mutation/templates/%s.json" % tid, doc)
        TEMPLATE_DATA[tid] = {"doc": doc, "roles": roles, "keys": keys, "origs": origs,
                              "base_text": base_text, "mutant_text": mutant_text}


# ------------------------------------------------------------------ 4. G2
QUIZZES = [
    {"quiz_id": "quiz-1", "card": "C2", "ac": "A2", "template": "MUT-C2-A2-01", "order": ["YES", "NO"],
     "answers": {
         "YES": {"q1": "YES", "q2": ["2026-12-15"], "q3": "O1",
                 "q4": "標準日数の定数が21から14に変わったので、12/01に貸すと期限が12/15になる。", "q4_points": [1, 1]},
         "NO": {"q1": "NO", "q2": ["2026-12-08"], "q3": "O2",
                "q4": "期間を7日と明示した本は標準日数を使わない。標準期間の本なら差が出る。", "q4_points": [1, 0.5]}},
     "points": {"YES": [1, 1, 1], "NO": [1, 1, 1]}},
    {"quiz_id": "quiz-2", "card": "C1", "ac": "A3", "template": "MUT-C1-A3-01", "order": ["NO", "YES"],
     "answers": {
         "NO": {"q1": "YES", "q2": [0], "q3": "O1",
                "q4": "期限当日の返却は遅れていないので0円になると思う。", "q4_points": [0.5, 0.5]},
         "YES": {"q1": "YES", "q2": [100], "q3": "O5",
                 "q4": "12/16の返却は1日遅れで有料になる分岐に入る。", "q4_points": [1, 0]}},
     "points": {"NO": [0, 1, 0], "YES": [1, 0, 1]}},
    {"quiz_id": "quiz-3", "card": "C6", "ac": "A4", "template": "MUT-C6-A4-01", "order": ["YES", "NO"],
     "answers": {
         "YES": {"q1": "YES", "q2": ["success", 1], "q3": "O4",
                 "q4": "0日の検査が何もしなくなったので貸出が成功する。", "q4_points": [0.5, 1]},
         "NO": {"q1": "NO", "q2": ["ZeroPeriod", 0], "q3": "O1",
                "q4": "分からない。", "q4_points": [0, 0]}},
     "points": {"NO": [1, 0, 0], "YES": [1, 1, 1]}},
]
G2_INDEX = []


def g2_write(case_id, kind, body):
    doc = {"case_id": case_id, "kind": kind, "answer_key_version": KEY_VERSION}
    doc.update(body)
    rel = "expected/g2/%s.json" % case_id
    write_json(rel, doc)
    G2_INDEX.append({"case_id": case_id, "kind": kind, "path": rel, "sha256": canonical.sha256(doc)})


def build_g2_rules():
    ruleset = read_json("rules/ruleset.json")
    dictionary = read_json("rules/ambiguity-dict.json")
    rule_ids = [r["id"] for r in ruleset["rules"]]
    assert rule_ids == ["F%02d" % i for i in range(1, 15)]
    intended = {
        1: dict(F01="pass", F02="pass", F03="pass", F04="pass", F05="pass", F06="pass", F07="pass", F08="pass",
                F09="pass", F10="pass", F11="pass", F12="pass", F13="pass", F14="pass"),
        2: dict(F01="missing", F02="flag", F03="missing", F04="missing", F05="missing", F06="flag", F07="flag", F08="flag",
                F09="pass", F10="missing", F11="na", F12="missing", F13="flag", F14="missing"),
        3: dict(F01="pass", F02="flag", F03="missing", F04="pass", F05="pass", F06="flag", F07="flag", F08="pass",
                F09="flag", F10="flag", F11="flag", F12="flag", F13="flag", F14="pass"),
    }
    for n in (1, 2, 3):
        spec = read_json("fixtures/dev/spec-%d.json" % n)
        res = gate_oracle.run_rules(spec, dictionary, "p1")
        got = {k: v[0] for k, v in res.items()}
        assert got == intended[n], "dev%d: 期待と違う %r" % (n, {k: (got[k], intended[n][k]) for k in got if got[k] != intended[n][k]})
        sha = canonical.sha256(spec)
        for rid in rule_ids:
            status, locs, ev = res[rid]
            g2_write("G2-%s-dev%d" % (rid, n), "gate_rule", {
                "rule_id": rid, "fixture_id": "dev-%d" % n, "fixture_path": "fixtures/dev/spec-%d.json" % n, "fixture_spec_sha": sha,
                "phase": "p1", "ruleset_version": ruleset["ruleset_version"], "dictionary_version": dictionary["dictionary_version"],
                "expected": {"status": status, "locations": locs}, "compare": ["status", "locations"], "x_evidence": ev})
    # 3 fixture で結果が変わること（各規則が少なくとも2種の状態、または全体で多様）
    statuses = {s for n in intended for s in intended[n].values()}
    assert statuses == {"pass", "missing", "flag", "na"}


def rat(x):
    """点を整数か {"num","den"} にする（正規 JSON は float 不可）。"""
    from fractions import Fraction
    f = Fraction(x).limit_denominator(2)
    return int(f) if f.denominator == 1 else {"num": f.numerator, "den": f.denominator}


def build_g2_quiz():
    pool = {o["id"] for o in cd.Q3_POOL}
    for qz in QUIZZES:
        td = TEMPLATE_DATA[qz["template"]]
        fixture = {"fixture_schema": "n1.quiz-fixture/v1", "visibility": "staff", "quiz_id": qz["quiz_id"], "card": qz["card"],
                   "ac_id": qz["ac"], "template_id": qz["template"], "order": qz["order"],
                   "problems": [{"slot": i + 1, "kind": k, "case_id": td["roles"][k.lower()]["case_id"], "mock_answer": qz["answers"][k]}
                                for i, k in enumerate(qz["order"])]}
        for k in ("YES", "NO"):
            a = qz["answers"][k]
            assert a["q3"] in pool
        write_json("fixtures/quiz/%s.json" % qz["quiz_id"], fixture)
        # 採点して意図と照合
        scored = {}
        for k in ("YES", "NO"):
            a, role = qz["answers"][k], k.lower()
            acc = td["doc"]["q3"]["accepted"][role]
            s1 = 1 if a["q1"] == k else 0
            s2 = 1 if a["q2"] == td["keys"][role] else 0
            s3 = 1 if a["q3"] in acc else 0
            assert [s1, s2, s3] == qz["points"][k], (qz["quiz_id"], k, [s1, s2, s3])
            scored[k] = [s1, s2, s3]
        for qn, name in ((1, "Q1"), (2, "Q2"), (3, "Q3"), (4, "Q4")):
            probs = {}
            for k in ("YES", "NO"):
                a = qz["answers"][k]
                key = {"Q1": k, "Q2": td["keys"][k.lower()], "Q3": td["doc"]["q3"]["accepted"][k.lower()],
                       "Q4": td["doc"]["q4_scale"]["keys"][k.lower()]}[name]
                if name == "Q4":
                    parts = td["doc"]["q4_scale"]["parts"][k.lower()]
                    pts = {parts[0]: rat(a["q4_points"][0]), parts[1]: rat(a["q4_points"][1])}
                    probs[k] = {"mock_answer": a["q4"], "key": key, "machine_expected": "pending",
                                "human_fixed_points": pts, "expected_points": rat(a["q4_points"][0] + a["q4_points"][1]), "max_points": 2}
                else:
                    probs[k] = {"mock_answer": a["q" + str(qn)], "key": key, "expected_points": scored[k][qn - 1], "max_points": 1}
            g2_write("G2-%s-%s" % (name, qz["quiz_id"].replace("-", "")), "quiz_item", {
                "item": name, "quiz_id": qz["quiz_id"], "fixture_path": "fixtures/quiz/%s.json" % qz["quiz_id"], "card": qz["card"],
                "ac_id": qz["ac"], "template_id": qz["template"], "order": qz["order"], "problems": probs})


def build_g2_elig():
    cards = {c: read_json("cards/%s.json" % c) for c in ("C2", "C1", "C6")}
    ledger = read_json("ledger/teacher-ledger.json")
    universe = set(ledger["option_universe"])
    order = ["C2", "C1", "C6"]
    first = next(c for c in order if cards[c]["eligibility"]["eligible"])
    assert first == "C2"
    for c in order:
        k = ledger["cards"][c]
        ch, ke = set(k["change_keys"]), set(k["keep_keys"])
        assert not (ch & ke) and ch <= universe and ke <= universe and set(k["options_presented"]) == universe, c
        e = cards[c]["eligibility"]
        assert e["eligible"] and all([e["i_in_announced_area"], e["ii_ledger_edge"]["ok"],
                                      e["iii_public_api_kept_responsibilities"]["ok"]]) and e["iv_keys_and_pairs"]["f2p"]
        tpl = e["iv_keys_and_pairs"]["yes_no_pair"]
        assert tpl in TEMPLATE_DATA
        assert set(cards[c]["affected_acs"]) <= ch and set(cards[c]["keep_acs"]) <= ke
        g2_write("G2-ELIG-%s" % c, "eligibility_change_set", {
            "card": c, "eligibility": {"i": e["i_in_announced_area"], "ii": e["ii_ledger_edge"]["ok"], "iii": e["iii_public_api_kept_responsibilities"]["ok"],
                                       "iv": True, "eligible": True},
            "ledger_edges": e["ii_ledger_edge"]["edges"], "responsibilities": e["iii_public_api_kept_responsibilities"]["responsibilities"],
            "yes_no_pair_template": tpl, "change_keys": sorted(ch), "keep_keys": sorted(ke), "keys_disjoint": True,
            "options_presented": ledger["option_universe"], "selection_order": order, "selected_card": first,
            "this_card_selected": c == first})


# ------------------------------------------------------------------ 5. G4
G4_ROWS = [
    ("T-C2", "C2", "A2", "貸出期限", "MUT-C2-A2-01", "新規21日を14日に", ["2026-12-15"], 1, "G4 設計表 1行目"),
    ("T-C1", "C1", "A3", "延滞", "MUT-C1-A3-01", "有料条件「超過日数>0」を「>1」に", [100], 0, "G4 設計表 2行目"),
    ("T-C6", "C6", "A4", "0日期間", "MUT-C6-A4-01", "拒否から成功に", ["success", 1], 1, "G4 設計表 3行目"),
    ("T-C2", None, "A5", "現用一覧", "MUT-SH-A5-01", "昇順を降順に", ["B02", "B01"], 1, "G4 設計表 4行目"),
    ("T-C2", None, "A1", "重複", "MUT-SH-A1-01", "重複拒否を成功に", ["AlreadyLoaned"], 0, "G4 設計表 5行目"),
]
DESIGN_G4 = {  # 設計 §5 の表（原版 → 変異後）
    "MUT-C2-A2-01": (["2026-12-22"], ["2026-12-15"]), "MUT-C1-A3-01": ([100], [0]),
    "MUT-C6-A4-01": (["ZeroPeriod", 0], ["success", 1]), "MUT-SH-A5-01": (["B01", "B02"], ["B02", "B01"]),
    "MUT-SH-A1-01": (["AlreadyLoaned"], ["success"]),
}


def build_g4():
    rows = []
    for i, (trial, card, ac, title, tid, mutation, answer, score, ref) in enumerate(G4_ROWS, 1):
        td = TEMPLATE_DATA[tid]
        yes = td["roles"]["yes"]
        q2o, q2m = td["origs"]["yes"], td["keys"]["yes"]
        assert (q2o, q2m) == DESIGN_G4[tid], (tid, q2o, q2m)
        computed = 1 if answer == q2m else 0
        assert computed == score, tid
        rows.append({
            "row_no": i, "g4_id": "G4-%d" % i, "trial": trial, "card": card, "ac_id": ac, "ac_title": title,
            "template_id": tid, "mutation": mutation,
            "input_script_id": yes["case_id"], "input_script": "cases/mutation/%s.case.json" % yes["case_id"],
            "expected_file": "expected/cases/mutation/%s.expected.json" % yes["case_id"],
            "original_expected_steps": yes["original"], "mutant_expected_steps": yes["mutant"],
            "q2_original": q2o, "q2_mutant": q2m, "q2_projection": td["doc"]["q2"]["projection"],
            "student_answer": answer, "q2_score": score, "q2_max": 1,
            "original_version_ref": {"path": td["doc"]["reference_pair"]["base_reference"], "sha256": td["doc"]["reference_pair"]["base_sha256"]},
            "mutant_sha256": td["doc"]["reference_pair"]["mutant_sha256"],
            "design_ref": "設計 v1.2.1 §5.1 " + ref,
        })
    assert sum(r["q2_score"] for r in rows) == 3 and len(rows) == 5
    write_json("expected/g4/g4.json", {"g4_schema": "n1.g4/v1", "answer_key_version": KEY_VERSION, "visibility": "staff",
                                       "note": "設計上の合成例で実学生の成績ではない。全日付は2026年。点は Q2 の1点分。", "rows": rows})


def build_indexes():
    assert len(G2_INDEX) == 57, len(G2_INDEX)
    kinds = {}
    for e in G2_INDEX:
        kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
    assert kinds == {"gate_rule": 42, "quiz_item": 12, "eligibility_change_set": 3}, kinds
    write_json("expected/g2/index.json", {"g2_schema": "n1.g2/v1", "answer_key_version": KEY_VERSION, "total": 57,
                                          "breakdown": kinds, "cases": sorted(G2_INDEX, key=lambda e: e["case_id"])})
    total = sum(len(v) for v in CASE_INDEX.values())
    write_json("cases/index.json", {"index_schema": "n1.case-index/v1", "suites": CASE_INDEX, "total": total,
                                    "p1_contract_denominator": len(CASE_INDEX["p1_contract"])})


def main():
    refs = build_references()
    build_p1_contract()
    build_suites()
    build_mutation(refs)
    build_g2_rules()
    build_g2_quiz()
    build_g2_elig()
    build_g4()
    build_indexes()
    print("ok: cases=%d g2=%d g4=5" % (sum(len(v) for v in CASE_INDEX.values()), len(G2_INDEX)))


if __name__ == "__main__":
    main()
