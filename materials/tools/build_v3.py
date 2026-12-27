"""鍵の版 K-2026.12.22-3 の追記資産を足す生成器。

`python3 materials/tools/build_v3.py` で次を行う。

1. build_v2.main() を走らせ、固定済みの K-2026.12.22-1 と K-2026.12.22-2 の資産が
   1バイトも変わらずに再現できることを確かめる（違えば FrozenAssetError で止まる）。
2. 次の新しいファイルを足す。既にあるファイルは上書きしない。

足すもの:
  mutation/templates/*.v3.json      YES/NO を quiz_slot_1・quiz_slot_2 に置く並び順（slot_order）を足す。
                                    v2 のほかの項目は1つも変えない。カード用の3本は fixtures/quiz の order と同じ
  fixtures/demo/spec-c2-p2.json     デモの合成 C2 の P2 仕様（開発用の spec-1 を C2 に合わせて改訂したもの）
  generation/replay/*.json          本番の再生データ（n1.replay/v1）。保存済みの生成物で、Claude API は呼ばない

参照実装は文字列として読むだけで import / exec しない。学生テストの文字列も実行しない。
"""

from __future__ import annotations

import copy
import hashlib
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import build_assets as ba  # noqa: E402
import build_v2  # noqa: E402
import canonical  # noqa: E402

KEY_V2 = build_v2.KEY_V2
KEY_V3 = "K-2026.12.22-3"
TEMPLATE_IDS = ["MUT-C2-A2-01", "MUT-C1-A3-01", "MUT-C6-A4-01", "MUT-SH-A5-01", "MUT-SH-A1-01", "MUT-SH-A7-01"]


def canonical_supersedes(rel):
    """v2 の資産は浮動小数点数を含まないので、正準 JSON のハッシュで記録する。"""
    return {"path": rel, "sha256": canonical.sha256(ba.read_json(rel)), "x_hash_basis": "canonical_json"}


def write_json(rel, obj):
    canonical.dumps(obj)  # float が残っていれば ValueError
    return ba.write_json(rel, obj)


def file_sha(rel):
    with open(ba.path(*rel.split("/")), "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


# ------------------------------------------------------------------ 依頼2: 枠の並び順
# 設計 §5.1「実出題は相互ヒントのない組・表示順を Day 1 の資産で固定する」。
# 枠1の中身が常に YES（または NO）だと、枠の位置が正解の手がかりになる。そこで
# テンプレートごとに順を固定し、YES が先の順と NO が先の順を混ぜる。
# カード用の3本は Day 1 の fixtures/quiz（quiz-1〜3）の order をそのまま写す。
# 共通（SH）の3本は、優先順位（A5=2、A1=2、A7=3）の順に NO 先・YES 先・NO 先とする。
FIXTURE_FOR = {"MUT-C2-A2-01": "quiz-1", "MUT-C1-A3-01": "quiz-2", "MUT-C6-A4-01": "quiz-3"}
SH_SLOT_ORDER = {"MUT-SH-A5-01": ["NO", "YES"], "MUT-SH-A1-01": ["YES", "NO"], "MUT-SH-A7-01": ["NO", "YES"]}
SLOT_RULE = ("slot_order[i] の問題（YES は scripts.yes、NO は scripts.no）を quiz_slot_{i+1}（quizzes.slot = i+1）に置く。"
             "学生版の組でも参照の組（reference_pair）でも同じ順にする。学生には YES/NO の区別も、この順も出さない（設計 §5.1）。")


def slot_order_for(tid):
    if tid in FIXTURE_FOR:
        fx = ba.read_json("fixtures/quiz/%s.v2.json" % FIXTURE_FOR[tid])
        assert fx["template_id"] == tid, tid
        order = list(fx["order"])
        source = "fixtures/quiz/%s.v2.json#order（Day 1 の固定クイズと同じ順）" % FIXTURE_FOR[tid]
    else:
        order = list(SH_SLOT_ORDER[tid])
        source = "K-2026.12.22-3 で定義（共通テンプレート。YES 先と NO 先を混ぜる）"
    assert sorted(order) == ["NO", "YES"], (tid, order)
    return {"order": order, "slots": {"quiz_slot_%d" % (i + 1): k for i, k in enumerate(order)},
            "rule": SLOT_RULE, "source": source}


def build_templates_v3():
    out = {}
    for tid in TEMPLATE_IDS:
        v2_rel = "mutation/templates/%s.v2.json" % tid
        v2 = ba.read_json(v2_rel)
        assert v2["answer_key_version"] == KEY_V2, tid
        doc = copy.deepcopy(v2)
        doc["answer_key_version"] = KEY_V3
        doc["slot_order"] = slot_order_for(tid)
        doc["x_supersedes"] = canonical_supersedes(v2_rel)
        doc["x_changes"] = ["slot_order を足した（YES/NO を quiz_slot_1・quiz_slot_2 に置く順。設計 §5.1 の表示順の固定）",
                            "answer_key_version を K-2026.12.22-3 に。ほかの項目は v2 と同じ"]
        # slot_order 以外の中身は v2 と同じ（x_supersedes・x_changes・版は除く）
        for k in v2:
            if k in ("answer_key_version", "x_supersedes", "x_changes"):
                continue
            assert doc[k] == v2[k], (tid, k)
        write_json("mutation/templates/%s.v3.json" % tid, doc)
        out[tid] = doc
    orders = [tuple(d["slot_order"]["order"]) for d in out.values()]
    assert ("YES", "NO") in orders and ("NO", "YES") in orders  # 位置が手がかりにならないこと
    return out


# ------------------------------------------------------------------ 依頼1: デモの P2 仕様
def build_demo_spec():
    spec1 = ba.read_json("fixtures/dev/spec-1.json")
    sha1 = canonical.sha256(spec1)
    doc = copy.deepcopy(spec1)
    reqs = {r["id"]: r for r in doc["requirements"]}
    reqs["R3"]["text"] = "新規貸出の期限は、貸出期間の標準日数（21日）から決める。確定済みの期限は変えない。"
    acs = {a["id"]: a for a in doc["acceptance_criteria"]}
    acs["A2"]["text"] = "WHEN 新規に貸し出す THE SYSTEM SHALL 期限を貸出日＋21日にする"
    acs["A2"]["expected"] = {"due": "borrowed_on+21d"}
    doc["acceptance_criteria"].append({
        "id": "A8", "requirements": ["R5"],
        "text": "WHEN 初期化で受け取った貸出の期限を照会する THE SYSTEM SHALL 貸出時に確定した期限を返す",
        "form": "ears", "op": "due_date", "io_ref": "IO-due", "error_tag": None,
        "given": {"initial_loan": {"copy": "B02", "borrowed_on": "2026-12-01", "due_on": "2026-12-15"}},
        "input": {}, "expected": {"due": "2026-12-15"}})
    doc["trace"].append({"requirement": "R5", "ac": "A8", "symbol": "library_submission.due_date", "test_id": "T_due_existing"})
    doc["revision"] = {"parent_spec_sha": sha1,
                       "note": "C2 に合わせて、新規貸出の標準期間を14日から21日にし、確定済みの期限を変えない受け入れ条件 A8 を足した"}
    rel = "fixtures/demo/spec-c2-p2.json"
    write_json(rel, doc)
    return sha1, canonical.sha256(doc), rel


# ------------------------------------------------------------------ 依頼1: 学生テスト（保存済みの生成物）
TEST_HEAD = '''"""保存済みの生成物：{label}の学生テスト（再生データ）。

デモの合成 C2 の流れで使う。Claude API で生成したものではなく、教材担当（L0）が
仕様の trace の test_id に合わせて書いて固定した。ホストでは import / exec しない。
"""

import unittest
from datetime import date

import library_submission as lib
from library_contract import AlreadyLoaned, CopySpec, InvalidPeriod, LoanRecord


def _state(*copy_ids, borrowers=("U1",), initial_loans=()):
    copies = tuple(CopySpec(copy_id, None) for copy_id in copy_ids)
    return lib.init_library(copies, tuple(borrowers), initial_loans=tuple(initial_loans))


class {cls}(unittest.TestCase):
    def test_T_borrow_dup(self):
        """R1・A1：貸出中の本は AlreadyLoaned で拒否し、登録は1件のまま。"""
        state = _state("B01", borrowers=("U1", "U2"))
        lib.borrow(state, "B01", "U1", on=date(2026, 12, 1))
        with self.assertRaises(AlreadyLoaned):
            lib.borrow(state, "B01", "U2", on=date(2026, 12, 2))
        self.assertEqual(len(lib.active_loans(state)), 1)

    def test_T_due_new(self):
        """R3・A2：新規貸出の期限は貸出日＋{days}日。"""
        state = _state("B01")
        record = lib.borrow(state, "B01", "U1", on=date(2026, 12, 1))
        self.assertEqual(lib.due_date(state, record.loan_id), date(2026, 12, {due_day}))

    def test_T_return_ontime(self):
        """R4・A3：期限当日の返却は延滞料0円。"""
        state = _state("B01")
        record = lib.borrow(state, "B01", "U1", on=date(2026, 12, 1))
        receipt = lib.return_book(state, record.loan_id, on=record.due_on)
        self.assertEqual(receipt.fee_yen, 0)

    def test_T_init_negative(self):
        """R3・A4：負の期間は InvalidPeriod。"""
        with self.assertRaises(InvalidPeriod):
            lib.init_library((CopySpec("B01", -1),), ("U1",))

    def test_T_active_order(self):
        """R5・A5：現用一覧は copy_id の昇順。"""
        state = _state("B01", "B02")
        lib.borrow(state, "B02", "U1", on=date(2026, 12, 1))
        lib.borrow(state, "B01", "U1", on=date(2026, 12, 2))
        self.assertEqual([r.copy_id for r in lib.active_loans(state)], ["B01", "B02"])

    def test_T_init_independent(self):
        """R2・A6：初期化ごとに独立した状態。"""
        first = _state("B01")
        second = _state("B01")
        lib.borrow(first, "B01", "U1", on=date(2026, 12, 1))
        self.assertEqual(len(lib.active_loans(second)), 0)
'''

TEST_P2_EXTRA = '''
    def test_T_due_existing(self):
        """R5・A8：初期化で受け取った貸出の期限は、確定済みの 12/15 のまま。"""
        initial = LoanRecord("L-OLD", "B02", "U1", date(2026, 12, 1), date(2026, 12, 15))
        state = _state("B01", "B02", initial_loans=(initial,))
        self.assertEqual(lib.due_date(state, "L-OLD"), date(2026, 12, 15))
'''

TEST_TAIL = '''

if __name__ == "__main__":
    unittest.main()
'''


def student_test(phase):
    if phase == "P1":
        body = TEST_HEAD.format(label="P1 ", cls="LibraryP1Test", days=14, due_day=15)
    else:
        body = TEST_HEAD.format(label="P2（C2 改訂後）", cls="LibraryP2Test", days=21, due_day=22) + TEST_P2_EXTRA
    return body.rstrip("\n") + "\n" + TEST_TAIL


# ------------------------------------------------------------------ 依頼1: 再生データ
REPLAY_NOTE = ("保存済みの生成物の再生。API クレジットの枯渇（決定 D1）のため、製品は生成を再生だけで行う。"
               "Claude API は呼んでいない。コードは参照実装をそのまま写したもので、学生テストは教材担当が書いた。"
               "デモの合成コース専用で、実際の開講では使わない。")


def replay_doc(replay_id, match, phase, ref_rel, spec_ref):
    code = ba.read_text(ref_rel)
    test = student_test(phase)
    return {
        "schema": "n1.replay/v1",
        "replay_id": replay_id,
        "match": match,
        "note": REPLAY_NOTE,
        "files": {"library_submission.py": code},
        "x_test_files": {"test_library_submission.py": test},
        "x_phase": phase,
        "x_saved_artifact": {
            "is_saved_artifact": True,
            "claude_api_called": False,
            "generator": "none（教材担当が固定した保存済みの生成物）",
            "fixed_in_key": KEY_V3,
            "demo_only": True,
        },
        "x_source": {
            "files": {"library_submission.py": {"kind": "reference_implementation_verbatim", "path": ref_rel,
                                                "sha256": file_sha(ref_rel), "x_hash_basis": "file_bytes"}},
            "x_test_files": {"test_library_submission.py": {"kind": "authored_by_l0",
                                                            "sha256": hashlib.sha256(test.encode("utf-8")).hexdigest(),
                                                            "x_hash_basis": "file_bytes",
                                                            "test_ids_from": spec_ref}},
        },
    }


def build_replays(spec1_sha, spec_p2_sha, spec_p2_rel):
    docs = {
        "generation/replay/default.json": replay_doc(
            "replay-default-p1", {"default": True}, "P1", "reference/p1/library_submission.py",
            "fixtures/dev/spec-1.json#trace"),
        "generation/replay/dev1-p1.json": replay_doc(
            "replay-dev1-p1", {"spec_sha": spec1_sha}, "P1", "reference/p1/library_submission.py",
            "fixtures/dev/spec-1.json#trace"),
        "generation/replay/demo-c2-p2.json": replay_doc(
            "replay-demo-c2-p2", {"spec_sha": spec_p2_sha}, "P2", "reference/c2/library_submission.py",
            spec_p2_rel + "#trace"),
    }
    for rel, doc in docs.items():
        write_json(rel, doc)
    defaults = [d for d in docs.values() if d["match"].get("default")]
    assert len(defaults) == 1
    shas = [d["match"]["spec_sha"] for d in docs.values() if "spec_sha" in d["match"]]
    assert len(shas) == len(set(shas))
    return docs


def main():
    build_v2.main()  # 固定済みの K-2026.12.22-1・-2 が1バイトも変わらずに再現できることの検査
    templates = build_templates_v3()
    spec1_sha, spec_p2_sha, spec_p2_rel = build_demo_spec()
    replays = build_replays(spec1_sha, spec_p2_sha, spec_p2_rel)
    print("ok: key=%s templates_v3=%d replays=%d spec1=%s spec_c2_p2=%s" % (
        KEY_V3, len(templates), len(replays), spec1_sha[:12], spec_p2_sha[:12]))
    for tid, doc in templates.items():
        print("  %s slot_order=%s" % (tid, doc["slot_order"]["order"]))


if __name__ == "__main__":
    main()
