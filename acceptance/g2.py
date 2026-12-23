"""G2：固定した期待値57件（ゲート規則42、クイズ12、適格性3）との完全一致を調べる。

例:
  python3 acceptance/g2.py --candidate <40桁> --mode trial --out /tmp/x/g2.json --report /tmp/x/g2.md

fail・skip・未実行が1つでもあれば FAIL（設計 §8）。
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from collections import Counter
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as c  # noqa: E402

FIRST_FIXED = "dd250d73a7a84b8a0a4ddd775e3a6f2dfbb52100"
FIXED = "97bfbabc5d2a6eb9e5cd44d4cbfc8cf411cfd788"
KEY_VERSION = "K-2026.12.22-2"
INDEX = "expected/g2/index.v2.json"
BREAKDOWN = {"gate_rule": 42, "quiz_item": 12, "eligibility_change_set": 3}


def expected_ids() -> list[str]:
    """設計 §8 の内訳から作る ID。索引から作らないので、索引の欠けも見つかる。"""
    return ([f"G2-F{n:02d}-dev{k}" for n in range(1, 15) for k in (1, 2, 3)]
            + [f"G2-Q{q}-quiz{k}" for q in range(1, 5) for k in (1, 2, 3)]
            + [f"G2-ELIG-{card}" for card in ("C1", "C2", "C6")])


class G2:
    def __init__(self, src: Path, index: dict):
        self.mat = src / "materials"
        self.src = src
        self.entries = {e["case_id"]: e for e in index["cases"]}
        self.gate_cache: dict = {}
        self.exam = None

    def rj(self, rel: str):
        return json.loads((self.mat / rel).read_text("utf-8"))

    def unchanged(self, k: c.Checks, rel: str) -> None:
        """fixture と template も、期待値を固定した commit のままかを確かめる。"""
        blob = c.git(self.src, "rev-parse", f"{FIXED}:materials/{rel}").strip()
        k.eq(f"{rel} が固定 commit と同じ", blob, c.git(self.src, "hash-object", str(self.mat / rel)).strip())

    def load(self, case_id: str, k: c.Checks) -> dict:
        e = self.entries[case_id]
        doc = self.rj(e["path"])
        k.eq("期待値のハッシュ", e["sha256"], c.canonical_sha(doc))
        k.eq("期待値の鍵の版", e["answer_key_version"], doc["answer_key_version"])
        k.eq("種別", e["kind"], doc["kind"])
        return doc

    def gate_rule(self, doc: dict, k: c.Checks) -> None:
        from n1.specgate import parse, run_gate
        spec = self.rj(doc["fixture_path"])
        k.eq("仕様のハッシュ", doc["fixture_spec_sha"], c.canonical_sha(spec))
        key = (doc["fixture_path"], doc["phase"], doc["ruleset_version"], doc["dictionary_version"])
        if key not in self.gate_cache:
            self.gate_cache[key] = run_gate(parse(spec), phase=doc["phase"], ruleset_version=doc["ruleset_version"],
                                            dictionary_version=doc["dictionary_version"])
        hit = [r for r in self.gate_cache[key]["rules"] if r["rule_id"] == doc["rule_id"]]
        if k.eq("規則の結果の数", 1, len(hit)):
            for f in doc["compare"]:
                k.eq(f, doc["expected"][f], hit[0].get(f))

    def quiz_item(self, doc: dict, k: c.Checks) -> None:
        from n1.grading import score
        from n1.mutation import directory_reader, load_template, score_q123
        self.unchanged(k, doc["fixture_path"])
        self.unchanged(k, doc["template_ref"])
        fx = self.rj(doc["fixture_path"])
        t = load_template(self.rj(doc["template_ref"]), directory_reader(self.mat))
        k.eq("出題の順", doc["order"], fx["order"])
        k.eq("問の種類", ["NO", "YES"], sorted(doc["problems"]))
        mocks = {p["kind"]: p["mock_answer"] for p in fx["problems"]}
        q = doc["item"].lower()
        for kind, p in sorted(doc["problems"].items()):
            mock = mocks[kind]
            k.eq(f"{kind} 模擬回答", p["mock_answer"], mock[q])
            want = c.frac(p["expected_points"])
            if q != "q4":
                k.eq(f"{kind} 鍵", p["key"], t.key(kind)[q])
                k.eq(f"{kind} 点", str(want), str(Fraction(score_q123(t.key(kind), mock)[q])))
                continue
            k.eq(f"{kind} 人手点の合計", str(want), str(sum(c.frac(v) for v in p["human_fixed_points"].values())))
            k.eq(f"{kind} 点", str(want), str(Fraction(score.q4_points_named(kind, p["human_fixed_points"]))))
            k.eq(f"{kind} 点（2観点）", str(want), str(Fraction(score.q4_points(*mock["q4_points"]))))
            k.eq(f"{kind} 未採点", p["machine_expected"] == "pending",
                 isinstance(score.q4_points("pending", "pending"), score.Pending))

    def eligibility_change_set(self, doc: dict, k: c.Checks) -> None:
        from n1.change import eligibility
        from n1.change.materials import ExamMaterials, MaterialsResolver
        from n1.core import manifest
        if self.exam is None:
            m9 = {"algorithm": "python-random.Random.sample", "python_version": "3.12", "min_k": 2,
                  "rate": {"num": 1, "den": 20}, "order": "attempt_id_asc", "later_batch_rule": "acceptance"}
            runner = {"image_digest": "acceptance", "limits_id": "acceptance", "scorer_commit": "acceptance"}
            man = manifest.build_from_assets(self.rj("MANIFEST-ASSETS.json"), m9=m9, runner=runner)
            self.exam = ExamMaterials(man, MaterialsResolver())
        got = eligibility.eligibility_case(doc["card"], self.exam.cards(), self.exam.ledger(), self.exam.templates())
        for f in sorted(set(doc) | set(got)):
            k.eq(f, doc.get(f), got.get(f))


def preconditions(res: c.Result, src: Path, candidate: str, index: dict) -> None:
    k = res.pre
    k.eq("固定 commit からの materials/expected/ の差分", [], c.fixed_diff(src, FIXED, candidate, "materials/expected"))
    first = c.fixed_diff(src, FIRST_FIXED, FIXED, "materials/expected")
    k.eq("最初の固定から訂正版まで（追加だけ）", [], [d for d in first if not d.startswith("A\t")])
    k.eq("訂正版で足したファイル数", 13, len(first))
    k.eq("索引の鍵の版", KEY_VERSION, index["answer_key_version"])
    k.eq("索引の件数", 57, len(index["cases"]))
    k.eq("索引の内訳", BREAKDOWN, dict(Counter(e["kind"] for e in index["cases"])))
    k.eq("索引の ID", sorted(expected_ids()), sorted(e["case_id"] for e in index["cases"]))
    old = json.loads((src / "materials" / index["x_supersedes"]["path"]).read_text("utf-8"))
    k.eq("訂正前の索引のハッシュ", index["x_supersedes"]["sha256"], c.canonical_sha(old))
    fixed_index = json.loads(c.git(src, "show", f"{FIXED}:materials/{INDEX}"))
    k.eq("索引のハッシュ（固定 commit の版と同じ）", c.canonical_sha(fixed_index), c.canonical_sha(index))


def main() -> int:
    p = argparse.ArgumentParser(description="G2：正解鍵との57件の照合")
    c.add_common_args(p)
    p.add_argument("--data", type=Path, default=Path("/tmp/n1-l7-acceptance/g2-data"))
    args = p.parse_args()
    c.check_outputs(args)
    meta = c.pin_candidate(args.src, args.candidate)
    index = json.loads((args.src / "materials" / INDEX).read_text("utf-8"))
    meta |= {"fixed_commit": FIXED, "answer_key_version": KEY_VERSION, "index": INDEX,
             "index_sha256": c.canonical_sha(index), "image": "使わない（podman を起動しない）"}
    c.use_product(args.src, args.data)
    res = c.Result("G2", args.mode, meta, expected_ids())
    preconditions(res, args.src, args.candidate, index)
    g = G2(args.src, index)
    for case_id in expected_ids():
        k = c.Checks()
        if case_id not in g.entries:
            continue  # finish() が未実行として数える
        try:
            doc = g.load(case_id, k)
            getattr(g, doc["kind"])(doc, k)
        except Exception:  # 1件の例外で残りを止めない。その件は FAIL
            k.true("例外なし", False, traceback.format_exc()[-1500:])
        res.row(case_id, k.status(), kind=g.entries[case_id]["kind"], checks=len(k.items), failed=k.failed)
    doc = res.finish({"runs": 0, "case_timeout": 0, "infra_error": 0})  # podman を起動しない
    kinds = []
    for kind, n in BREAKDOWN.items():
        got = Counter(r["status"] for r in doc["rows"] if r.get("kind") == kind)
        kinds.append([kind, n, got[c.PASS], got[c.FAIL], got[c.SKIP], n - sum(got.values())])
    body = ["## 種別ごとの件数", "", *c.table(["種別", "予定", "PASS", "FAIL", "skip", "未実行"], kinds), "",
            "## 全件", "", *c.table(["ID", "結果", "照合の数", "不一致"], [
                [r["id"], r["status"], r.get("checks", 0), r.get("failed") or "なし"] for r in doc["rows"]])]
    return c.write(doc, args, body)


if __name__ == "__main__":
    raise SystemExit(main())
