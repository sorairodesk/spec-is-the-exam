"""L0 の台本・期待値で Run を採点する（監督側だけ）。P2-4 の前倒し：F2P/P2P の隔離実行。

- 台本（materials/cases/<suite>/<case_id>.case.json）だけを worker に渡す。期待値
  （materials/expected/cases/<suite>/<case_id>.expected.json。索引の項目に "expected" があれば、その場所）は
  このモジュールが読み、compare で照合する。
- 元版と変更版は別の Run にする（設計 §3.2）。run_pair は 2 つの Run を並行に動かし、イメージ digest と
  limits_id が同じであることを確かめる。違えば比較できないので、分類を出さない。
- 学生コードはここでは import も exec もしない。code_files のバイト列を run_cases へ渡すだけ。
"""
from __future__ import annotations

import json
import threading
from typing import Mapping
from dataclasses import dataclass
from pathlib import Path

from n1.contracts import RunResult

from .compare import CaseVerdict, classify, compare
from .supervisor import REPO_ROOT, RunMeta, run_cases

MATERIALS = REPO_ROOT / "materials"
INDEX = MATERIALS / "cases" / "index.v3.json"


@dataclass(frozen=True)
class SuiteCase:
    case_id: str
    purpose: str
    card: str | None
    script: dict
    expected: dict


def load_index(index_path: Path = INDEX) -> dict:
    return json.loads(Path(index_path).read_text(encoding="utf-8"))


def expected_ref(entry: Mapping, suite: str, case_id: str) -> str:
    """期待値の場所（materials からの相対パス）。索引の "expected" は materials の中に限る。違えば ValueError。"""
    if "expected" not in entry:
        return "expected/cases/%s/%s.expected.json" % (suite, case_id)
    ref = entry["expected"]
    if not isinstance(ref, str) or "\\" in ref or "\0" in ref or any(p in ("", ".", "..") for p in ref.split("/")):
        raise ValueError("index expected path must be inside materials: %r" % (ref,))
    return ref


def load_suite(suite: str, *, materials: Path = MATERIALS, index_path: Path = INDEX) -> list[SuiteCase]:
    """索引の順に台本と期待値を読む。索引と台本の case_id・purpose が食い違えば ValueError。"""
    out = []
    for e in load_index(index_path)["suites"][suite]:
        cid = e["case_id"]
        script = json.loads((materials / "cases" / suite / ("%s.case.json" % cid)).read_text(encoding="utf-8"))
        path = (materials / expected_ref(e, suite, cid)).resolve()
        if materials.resolve() not in path.parents:
            raise ValueError("index expected path must be inside materials: %s" % cid)
        expected = json.loads(path.read_text(encoding="utf-8"))
        if script.get("case_id") != cid or expected.get("case_id") != cid or script.get("purpose") != e["purpose"]:
            raise ValueError("index and case files disagree: %s" % cid)
        out.append(SuiteCase(cid, e["purpose"], e.get("card"), script, expected))
    return out


def scripts_of(cases: list[SuiteCase]) -> list[dict]:
    """worker に渡す台本だけを取り出す（期待値は渡さない）。"""
    return [c.script for c in cases]


def score(result: RunResult, cases: list[SuiteCase]) -> dict[str, CaseVerdict]:
    """Run の結果を期待値と照合する。Run に無いケースは invalid（欠測は未判定、設計 §5）。"""
    by_id = {c.case_id: c for c in result.cases}
    out = {}
    for sc in cases:
        cr = by_id.get(sc.case_id)
        if cr is None:
            out[sc.case_id] = CaseVerdict(sc.case_id, "invalid", [{"reason": "not_in_run"}])
        else:
            out[sc.case_id] = compare(sc.expected, cr, script=sc.script)
    return out


def run_suite(*, code_files: dict[str, bytes], cases: list[SuiteCase], limits_id: str,
              run_meta: RunMeta, retry_timeouts: bool = True) -> tuple[RunResult, dict[str, CaseVerdict]]:
    """retry_timeouts は run_cases に渡す（False は検収用）。"""
    res = run_cases(code_files=code_files, case_scripts=scripts_of(cases), limits_id=limits_id, run_meta=run_meta,
                    retry_timeouts=retry_timeouts)
    return res, score(res, cases)


@dataclass(frozen=True)
class PairResult:
    before: RunResult
    after: RunResult
    before_verdicts: dict
    after_verdicts: dict
    comparable: bool          # 2 つの Run が同じイメージ・上限で、どちらも status=ok
    problems: tuple
    classes: dict             # case_id -> classify の結果。comparable でなければすべて "undetermined"


def run_pair(*, before_files: dict[str, bytes], after_files: dict[str, bytes], cases: list[SuiteCase],
             limits_id: str, run_id_prefix: str, retry_timeouts: bool = True) -> PairResult:
    """元版（before）と変更版（after）を別の Run で並行に動かし、F2P/P2P を分類する。"""
    box: dict = {}

    def one(tag, files):
        try:
            box[tag] = run_suite(code_files=files, cases=cases, limits_id=limits_id,
                                 run_meta=RunMeta("%s-%s" % (run_id_prefix, tag)),
                                 retry_timeouts=retry_timeouts)
        except BaseException as e:  # noqa: BLE001 片方の例外でもう片方の後始末を妨げない
            box[tag] = e

    threads = [threading.Thread(target=one, args=(t, f)) for t, f in (("before", before_files),
                                                                      ("after", after_files))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for tag in ("before", "after"):
        if isinstance(box.get(tag), BaseException):
            raise box[tag]
    (r1, v1), (r2, v2) = box["before"], box["after"]
    problems = []
    if r1.image_digest != r2.image_digest:
        problems.append("image_digest differs")
    if r1.limits_id != r2.limits_id:
        problems.append("limits_id differs")
    for tag, r in (("before", r1), ("after", r2)):
        if r.status != "ok":
            problems.append("%s run %s: %s" % (tag, r.status, r.infra_reason))
    comparable = not problems
    classes = {}
    for sc in cases:
        if comparable:
            classes[sc.case_id] = classify(v1[sc.case_id], v2[sc.case_id], sc.purpose)
        else:
            classes[sc.case_id] = "undetermined"
    return PairResult(r1, r2, v1, v2, comparable, tuple(problems), classes)
