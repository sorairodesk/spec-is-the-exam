"""鍵の版 K-2026.12.27-1 の追記資産（変更カード C7「延滞料の導入」）を足す生成器。

`python3 materials/tools/build_v4.py` で次を行う。

1. build_v3.main() を走らせ、K-2026.12.22-1〜-3 の固定資産が1バイトも変わらずに
   再現できることを確かめる（違えば FrozenAssetError で止まる）。
2. 次の新しいファイルを足す。既にあるファイルは上書きしない。

足すもの（カード cards/C7.json は人が書いた固定の資産で、ここでは作らない）:
  reference/c7/library_submission.py        P1 の参照実装に最小の変更を加えた参照実装
  cases/c7/*.case.json                      C7 の台本14本（F2P 6、P2P 8）
  cases/mutation/MUT-C7-A3-01-*.case.json   変異の台本3本
  c7/expected/cases/{c7,mutation}/          期待値。G2 は expected/ の差分ゼロを要求するので別の場所に置く
  cases/index.v3.json                       v2 に C7 を足した索引
  ledger/c7.json                            教員台帳の追補
  mutation/q3-pool-c7.json                  v2 の O1〜O9 に O10 を足した候補
  mutation/templates/MUT-C7-A3-01.json      変異テンプレート（slot_order を持つ）
  oral/oral-bank.v3.json                    v2 に C7 の問題を足した問題集
  fixtures/demo/spec-c7-p2.json             デモの合成 C7 の P2 仕様
  generation/replay/demo-c7-p2.json         その仕様に一致する再生データ

C7 は自動の採択の列に入れない（教授が明示して選ぶ）。G2 の57件とは別に数える。
参照実装は文字列として読むだけで import / exec しない。
"""

from __future__ import annotations

import copy
import hashlib
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import build_assets as ba  # noqa: E402
import build_v3  # noqa: E402
import canonical  # noqa: E402
import case_defs as cd  # noqa: E402
import case_defs_c7 as c7  # noqa: E402
from teacher_model import C7, P1, simulate  # noqa: E402

KEY_V4 = "K-2026.12.27-1"
REF_P1 = "reference/p1/library_submission.py"
REF_C7 = "reference/c7/library_submission.py"
TEMPLATE_ID = c7.TEMPLATE["id"]
INDEX_V3 = "cases/index.v3.json"


def expected_rel(suite, case_id):
    return "c7/expected/cases/%s/%s.expected.json" % (suite, case_id)


# ------------------------------------------------------------------ 期待値と手書きの表の突き合わせ
def observed(steps):
    """期待値の手順から、HAND と比べる値（返却の円・期限・一覧の loan_id・例外名）だけを取り出す。"""
    out = []
    for s in steps:
        if s["kind"] == "raise":
            out.append(s["exception"])
        elif s["kind"] == "return":
            v = s["value"]
            if isinstance(v, str):
                out.append(v)
            elif isinstance(v, list):
                out.append([r["loan_id"] for r in v])
            elif v["type"] == "ReturnReceipt":
                out.append(v["fee_yen"])
    return out


def write_case(suite, case_id, purpose, ac_ids, steps, expected_steps, extra=None):
    script = {"schema": "n1.case/v1", "case_id": case_id, "purpose": purpose, "card": "C7",
              "ac_ids": ac_ids, "steps": copy.deepcopy(steps)}
    exp = {"case_id": case_id, "answer_key_version": KEY_V4, "steps": expected_steps}
    exp.update(extra or {})
    ba.write_json("cases/%s/%s.case.json" % (suite, case_id), script)
    build_v3.write_json(expected_rel(suite, case_id), exp)


def build_cases():
    assert [c[0] for c in c7.CASES] == list(c7.HAND)
    for case_id, purpose, acs, steps in c7.CASES:
        new, old = simulate(steps, C7), simulate(steps, P1)
        assert observed(new) == c7.HAND[case_id], (case_id, observed(new), c7.HAND[case_id])
        if purpose == "F2P":
            assert new != old, "%s: F2P なのに P1 と同じ" % case_id
        else:
            assert new == old, "%s: P2P なのに P1 と違う" % case_id
        write_case("c7", case_id, purpose, acs, steps, new)
    # C7 の参照実装にも当てる P1 契約30件と、共通の変異3本の期待値は、C7 で変わらない
    for case_id, _, _, steps in cd.P1_CONTRACT:
        assert simulate(steps, C7) == simulate(steps, P1), case_id
    for t in cd.TEMPLATES:
        if t["card"] is None:
            for role in ("yes", "no", "witness"):
                assert simulate(t[role], C7) == simulate(t[role], P1), (t["id"], role)
                assert simulate(t[role], t["mutator"](C7)) == simulate(t[role], t["mutator"](P1)), (t["id"], role)


# ------------------------------------------------------------------ 参照実装
def build_reference():
    text = ba.read_text(REF_P1)

    def rep(find, repl):
        nonlocal text
        text = ba.replace_once(text, find, repl, "c7 " + find.strip().splitlines()[0])

    rep('"""P1 参照実装（旧版：標準14日、延滞料0円、0日貸出可）。',
        '"""C7 改訂版参照実装（P1 に延滞料を足したもの：猶予3日、1日100円、上限1,000円。'
        '初期化で受け取った貸出は対象外）。')
    rep("    returned_on: date | None = None\n\n    def as_record",
        "    returned_on: date | None = None\n    late_fee_applies: bool = True\n\n    def as_record")
    rep('''    DAILY_YEN = 0

    def fee_yen(self, due_on: date, returned_on: date) -> int:
        overdue = (returned_on - due_on).days
        if overdue > 0:
            return self.DAILY_YEN * overdue
        return 0
''', '''    DAILY_YEN = 100
    GRACE_DAYS = 3
    MAX_YEN = 1000

    def fee_yen(self, loan: Loan, returned_on: date) -> int:
        if not loan.late_fee_applies:
            return 0
        charged = (returned_on - loan.due_on).days - self.GRACE_DAYS
        if charged > 0:
            return min(self.DAILY_YEN * charged, self.MAX_YEN)
        return 0
''')
    rep('''    for rec in initial_loans:
        state.register.add(Loan(rec.loan_id, rec.copy_id, rec.borrower_id, rec.borrowed_on, rec.due_on))
''', '''    # 初期化で受け取る貸出は変更前からの貸出なので、延滞料をかけない
    late_fee_applies = False
    for rec in initial_loans:
        state.register.add(Loan(rec.loan_id, rec.copy_id, rec.borrower_id, rec.borrowed_on, rec.due_on,
                                late_fee_applies=late_fee_applies))
''')
    rep("    loan = Loan(state.register.new_id(), copy_id, borrower_id, on, due_on)\n",
        "    loan = Loan(state.register.new_id(), copy_id, borrower_id, on, due_on, late_fee_applies=True)\n")
    rep("    fee = state.fee_policy.fee_yen(loan.due_on, on)\n", "    fee = state.fee_policy.fee_yen(loan, on)\n")
    ba.write_text(REF_C7, text)
    return text


# ------------------------------------------------------------------ 索引・台帳
def build_index():
    v2_rel = "cases/index.v2.json"
    doc = copy.deepcopy(ba.read_json(v2_rel))

    def item(suite, case_id, purpose, ac_ids):
        return {"case_id": case_id, "purpose": purpose, "card": "C7", "ac_ids": ac_ids,
                "expected": expected_rel(suite, case_id)}

    doc["index_schema"] = "n1.case-index/v3"
    doc["suites"]["c7"] = [item("c7", cid, purpose, acs) for cid, purpose, acs, _ in c7.CASES]
    doc["suites"]["mutation"] += [
        item("mutation", "%s-%s" % (TEMPLATE_ID, role.upper()), "MUT_" + role.upper(), [c7.TEMPLATE["ac"]])
        for role in ("yes", "no", "witness")]
    doc["total"] = sum(len(v) for v in doc["suites"].values())
    doc["x_expected_rule"] = "項目に expected があれば materials からのそのパス、なければ expected/cases/<suite>/<case_id>.expected.json。"
    doc["x_supersedes"] = build_v3.canonical_supersedes(v2_rel)
    build_v3.write_json(INDEX_V3, doc)


def build_ledger():
    rel = "ledger/teacher-ledger.json"
    base = ba.read_json(rel)
    options = base["cards"]["C1"]["options_presented"]
    assert len(options) == 14
    build_v3.write_json("ledger/c7.json", {
        "ledger_schema": "n1.ledger-addendum/v1", "answer_key_version": KEY_V4, "visibility": "staff",
        "base": {"path": rel, "sha256": canonical.sha256(base)},
        "cards": {"C7": {"change_keys": ["R4", "A3"], "keep_keys": ["A2", "A7", "A8"],
                         "options_presented": list(options)}}})


# ------------------------------------------------------------------ 変異テンプレート
def build_template(p1_text, c7_text):
    t = c7.TEMPLATE
    pool_v2_rel = "mutation/q3-pool.v2.json"
    pool_rel = "mutation/q3-pool-c7.json"
    options = ba.read_json(pool_v2_rel)["options"] + [c7.Q3_NEW_OPTION]
    assert [o["id"] for o in options] == ["O%d" % i for i in range(1, 11)]
    build_v3.write_json(pool_rel, {
        "pool_id": "MUT-Q3-POOL-C7", "answer_key_version": KEY_V4, "options": options,
        "note": "C7 の問題に使う候補。O1〜O9 は q3-pool.v2.json と同じで、表示順は固定（O1..O10）。"})

    mutant_model = C7.with_mut("fee_initial")
    roles = {}
    for role in ("yes", "no", "witness"):
        orig, mut = simulate(t[role], C7), simulate(t[role], mutant_model)
        assert (observed(orig), observed(mut)) == c7.HAND_MUTATION[role], (role, observed(orig), observed(mut))
        assert (orig == mut) == (role == "no"), role
        case_id = "%s-%s" % (TEMPLATE_ID, role.upper())
        write_case("mutation", case_id, "MUT_" + role.upper(), [t["ac"]], t[role], orig, {"x_mutant_steps": mut})
        roles[role] = {"case_id": case_id, "original": orig, "mutant": mut}

    assert t["from"] not in p1_text
    mutant_text = ba.replace_once(c7_text, t["from"], t["to"], TEMPLATE_ID)
    keys = {r: ba.project(roles[r]["mutant"], t["q2"]) for r in ("yes", "no")}
    assert keys == {"yes": [200], "no": [200]}
    order = t["slot_order"]
    build_v3.write_json("mutation/templates/%s.json" % TEMPLATE_ID, {
        "template_schema": "n1.mutation-template/v1", "answer_key_version": KEY_V4, "visibility": "staff",
        "template_id": TEMPLATE_ID, "ac_id": t["ac"], "card": t["card"], "target_op": t["op"],
        "ast_transform": {"kind": t["kind"], "from": t["from"], "to": t["to"]},
        "position_match": {"location": t["location"], "anchor": t["from"], "must_match_exactly_once": True,
                           "checked_references": [REF_C7]},
        "pair_unit": ba.read_json("mutation/templates/MUT-C1-A3-01.v3.json")["pair_unit"],
        "scripts": {r: {"case_id": v["case_id"], "script": "cases/mutation/%s.case.json" % v["case_id"],
                        "expected": expected_rel("mutation", v["case_id"])} for r, v in roles.items()},
        "expectations": {r: {"original_steps": v["original"], "mutant_steps": v["mutant"]} for r, v in roles.items()},
        "q2": {"projection": t["q2"], "yes_key": keys["yes"], "no_key": keys["no"],
               "prompt": "変異版の出力は何か（両問とも同じ文面）"},
        "q3": {"condition_id": t["q3"]["condition_id"], "pool_ref": pool_rel,
               "accepted": {"yes": t["q3"]["yes"], "no": t["q3"]["no"]}},
        "q4_scale": {"levels": [0, {"num": 1, "den": 2}, 1],
                     "parts": {"yes": ["mechanism", "effect"], "no": ["invariance", "contrast"]},
                     "keys": t["q4"], "scorer": "professor"},
        "priority": t["priority"],
        "reference_pair": {"base_card": "C7", "base_reference": REF_C7, "base_sha256": ba.sha_text(c7_text),
                           "find": t["from"], "replace": t["to"], "mutant_sha256": ba.sha_text(mutant_text),
                           "same_ac_pair": True},
        "slot_order": {"order": order, "slots": {"quiz_slot_%d" % (i + 1): k for i, k in enumerate(order)},
                       "rule": build_v3.SLOT_RULE, "source": "K-2026.12.27-1 で定義"},
    })


# ------------------------------------------------------------------ 口頭
ORAL_C7 = {
    "clause_id": "C7-A3",
    "q1_variants": [
        ("C7-Q1-v1", "延滞料を足すとき、どこを変更しましたか。変更前からの貸出に料金がかからないことは、どこで決まりますか。"),
        ("C7-Q1-v2", "貸出が延滞料の対象かどうかを、どこに持たせましたか。公開のデータ型を変えずに済んだ理由も説明してください。"),
        ("C7-Q1-v3", "猶予の3日と上限の1,000円は、コードのどこで効きますか。"),
        ("C7-Q1-v4", "同じ本を返してから借り直すと、延滞料の対象はどう決まりますか。コードで示してください。"),
    ],
    "q2_variants": [
        ("C7-Q2-v1", "変更後に借りた本（期限12/15）を12/20に返すと延滞料はいくらですか。計算の式を言ってください。"),
        ("C7-Q2-v2", "変更後に借りた本（期限12/15）を12/18に返すと延滞料はいくらですか。"),
        ("C7-Q2-v3", "変更前からの貸出（期限12/15）を12/27に返すと延滞料はいくらですか。"),
        ("C7-Q2-v4", "変更後に借りた本（期限12/15）を翌年1/15に返すと延滞料はいくらですか。"),
    ],
    "accepted_examples": {
        "q1": [
            "貸出の内部の記録に対象かどうかの欄を足した。初期化は対象外、貸出は対象にして、料金の方針クラスが欄を見る。",
            "超過日数から猶予の3日を引き、残りが正のときだけ100円を掛けて、1,000円を超えないようにした。",
        ],
        "q2": [
            "200円。5日超過から猶予の3日を引いた2日に100円を掛ける。",
            "0円。3日超過は猶予の中。",
            "0円。変更前からの貸出は対象外。",
            "1000円。31日超過は上限に達する。",
        ],
    },
}


def build_oral():
    v2_rel = "oral/oral-bank.v2.json"
    doc = copy.deepcopy(ba.read_json(v2_rel))
    doc["answer_key_version"] = KEY_V4
    doc["cards"]["C7"] = dict(ORAL_C7, **{k: [{"id": i, "text": x} for i, x in ORAL_C7[k]]
                                          for k in ("q1_variants", "q2_variants")})
    doc["x_supersedes"] = build_v3.canonical_supersedes(v2_rel)
    doc["x_changes"] = ["cards.C7 を足した。ほかは v2 と同じ"]
    build_v3.write_json("oral/oral-bank.v3.json", doc)


# ------------------------------------------------------------------ デモの P2 仕様と再生データ
NEW_ACS = [
    # (id, 受け入れ条件の文, given, 返却日, 延滞料, test_id)
    ("A10", "WHEN 新規の貸出を期限の3日後に返却する THE SYSTEM SHALL 延滞料を0円にする",
     {"loan": "new", "due": "2026-12-15"}, "2026-12-18", 0, "T_fee_grace"),
    ("A11", "WHEN 新規の貸出を期限の5日後に返却する THE SYSTEM SHALL 延滞料を200円にする",
     {"loan": "new", "due": "2026-12-15"}, "2026-12-20", 200, "T_fee_daily"),
    ("A12", "WHEN 新規の貸出を期限の31日後に返却する THE SYSTEM SHALL 延滞料を上限の1000円にする",
     {"loan": "new", "due": "2026-12-15"}, "2027-01-15", 1000, "T_fee_cap"),
    ("A13", "WHEN 初期化で受け取った貸出を期限の5日後に返却する THE SYSTEM SHALL 延滞料を0円にする",
     {"initial_loan": {"copy": "B02", "borrowed_on": "2026-12-01", "due_on": "2026-12-15"}},
     "2026-12-20", 0, "T_fee_existing"),
]


def build_demo_spec():
    spec1 = ba.read_json("fixtures/dev/spec-1.json")
    sha1 = canonical.sha256(spec1)
    doc = copy.deepcopy(spec1)
    reqs = {r["id"]: r for r in doc["requirements"]}
    reqs["R4"]["text"] = ("返却日を記録し延滞料を返す。新規の貸出は期限から3日までの遅れを0円とし、4日目から1日100円、"
                          "1冊の上限を1000円とする。初期化で受け取った貸出の延滞料は0円とする。")
    for ac_id, text, given, returned_on, fee, test_id in NEW_ACS:
        doc["acceptance_criteria"].append({
            "id": ac_id, "requirements": ["R4"], "text": text, "form": "ears", "op": "return_book",
            "io_ref": "IO-return", "error_tag": None, "given": given,
            "input": {"returned_on": returned_on}, "expected": {"fee_yen": fee}})
        doc["trace"].append({"requirement": "R4", "ac": ac_id, "symbol": "library_submission.return_book",
                             "test_id": test_id})
    doc["fields"]["tradeoffs"] = ("期限は貸出時に確定して保存する。延滞料の対象かどうかも貸出ごとに内部で保存する。"
                                  "保存する情報は1つ増えるが、初期化で受け取った貸出には延滞料をかけずに済む。")
    doc["tradeoff_items"].append({
        "choice": "貸出ごとに延滞料の対象かを内部で覚える",
        "alternatives": ["返却時に全部の貸出へ新しい料金をかける"],
        "cost": "内部の貸出の項目が1つ増える"})
    doc["revision"] = {"parent_spec_sha": sha1,
                       "note": "C7 に合わせて、R4 に延滞料の猶予・料金・上限と初期化で受け取った貸出の扱いを足し、"
                               "受け入れ条件 A10〜A13 を足した。期限当日は0円の A3 は変えない"}
    rel = "fixtures/demo/spec-c7-p2.json"
    build_v3.write_json(rel, doc)
    return canonical.sha256(doc), rel


TEST_P2_EXTRA = '''
    def test_T_fee_grace(self):
        """R4・A10：期限の3日後の返却は0円。"""
        state = _state("B01")
        record = lib.borrow(state, "B01", "U1", on=date(2026, 12, 1))
        self.assertEqual(lib.return_book(state, record.loan_id, on=date(2026, 12, 18)).fee_yen, 0)

    def test_T_fee_daily(self):
        """R4・A11：期限の5日後の返却は200円。"""
        state = _state("B01")
        record = lib.borrow(state, "B01", "U1", on=date(2026, 12, 1))
        self.assertEqual(lib.return_book(state, record.loan_id, on=date(2026, 12, 20)).fee_yen, 200)

    def test_T_fee_cap(self):
        """R4・A12：期限の31日後の返却は上限の1000円。"""
        state = _state("B01")
        record = lib.borrow(state, "B01", "U1", on=date(2026, 12, 1))
        self.assertEqual(lib.return_book(state, record.loan_id, on=date(2027, 1, 15)).fee_yen, 1000)

    def test_T_fee_existing(self):
        """R4・A13：初期化で受け取った貸出は、5日遅れで返しても0円。"""
        initial = LoanRecord("L-OLD", "B02", "U1", date(2026, 12, 1), date(2026, 12, 15))
        state = _state("B01", "B02", initial_loans=(initial,))
        self.assertEqual(lib.return_book(state, "L-OLD", on=date(2026, 12, 20)).fee_yen, 0)
'''


def student_test():
    head = build_v3.TEST_HEAD.format(label="P2（C7 改訂後）", cls="LibraryP2Test", days=14, due_day=15)
    head = ba.replace_once(head, "デモの合成 C2 の流れで使う。", "デモの合成 C7 の流れで使う。", "test head")
    return (head + TEST_P2_EXTRA).rstrip("\n") + "\n" + build_v3.TEST_TAIL


def build_replay(spec_sha, spec_rel):
    test = student_test()
    build_v3.write_json("generation/replay/demo-c7-p2.json", {
        "schema": "n1.replay/v1",
        "replay_id": "replay-demo-c7-p2",
        "match": {"spec_sha": spec_sha},
        "note": build_v3.REPLAY_NOTE,
        "files": {"library_submission.py": ba.read_text(REF_C7)},
        "x_test_files": {"test_library_submission.py": test},
        "x_phase": "P2",
        "x_saved_artifact": {
            "is_saved_artifact": True,
            "claude_api_called": False,
            "generator": "none（教材担当が固定した保存済みの生成物）",
            "fixed_in_key": KEY_V4,
            "demo_only": True,
        },
        "x_source": {
            "files": {"library_submission.py": {"kind": "reference_implementation_verbatim", "path": REF_C7,
                                                "sha256": build_v3.file_sha(REF_C7), "x_hash_basis": "file_bytes"}},
            "x_test_files": {"test_library_submission.py": {"kind": "authored_by_l0",
                                                            "sha256": hashlib.sha256(test.encode("utf-8")).hexdigest(),
                                                            "x_hash_basis": "file_bytes",
                                                            "test_ids_from": spec_rel + "#trace"}},
        },
    })


def main():
    build_v3.main()  # 固定済みの K-2026.12.22-1〜-3 が1バイトも変わらずに再現できることの検査
    build_cases()
    c7_text = build_reference()
    build_index()
    build_ledger()
    build_template(ba.read_text(REF_P1), c7_text)
    build_oral()
    spec_sha, spec_rel = build_demo_spec()
    build_replay(spec_sha, spec_rel)
    print("ok: key=%s c7_cases=%d template=%s spec_c7_p2=%s" % (KEY_V4, len(c7.CASES), TEMPLATE_ID, spec_sha[:12]))


if __name__ == "__main__":
    main()
