"""デモの答えの「主張の確かめ」を、保存済みの結果（replay データ）として materials/grading/claim-checks/ に作る。

入力は、デモの P1 の提出と同じコード（materials/reference/p1/library_submission.py を code/ の下に置いたもの）と、
materials/fixtures/demo/claims/ の合成の答え。結果が無いものだけ、定額プランのログインの claude CLI（モデル opus、道具なし）で
1回ずつ作る。AI の返事は手で直さず、そのまま output に入れる。API キーと従量課金は使わない。

使い方:
  python3 materials/tools/build_claim_checks.py           # 無いものだけ AI で作る
  python3 materials/tools/build_claim_checks.py --check   # AI を呼ばず、ファイルと入力の一致と verify を確かめる
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent / "src"))

from n1.grading import claims_base as base  # noqa: E402

OUT = ROOT / "grading" / "claim-checks"
DEMO = ROOT / "fixtures" / "demo" / "claims"
CODE = {"code/library_submission.py": ROOT / "reference" / "p1" / "library_submission.py"}
MODEL = "opus"
TIMEOUT_SECONDS = 240


def design_intent_text(decision: dict) -> str:
    """rubric v2 の design_intent_body の規則（written.design_intent_text と同じ）。"""
    parts = [decision[k].replace("\r\n", "\n").replace("\r", "\n").strip()
             for k in ("reason", "rejected_alternative", "cost")]
    return "\n".join(parts)


def demo_inputs() -> dict[str, dict]:
    files = {path: src.read_text(encoding="utf-8") for path, src in CODE.items()}
    stack = (DEMO / "stack-rationale.txt").read_text(encoding="utf-8").strip()  # 提出時にサーバーも strip する
    decision = json.loads((DEMO / "decision.json").read_text(encoding="utf-8"))["decision"]
    answers = {"stack_rationale": stack, "design_intent": design_intent_text(decision)}
    return {item: base.build_input(item, base.QUESTIONS[item], answers[item], files) for item in answers}


def run_claude(check_input: dict) -> tuple[dict, str]:
    """定額ログインの claude CLI を道具なしで1回呼ぶ。(structured_output, モデル名) を返す。"""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "CLAUDE"))}
    with tempfile.TemporaryDirectory() as empty:
        proc = subprocess.run(
            [os.path.expanduser("~/.local/bin/claude"), "-p", "--model", MODEL, "--tools", "", "--safe-mode",
             "--strict-mcp-config", "--no-session-persistence", "--system-prompt", base.SYSTEM_PROMPT,
             "--json-schema", json.dumps(base.OUTPUT_JSON_SCHEMA), "--output-format", "json"],
            input=base.prompt_text(check_input), text=True, capture_output=True, cwd=empty, env=env,
            timeout=TIMEOUT_SECONDS)
    data = json.loads(proc.stdout)
    if proc.returncode != 0 or data.get("is_error") or not isinstance(data.get("structured_output"), dict):
        raise SystemExit(f"AI の呼び出しに失敗: rc={proc.returncode} subtype={data.get('subtype')}")
    return data["structured_output"], next(iter(data["modelUsage"]))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="AI を呼ばず、保存済みの結果を確かめる")
    args = parser.parse_args()
    inputs = demo_inputs()
    prompt_sha = hashlib.sha256(base.SYSTEM_PROMPT.encode("utf-8")).hexdigest()
    bad = 0
    for item_id, check_input in inputs.items():
        base.ensure_size(check_input)
        sha = base.input_sha256(check_input)
        path = OUT / f"{sha}.json"
        if not path.exists():
            if args.check:
                print(f"NG  {item_id}: 保存済みの結果がない（{sha}）")
                bad += 1
                continue
            output, model = run_claude(check_input)
            saved = {"schema": base.SCHEMA, "item_id": item_id, "input_sha256": sha, "model": model,
                     "generated_at_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                     "prompt_sha256": prompt_sha, "output": output}
            OUT.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(saved, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"作った {path.name} ({item_id}, {model})")
        saved = json.loads(path.read_text(encoding="utf-8"))
        ok = (saved.get("schema") == base.SCHEMA and saved.get("item_id") == item_id
              and saved.get("input_sha256") == sha and saved.get("prompt_sha256") == prompt_sha)
        try:
            claims = base.verify(saved["output"], check_input)
        except base.ClaimCheckError as exc:
            print(f"NG  {item_id}: verify が通らない（{exc}）")
            bad += 1
            continue
        print(("OK  " if ok else "NG  ") + f"{item_id}: {sha[:12]} " + ", ".join(c["verdict"] for c in claims))
        bad += 0 if ok else 1
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
