"""鍵の版 K-2026.12.22-2 の訂正資産を足す生成器。

`python3 materials/tools/build_v2.py` で次を行う。

1. build_assets.main() を走らせ、固定済みの K-2026.12.22-1 の資産が1バイトも変わらずに
   再現できることを確かめる（違えば FrozenAssetError で止まる）。
2. PR #4 の自動レビューの指摘を直した新しい版のファイルを足す。既にあるファイルは
   上書きしない（同じ内容なら何もしない、違えば止まる）。

足すもの（どれも *.v2.json などの新しいパス。旧版は残す）:
  cases/index.v2.json            P1 契約の分母を公開4操作の22件にし、初期化8件を前提検証に分ける（指摘1）
  mutation/q3-pool.v2.json       件数による不変条件の選択肢 O9 を足す（指摘5）
  mutation/templates/*.v2.json   浮動小数点数を有理数に（指摘4）。MUT-SH-A5-01 の NO の Q3 鍵を O7・O9 に（指摘5）
  fixtures/quiz/quiz-*.v2.json   浮動小数点数を有理数に（指摘4）。quiz-2 の Q4 の手動採点例を尺度に合わせる（指摘6）
  expected/g2/G2-Q*-quiz*.v2.json  クイズ12件を v2 の fixture・テンプレートで作り直す（指摘4・6）
  expected/g2/index.v2.json      57件の最新版の一覧
  oral/oral-bank.v2.json         浮動小数点数を有理数に（指摘4）
  public/rubric.json             学生向けの中立なルーブリック（指摘1・2）
  staff/rubric-internal.json     教員だけの内部構成つきルーブリック（指摘1・2）

参照実装は読むだけで import / exec しない。
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import os
import sys
from fractions import Fraction

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import build_assets as ba  # noqa: E402
import canonical  # noqa: E402
import case_defs as cd  # noqa: E402

KEY_V1 = ba.KEY_VERSION
KEY_V2 = "K-2026.12.22-2"
MAT = ba.MAT


def file_sha(rel):
    with open(ba.path(*rel.split("/")), "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def supersedes(rel):
    """旧版の記録。旧版は浮動小数点数を含むことがあるので、ファイルのバイト列で取る。"""
    return {"path": rel, "sha256": file_sha(rel), "x_hash_basis": "file_bytes"}


def rat(x):
    """数を整数か {"num","den"}（既約、den>0）にする。float は2進で正確な値だけを受ける。"""
    if isinstance(x, bool):
        raise TypeError(x)
    f = Fraction(x)
    if isinstance(x, float):
        assert f.denominator <= 4, x
    return int(f) if f.denominator == 1 else {"num": f.numerator, "den": f.denominator}


def ratify(obj):
    """JSON 値の中の float をすべて有理数に直す（interfaces §9.2）。"""
    if isinstance(obj, float):
        return rat(obj)
    if isinstance(obj, list):
        return [ratify(v) for v in obj]
    if isinstance(obj, dict):
        return {k: ratify(v) for k, v in obj.items()}
    return obj


def write_v2_json(rel, obj):
    canonical.dumps(obj)  # float が残っていれば ValueError
    return ba.write_json(rel, obj)


def load_public_contract():
    full = ba.path("public", "library_contract.py")
    spec = importlib.util.spec_from_file_location("library_contract_v2", full)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["library_contract_v2"] = mod  # dataclass が自分のモジュールを引くため
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------ 指摘1: P1 契約の分母
def build_case_index(contract):
    scored = [c for op in ("borrow", "return_book", "due_date", "active_loans") for c in contract.CONTRACT_TEST_IDS[op]]
    pre = list(contract.PRECONDITION_TEST_IDS["init_library"])
    assert set(contract.CONTRACT_TEST_IDS) == {"borrow", "return_book", "due_date", "active_loans"}
    assert set(contract.PRECONDITION_TEST_IDS) == {"init_library"}
    all_ids = [c[0] for c in cd.P1_CONTRACT]
    assert sorted(scored + pre) == sorted(all_ids) and not (set(scored) & set(pre))
    assert all(c.startswith("P1-INIT-") for c in pre) and len(scored) == 22 and len(pre) == 8
    v1 = ba.read_json("cases/index.json")
    doc = copy.deepcopy(v1)
    doc["index_schema"] = "n1.case-index/v2"
    doc["p1_contract_denominator"] = len(scored)
    doc["p1_contract_scored_ids"] = scored
    doc["p1_precondition_ids"] = pre
    doc["p1_precondition_rule"] = ("init_library は設計 §2.1 で「採点用、4操作に含めない」。前提検証8件は診断として示し、"
                                   "「P1 契約 10」の分子にも分母にも入れない。台本と期待値のファイルは K-2026.12.22-1 のまま。")
    doc["contract_ids_ref"] = "public/library_contract.py#CONTRACT_TEST_IDS,PRECONDITION_TEST_IDS"
    doc["x_supersedes"] = supersedes("cases/index.json")
    write_v2_json("cases/index.v2.json", doc)
    return scored, pre


# ------------------------------------------------------------------ 指摘5: Q3 の選択肢
O9 = {"id": "O9", "op": "active_loans", "text": "現用一覧：一覧の件数（1件以下なら並びは一つに決まる）"}
Q3_POOL_V2 = list(cd.Q3_POOL) + [O9]
Q3_ACCEPTED_V2 = {"MUT-SH-A5-01": {"no": ["O7", "O9"]}}


def build_q3_pool():
    write_v2_json("mutation/q3-pool.v2.json", {
        "pool_id": "MUT-Q3-POOL", "answer_key_version": KEY_V2, "options": Q3_POOL_V2,
        "note": "発火分岐と不発ガードを同じ選択肢プールに混ぜる。表示順は固定（O1..O9）。",
        "x_supersedes": supersedes("mutation/q3-pool.json"),
        "x_changes": ["O9 を足した（件数による不変条件。MUT-SH-A5-01 の NO の根拠）"]})


# ------------------------------------------------------------------ 指摘4・5: テンプレート
TEMPLATES_V2 = {}


def build_templates():
    pool_ids = {o["id"] for o in Q3_POOL_V2}
    for t in cd.TEMPLATES:
        tid = t["id"]
        td = ba.TEMPLATE_DATA[tid]
        doc = ratify(copy.deepcopy(td["doc"]))
        doc["answer_key_version"] = KEY_V2
        doc["q3"]["pool_ref"] = "mutation/q3-pool.v2.json"
        changes = ["浮動小数点数を有理数 {num,den} に直した（q4_scale.levels）", "q3.pool_ref を q3-pool.v2.json に"]
        for role, acc in Q3_ACCEPTED_V2.get(tid, {}).items():
            changes.append("q3.accepted.%s を %s から %s に" % (role, doc["q3"]["accepted"][role], acc))
            doc["q3"]["accepted"][role] = acc
        for role in ("yes", "no"):
            assert set(doc["q3"]["accepted"][role]) <= pool_ids, (tid, role)
        doc["x_supersedes"] = supersedes("mutation/templates/%s.json" % tid)
        doc["x_changes"] = changes
        write_v2_json("mutation/templates/%s.v2.json" % tid, doc)
        TEMPLATES_V2[tid] = doc
    # 変異の中身（台本・期待値・Q2 の鍵）は v1 と同じ
    for tid, doc in TEMPLATES_V2.items():
        v1 = ba.TEMPLATE_DATA[tid]["doc"]
        for k in ("scripts", "expectations", "q2", "ast_transform", "position_match", "reference_pair", "pair_unit"):
            assert doc[k] == v1[k], (tid, k)
    a5 = TEMPLATES_V2["MUT-SH-A5-01"]["q3"]["accepted"]
    assert "O8" not in a5["no"] and "O9" in a5["no"]


# ------------------------------------------------------------------ 指摘4・6: クイズ fixture と G2 クイズ12件
Q4_FIX_V2 = {  # 設計 §5.1: 0（誤り／欠落）、1/2（関連するが因果不十分）、1（具体的で整合）
    ("quiz-2", "YES"): ([0, 0], "変異後も有料の分岐に入るという誤答。機構（>0 が >1 に変わった）を述べず、効果も逆なので両方0。"),
    ("quiz-2", "NO"): ([Fraction(1, 2), 0], "不変の理由は関連するが >0・>1 の両方で分岐に入らない因果がないので1/2。対照入力を示していないので0。"),
}
G2_V2 = []


def g2_entry(case_id, kind, rel, doc, version, sup=None):
    e = {"case_id": case_id, "kind": kind, "version": version, "answer_key_version": doc["answer_key_version"],
         "path": rel, "sha256": canonical.sha256(doc)}
    if sup:
        e["x_supersedes"] = sup
    G2_V2.append(e)


def build_quizzes():
    pool = {o["id"] for o in Q3_POOL_V2}
    for qz0 in ba.QUIZZES:
        qz = copy.deepcopy(qz0)
        qid = qz["quiz_id"]
        tdoc = TEMPLATES_V2[qz["template"]]
        keys = ba.TEMPLATE_DATA[qz["template"]]["keys"]
        notes = {}
        for k in ("YES", "NO"):
            pts = [Fraction(p) for p in qz["answers"][k]["q4_points"]]
            if (qid, k) in Q4_FIX_V2:
                new, why = Q4_FIX_V2[(qid, k)]
                notes[k] = {"old": [rat(p) for p in pts], "new": [rat(p) for p in new], "reason": why}
                pts = [Fraction(p) for p in new]
            for p in pts:
                assert p in (0, Fraction(1, 2), 1), (qid, k, p)
            qz["answers"][k]["q4_points"] = pts
            assert qz["answers"][k]["q3"] in pool
        fixture = {"fixture_schema": "n1.quiz-fixture/v1", "visibility": "staff", "quiz_id": qid, "card": qz["card"],
                   "ac_id": qz["ac"], "template_id": qz["template"], "template_ref": "mutation/templates/%s.v2.json" % qz["template"],
                   "answer_key_version": KEY_V2, "order": qz["order"],
                   "problems": [{"slot": i + 1, "kind": k, "case_id": tdoc["scripts"][k.lower()]["case_id"],
                                 "mock_answer": ratify(dict(qz["answers"][k], q4_points=[rat(p) for p in qz["answers"][k]["q4_points"]]))}
                                for i, k in enumerate(qz["order"])],
                   "x_supersedes": supersedes("fixtures/quiz/%s.json" % qid),
                   "x_changes": ["浮動小数点数を有理数 {num,den} に直した"] + (["Q4 の手動採点例を尺度に合わせた（指摘6）"] if notes else [])}
        if notes:
            fixture["x_q4_corrections"] = notes
        fixture_rel = "fixtures/quiz/%s.v2.json" % qid
        write_v2_json(fixture_rel, fixture)
        # 機械採点（Q1–Q3）。v2 のテンプレートの鍵で採点し、Day 1 の意図と照合する
        scored = {}
        for k in ("YES", "NO"):
            a, role = qz["answers"][k], k.lower()
            s = [1 if a["q1"] == k else 0, 1 if a["q2"] == keys[role] else 0,
                 1 if a["q3"] in tdoc["q3"]["accepted"][role] else 0]
            assert s == qz["points"][k], (qid, k, s)
            scored[k] = s
        for qn, name in ((1, "Q1"), (2, "Q2"), (3, "Q3"), (4, "Q4")):
            probs = {}
            for k in ("YES", "NO"):
                a, role = qz["answers"][k], k.lower()
                key = {"Q1": k, "Q2": keys[role], "Q3": tdoc["q3"]["accepted"][role], "Q4": tdoc["q4_scale"]["keys"][role]}[name]
                if name == "Q4":
                    parts = tdoc["q4_scale"]["parts"][role]
                    p0, p1 = a["q4_points"]
                    probs[k] = {"mock_answer": a["q4"], "key": key, "machine_expected": "pending",
                                "human_fixed_points": {parts[0]: rat(p0), parts[1]: rat(p1)},
                                "expected_points": rat(p0 + p1), "max_points": 2}
                else:
                    probs[k] = {"mock_answer": a["q" + str(qn)], "key": key, "expected_points": scored[k][qn - 1], "max_points": 1}
            case_id = "G2-%s-%s" % (name, qid.replace("-", ""))
            rel = "expected/g2/%s.v2.json" % case_id
            doc = {"case_id": case_id, "kind": "quiz_item", "answer_key_version": KEY_V2, "item": name, "quiz_id": qid,
                   "fixture_path": fixture_rel, "card": qz["card"], "ac_id": qz["ac"], "template_id": qz["template"],
                   "template_ref": "mutation/templates/%s.v2.json" % qz["template"], "order": qz["order"], "problems": probs}
            sup = supersedes("expected/g2/%s.json" % case_id)
            doc["x_supersedes"] = {"path": sup["path"], "sha256": canonical.sha256(ba.read_json(sup["path"])),
                                   "x_hash_basis": "canonical_json"}
            if name == "Q4" and notes:
                doc["x_q4_corrections"] = notes
            write_v2_json(rel, doc)
            g2_entry(case_id, "quiz_item", rel, doc, "2", doc["x_supersedes"])


def check_quiz_corrections():
    q4 = ba.read_json("expected/g2/G2-Q4-quiz2.v2.json")
    assert q4["problems"]["YES"]["human_fixed_points"] == {"mechanism": 0, "effect": 0}
    assert q4["problems"]["YES"]["expected_points"] == 0
    assert q4["problems"]["NO"]["human_fixed_points"] == {"invariance": {"num": 1, "den": 2}, "contrast": 0}
    assert q4["problems"]["NO"]["expected_points"] == {"num": 1, "den": 2}


# ------------------------------------------------------------------ G2 の索引（57件の最新版）
def build_g2_index():
    v2_ids = {e["case_id"] for e in G2_V2}
    for e in ba.G2_INDEX:  # ゲート規則 42件と適格性 3件は K-2026.12.22-1 のまま
        if e["case_id"] in v2_ids:
            continue
        assert e["kind"] in ("gate_rule", "eligibility_change_set"), e
        doc = ba.read_json(e["path"])
        assert canonical.sha256(doc) == e["sha256"], e["case_id"]
        g2_entry(e["case_id"], e["kind"], e["path"], doc, "1")
    assert len(G2_V2) == 57 and len({e["case_id"] for e in G2_V2}) == 57
    kinds = {}
    for e in G2_V2:
        kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
    assert kinds == {"gate_rule": 42, "quiz_item": 12, "eligibility_change_set": 3}, kinds
    v1_index = ba.read_json("expected/g2/index.json")
    write_v2_json("expected/g2/index.v2.json", {
        "g2_schema": "n1.g2/v2", "answer_key_version": KEY_V2, "total": 57, "breakdown": kinds,
        "sha256_basis": "canonical_json",
        "note": "各件の最新版。version 1 は K-2026.12.22-1 のファイルをそのまま使う。version 2 は K-2026.12.22-2 で足した訂正版。",
        "cases": sorted(G2_V2, key=lambda e: e["case_id"]),
        "x_supersedes": {"path": "expected/g2/index.json", "sha256": canonical.sha256(v1_index), "x_hash_basis": "canonical_json"}})


# ------------------------------------------------------------------ G4（変わらないことの確認）
def check_g4():
    g4 = ba.read_json("expected/g4/g4.json")
    assert len(g4["rows"]) == 5 and sum(r["q2_score"] for r in g4["rows"]) == 3
    for r in g4["rows"]:
        doc = TEMPLATES_V2[r["template_id"]]
        assert doc["q2"]["projection"] == r["q2_projection"] and doc["q2"]["yes_key"] == r["q2_mutant"], r["g4_id"]
        assert doc["scripts"]["yes"]["case_id"] == r["input_script_id"], r["g4_id"]
        assert doc["reference_pair"]["mutant_sha256"] == r["mutant_sha256"], r["g4_id"]


# ------------------------------------------------------------------ 指摘4: 口頭の問題集
def build_oral():
    doc = ratify(ba.read_json("oral/oral-bank.json"))
    doc["answer_key_version"] = KEY_V2
    doc["x_supersedes"] = supersedes("oral/oral-bank.json")
    doc["x_changes"] = ["浮動小数点数を有理数 {num,den} に直した（scale の levels）。内容は同じ"]
    write_v2_json("oral/oral-bank.v2.json", doc)


# ------------------------------------------------------------------ 指摘1・2: ルーブリック
HALF = {"num": 1, "den": 2}
FIVE_HALVES = {"num": 5, "den": 2}
Q4_LEVELS = [{"points": 0, "anchor": "誤り、または欠落"}, {"points": HALF, "anchor": "関連するが因果が不十分"},
             {"points": 1, "anchor": "具体的で整合している"}]


def rubric_common(n_scored, n_pre, public):
    contract_ref = "public/library_contract.py#CONTRACT_TEST_IDS"
    p1_contract = {"slot_id": "P1-CONTRACT", "part": "p1", "points": 10, "scorer": "machine",
                   "formula": ("公開4操作（borrow・return_book・due_date・active_loans）の契約テスト%d件の合格数 / %d × 10。"
                               "学生のテストで分母を変えない。初期化（init_library）の前提検証%d件は診断として示し、分子にも分母にも入れない。")
                   % (n_scored, n_scored, n_pre),
                   "denominator": n_scored, "denominator_ref": contract_ref,
                   "precondition_ref": "public/library_contract.py#PRECONDITION_TEST_IDS", "design_ref": "§2.1, §6"}
    p1_trace = {"slot_id": "P1-TRACE", "part": "p1", "points": 10, "scorer": "machine+professor",
                "formula": "教員基準の必須 R→AC→公開操作→テストのうち、P1凍結の ID と実在する対応を確認できた比率 × 10。"
                           "本体が空のテストは対応ありに数えない。F01–F14 の形式充足率ではない。", "design_ref": "§6"}
    p1_judg = {"slot_id": "P1-JUDGMENT", "part": "p1", "points": 20, "scorer": "professor",
               "sub": [{"id": "reason_alternative", "points": 10, "axis": "理由と具体的な別案", "levels": [0, 5, 10]},
                       {"id": "cost_responsibility", "points": 10, "axis": "選択の代償と責務", "levels": [0, 5, 10]}],
               "scope": "P1凍結時点の決定カード・仕様・判断ログだけ。口頭・P2・M8 を見て遡及しない。", "design_ref": "§6"}
    p2_pred = {"slot_id": "P2-PREDICT", "part": "p2", "points": 10, "scorer": "machine",
               "sub": [{"id": "change_set", "points": 5}, {"id": "keep_set", "points": 5}],
               "formula": "各5 × |S∩K| / |S∪K|（双方空なら満点、片方だけ空は0）", "design_ref": "§5, §6"}
    p2_rev = {"slot_id": "P2-REVISION", "part": "p2", "points": 15, "scorer": "machine+professor",
              "sub": [{"id": "f2p", "points": 5, "scorer": "machine", "formula": "F2P の充足（失敗→成功と、元から成功）/ 固定分母 × 5"},
                      {"id": "p2p", "points": 5, "scorer": "machine", "formula": "P2P の P2 充足 / 固定分母 × 5。P1 由来の欠陥を新規回帰として二重減点しない。"},
                      {"id": "spec_revision", "points": 5, "scorer": "professor", "formula": "カードに固定した変更／不変の AC と検証可能な期待値の充足", "levels": [0, FIVE_HALVES, 5]}],
              "design_ref": "§5, §6"}
    p2_mut = {"slot_id": "P2-MUTATION", "part": "p2", "points": 10, "scorer": "machine+professor",
              "sub": [{"id": "quiz_slot_1", "points": 5}, {"id": "quiz_slot_2", "points": 5}],
              "per_quiz": {
                  "q1": {"points": 1, "scorer": "machine", "axis": "指定入力で、元の版と変異版の観測出力が変わるか"},
                  "q2": {"points": 1, "scorer": "machine", "axis": "変異版の出力は何か（例外型と状態を含む）"},
                  "q3": {"points": 1, "scorer": "machine", "axis": "指定入力に対する結果の根拠となる操作と条件を選ぶ"},
                  "q4": {"points": 2, "scorer": "professor",
                         "prompt": "変異が指定入力にどう働くか、結果と根拠を説明せよ。結果が同じなら、差が出る別入力も示せ。",
                         "parts": [{"id": "q4_a", "points": 1, "axis": "変異の働き（指定入力で結果がどうなるかの根拠）"},
                                   {"id": "q4_b", "points": 1, "axis": "結果とその因果（結果が同じなら、差が出る別入力とその結果）"}],
                         "levels": Q4_LEVELS}},
              "notes": "Q1–Q3 は機械の 0/1。Q4 は教員が2つの部分にそれぞれ 0、1/2、1 を付ける。未採点は pending。Q1 が誤りでも Q2–Q4 を連鎖して減点しない。",
              "design_ref": "§5.1, §6"}
    p2_turn = {"slot_id": "P2-TURN-DECISION", "part": "p2", "points": 10, "scorer": "professor", "levels": [0, 5, 10],
               "scope": "変更票の修正理由・比較した案・採った代償のみ。口頭とは独立。", "design_ref": "§6"}
    p2_oral = {"slot_id": "P2-ORAL", "part": "p2", "points": 15, "scorer": "professor",
               "sub": [{"id": "q1", "points": 5, "levels": [0, FIVE_HALVES, 5], "axis": "自分の答案に即した変更箇所・理由・影響"},
                       {"id": "q2_result", "points": 5, "levels": [0, FIVE_HALVES, 5], "axis": "別入力の結果"},
                       {"id": "q2_basis", "points": 5, "levels": [0, FIVE_HALVES, 5], "axis": "その結果の根拠"}],
               "design_ref": "§6"}
    if not public:
        p1_trace["denominator_ref"] = "ledger/teacher-ledger.json"
        p1_trace["empty_test_rule_ref"] = "rules/m8-rules.json#empty_test_rule"
        p2_pred["key_ref"] = "ledger/teacher-ledger.json#cards"
        p2_rev["denominators_ref"] = "cases/index.v2.json"
        p2_oral["bank_ref"] = "oral/oral-bank.v2.json"
        p1_contract["case_index_ref"] = "cases/index.v2.json#p1_contract_scored_ids,p1_precondition_ids"
    return [p1_contract, p1_trace, p1_judg, p2_pred, p2_rev, p2_mut, p2_turn, p2_oral]


def build_rubrics(n_scored, n_pre):
    base = {"rubric_schema": "n1.rubric/v2", "rubric_version": "2",
            "grading": {"p1": 40, "p2": 60, "rounding": "display_half_up_2",
                        "computation": "有理数で計算し、表示だけ小数第2位の half-up。分母0・欠測は未判定で0点とは別"},
            "totals": {"p1": 40, "p2": 60, "sum": 100},
            "no_adjustment": ["速度", "書式の合否", "語数", "AI執筆の推定"]}
    pub = dict(base, visibility="public", slots=rubric_common(n_scored, n_pre, True))
    write_v2_json("public/rubric.json", pub)
    staff = dict(base, visibility="staff", answer_key_version=KEY_V2, slots=rubric_common(n_scored, n_pre, False))
    staff["mutation_composition"] = {
        "slots": {"quiz_slot_1": "YES と NO のどちらかを事前固定の順で割り当てる", "quiz_slot_2": "残りの一方"},
        "composition": "全員に YES 1問・NO 1問（設計 §5.1）。どちらがどの枠かは fixtures/quiz の order とテンプレートで決まる。学生には出さない。",
        "q4_parts": {"yes": {"q4_a": "mechanism", "q4_b": "effect"}, "no": {"q4_a": "invariance", "q4_b": "contrast"}},
        "templates_ref": "mutation/templates/*.v2.json", "q3_pool_ref": "mutation/q3-pool.v2.json"}
    staff["x_supersedes"] = supersedes("grading/rubric.json")
    staff["x_changes"] = ["P1-CONTRACT の分母を公開4操作の22件にし、初期化8件を前提検証に分けた（指摘1、設計 §2.1・§6）",
                          "YES/NO の内訳を学生向けの public/rubric.json から外し、この教員用ファイルに移した（指摘2、設計 §5.1）",
                          "浮動小数点数を有理数 {num,den} に直した（指摘4）"]
    write_v2_json("staff/rubric-internal.json", staff)
    text = canonical.dumps(pub).decode("utf-8")
    for word in ("YES", "NO", "yes", "mechanism", "invariance", "contrast", "teacher-ledger", "expected/", "oral-bank", "mutation/"):
        assert word not in text, word


def main():
    ba.main()  # 固定済みの K-2026.12.22-1 が1バイトも変わらずに再現できることの検査
    contract = load_public_contract()
    scored, pre = build_case_index(contract)
    build_q3_pool()
    build_templates()
    build_quizzes()
    check_quiz_corrections()
    build_g2_index()
    check_g4()
    build_oral()
    build_rubrics(len(scored), len(pre))
    print("ok: key=%s g2=%d (v2=%d) p1_contract=%d precondition=%d" % (
        KEY_V2, len(G2_V2), sum(e["version"] == "2" for e in G2_V2), len(scored), len(pre)))


if __name__ == "__main__":
    main()
