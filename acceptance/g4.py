"""G4：設計 §5.1 の5行を隔離 worker（podman）で動かし、予定と実測を別の列で出す。

例:
  python3 acceptance/g4.py --candidate <40桁> --image-digest sha256:<64桁> --mode trial \
      --out /tmp/n1-l7-x/g4.json --report /tmp/n1-l7-x/g4.md

タイムアウト・skip・未出力は FAIL。固定した期待値は読むだけで、実測から書き換える経路はない。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as c  # noqa: E402

FIXED = "97bfbabc5d2a6eb9e5cd44d4cbfc8cf411cfd788"
G4_JSON = "expected/g4/g4.json"

# 設計 v1.2.1 §5.1 の表から写した値。期待値ファイルの写し間違いを見つけるために二重に持つ。
DESIGN = {
    "G4-1": ("MUT-C2-A2-01", "A2", ["2026-12-22"], ["2026-12-15"], 1),
    "G4-2": ("MUT-C1-A3-01", "A3", [100], [0], 0),
    "G4-3": ("MUT-C6-A4-01", "A4", ["ZeroPeriod", 0], ["success", 1], 1),
    "G4-4": ("MUT-SH-A5-01", "A5", ["B01", "B02"], ["B02", "B01"], 1),
    "G4-5": ("MUT-SH-A1-01", "A1", ["AlreadyLoaned"], ["success"], 0),
}


def project(steps: list[dict], p: dict) -> list:
    """Q2 の射影を、製品とは別に実装したもの。"""
    def outcome(s):
        return s["exception"] if s["kind"] == "raise" else "success"

    if p["kind"] == "value":
        return [steps[p["step"]]["value"]]
    if p["kind"] == "field":
        return [steps[p["step"]]["value"][p["field"]]]
    if p["kind"] == "copy_ids":
        return [x["copy_id"] for x in steps[p["step"]]["value"]]
    if p["kind"] == "outcome":
        return [outcome(steps[p["step"]])]
    if p["kind"] == "outcome_count":
        return [outcome(steps[p["outcome_step"]]), len(steps[p["count_step"]]["value"])]
    raise ValueError(f"知らない射影: {p['kind']}")


def same_script(sent: list[dict], case_id: str, fixed: dict) -> bool:
    """worker に渡した台本のうち、行の ID を持つものが1件だけあり、固定 commit の台本と同じか。"""
    mine = [s for s in sent if s.get("case_id") == case_id]
    return len(mine) == 1 and c.canonical_bytes(mine[0]) == c.canonical_bytes(fixed)


def troubles(rows: list[dict]) -> dict:
    runs = [x for r in rows for x in r.get("runs", [])]
    return {"runs": len(runs), "case_timeout": sum(x["case_timeout"] for x in runs),
            "infra_error": sum(x["status"] == "infra_error" for x in runs)}


def run_row(mat: Path, row: dict, prefix: str, image: str, k: c.Checks, out: dict) -> None:
    """実測は out に書く。途中で例外が出ても、それまでの Run の記録を失わない。"""
    from n1.mutation import QuizPair, build_quiz_pair, directory_reader, load_template, score_q123
    from n1.runner import run_cases

    def rj(rel):
        return json.loads((mat / rel).read_text("utf-8"))

    ref = row["original_version_ref"]
    code = (mat / ref["path"]).read_bytes()
    k.eq("元版のハッシュ", ref["sha256"], c.file_sha(mat / ref["path"]))
    ledger = {a["id"]: a for a in rj("ledger/teacher-ledger.json")["acceptance_criteria"]}
    k.true("AC が教員台帳にある", row["ac_id"] in ledger, ledger.get(row["ac_id"], {}).get("title", "ない"))
    expected_file = rj(row["expected_file"])
    k.eq("期待ファイルの元版の手順", row["original_expected_steps"], expected_file["steps"])
    k.eq("期待ファイルの変異版の手順", row["mutant_expected_steps"], expected_file["x_mutant_steps"])

    versions = [int(m[1]) for f in (mat / "mutation/templates").glob(f"{row['template_id']}.v*.json")
                if (m := re.fullmatch(r".*\.v(\d+)\.json", f.name))]
    template_path = f"mutation/templates/{row['template_id']}.v{max(versions)}.json"
    t = load_template(rj(template_path), directory_reader(mat))
    k.eq("テンプレートの AC", row["ac_id"], t.ac_id)

    fixed_script = json.loads(c.git(mat.parent, "show", f"{FIXED}:materials/{row['input_script']}"))
    k.eq("固定した台本の ID", row["input_script_id"], fixed_script["case_id"])
    seen: dict = {}
    sent: dict = {}

    def runner(**kw):
        run_id = kw["run_meta"].run_id
        sent[run_id] = json.loads(json.dumps(kw["case_scripts"]))  # 渡した時点の内容を残す
        record = {"run_id": run_id, "status": "例外", "infra_reason": None, "case_timeout": 0}
        out["runs"].append(record)
        # 時間切れを製品の再実行で直させず、初回の結果のまま照合する（interfaces §9.15）
        res = seen[run_id] = run_cases(**kw | {"retry_timeouts": False})
        record |= {"status": res.status, "infra_reason": getattr(res, "infra_reason", None),
                   "case_timeout": sum(x.outcome == "case_timeout" for x in res.cases)}
        return res

    begun = time.monotonic()
    pair = build_quiz_pair({"library_submission.py": code}, t, runner=runner, run_prefix=prefix)
    out |= {"template": template_path, "seconds": round(time.monotonic() - begun, 1)}
    if not k.true("変異の対が成立", isinstance(pair, QuizPair), repr(pair)[:300] if not isinstance(pair, QuizPair) else True):
        return
    k.eq("対の出どころ", "student_revision", pair.source)
    k.eq("実行した元版のハッシュ", ref["sha256"], pair.original_sha256)
    k.eq("変異版のハッシュ", row["mutant_sha256"], pair.mutant_sha256)
    for name, run_id, planned_steps, planned_q2 in (
            ("元版", pair.original_run_id, row["original_expected_steps"], row["q2_original"]),
            ("変異版", pair.mutant_run_id, row["mutant_expected_steps"], row["q2_mutant"])):
        res = seen[run_id]
        k.true(f"{name} 渡した台本が固定した input_script と同じ", same_script(sent[run_id], row["input_script_id"], fixed_script))
        k.eq(f"{name} Run の状態", "ok", res.status)
        k.eq(f"{name} イメージ", image, "sha256:" + res.image_digest.removeprefix("sha256:"))
        cases = [x for x in res.cases if x.case_id == row["input_script_id"]]
        if not k.eq(f"{name} 出力の数", 1, len(cases)) or not k.eq(f"{name} 完了", "completed", cases[0].outcome):
            continue
        got = c.observed_steps(cases[0])
        k.eq(f"{name} 手順ごとの状態・戻り値・例外の型", [], c.step_diffs(planned_steps, got))
        q2 = project(got, row["q2_projection"])
        k.eq(f"{name} Q2 の値", planned_q2, q2)
        out[name] = {"run_id": run_id, "limits_id": res.limits_id, "planned_steps": planned_steps, "observed_steps": got,
                     "planned_q2": planned_q2, "observed_q2": q2}
    if "変異版" in out:
        k.eq("Q2 の鍵と変異版の実測", out["変異版"]["observed_q2"], t.key("YES")["q2"])
        points = score_q123(t.key("YES"), {"q1": "YES", "q2": row["student_answer"], "q3": None})["q2"]
        k.eq("Q2 の点", str(c.frac(row["q2_score"])), str(c.frac(points)))
        k.eq("Q2 の点（実測から独自に計算）", row["q2_score"], int(row["student_answer"] == out["変異版"]["observed_q2"]))
        out["q2_points"] = {"planned": row["q2_score"], "observed": str(points)}


def main() -> int:
    p = argparse.ArgumentParser(description="G4：5行の具体例を隔離 worker で照合する")
    c.add_common_args(p)
    p.add_argument("--image-digest", required=True, help="固定した worker イメージの ID（sha256:…）")
    p.add_argument("--data", type=Path, default=Path("/tmp/n1-l7-acceptance/g4-data"))
    args = p.parse_args()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", args.image_digest):
        raise c.Refuse("--image-digest は sha256: と64桁で渡す")
    c.check_outputs(args)
    meta = c.pin_candidate(args.src, args.candidate)
    os.environ["N1_WORKER_IMAGE"] = args.image_digest.removeprefix("sha256:")
    c.use_product(args.src, args.data)
    mat = args.src / "materials"
    g4 = json.loads((mat / G4_JSON).read_text("utf-8"))
    prefix = "l7g4-" + time.strftime("%m%d%H%M%S")
    meta |= {"fixed_commit": FIXED, "answer_key_version": g4["answer_key_version"], "image": args.image_digest,
             "g4_sha256": c.canonical_sha(g4), "run_prefix": prefix}
    res = c.Result("G4", args.mode, meta, list(DESIGN))
    res.pre.eq("固定 commit からの materials/expected/ の差分", [],
               c.fixed_diff(args.src, FIXED, args.candidate, "materials/expected"))
    res.pre.eq("行の ID", list(DESIGN), [r["g4_id"] for r in g4["rows"]])
    res.pre.eq("イメージが手元にある", args.image_digest, c.image_id(args.image_digest.removeprefix("sha256:")))
    for row in g4["rows"]:
        k, out = c.Checks(), {"runs": []}
        try:
            k.eq("設計の表の値", list(DESIGN[row["g4_id"]]),
                 [row["template_id"], row["ac_id"], row["q2_original"], row["q2_mutant"], row["q2_score"]])
            run_row(mat, row, f"{prefix}-{row['row_no']}", args.image_digest, k, out)
        except Exception:  # タイムアウトなどもその行の FAIL にする
            k.true("例外なし", False, traceback.format_exc()[-1500:])
        res.row(row["g4_id"], k.status(), ac=row["ac_id"], template_id=row["template_id"],
                answer=row["student_answer"], original_sha256=row["original_version_ref"]["sha256"],
                mutant_sha256=row["mutant_sha256"], checks=k.items, failed=k.failed, **out)
    res.pre.eq("残ったコンテナ", [], c.containers(prefix))
    doc = res.finish(troubles(list(res.rows.values())))

    def pick(r, name, f):
        return (r.get(name) or {}).get(f, "未出力")

    body = ["## 予定と実測", "", *c.table(
        ["行", "AC", "元版 予定", "元版 実測", "変異版 予定", "変異版 実測", "模擬回答", "点 予定", "点 実測", "結果"], [
            [r["id"], r.get("ac"), pick(r, "元版", "planned_q2"), pick(r, "元版", "observed_q2"),
             pick(r, "変異版", "planned_q2"), pick(r, "変異版", "observed_q2"), r.get("answer"),
             pick(r, "q2_points", "planned"), pick(r, "q2_points", "observed"), r["status"]] for r in doc["rows"]]), "",
        "## Run ごとの時間切れと基盤の失敗", "", *c.table(["行", "Run", "状態", "infra の理由", "case_timeout"], [
            [r["id"], x["run_id"], x["status"], x["infra_reason"], x["case_timeout"]] for r in doc["rows"] for x in r.get("runs", [])]), "",
        "## 版", "", *c.table(["行", "元版", "変異版", "Run（元版）", "Run（変異版）", "秒"], [
            [r["id"], r.get("original_sha256"), r.get("mutant_sha256"), pick(r, "元版", "run_id"),
             pick(r, "変異版", "run_id"), r.get("seconds")] for r in doc["rows"]])]
    return c.write(doc, args, body)


if __name__ == "__main__":
    raise SystemExit(main())
