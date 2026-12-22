"""変異のテスト用の部品。偽の runner は学生コードを実行せず、コードの sha256 で版を見分けて
テンプレートの期待値どおりの観測を返す（L2 の偽 runner `n1.runner.fake` が入るまでの代わり）。"""

from __future__ import annotations

import hashlib
import json

from n1.contracts import CaseResult, RunResult, StepObservation
from n1.mutation import directory_reader, load_template

from l4_helpers import MATERIALS

READ = directory_reader(MATERIALS)
TEMPLATE_IDS = ("MUT-C2-A2-01", "MUT-C1-A3-01", "MUT-C6-A4-01", "MUT-SH-A1-01", "MUT-SH-A5-01", "MUT-SH-A7-01")


def template_doc(tid: str, version: str = "v3") -> dict:
    """出題に使う版は v3（K-2026.12.22-3。v2 に slot_order を足したもの）。"""
    path = MATERIALS / "mutation" / "templates" / ("%s.%s.json" % (tid, version))
    return json.loads(path.read_text(encoding="utf-8"))


def template(tid: str, version: str = "v3"):
    return load_template(template_doc(tid, version), READ)


def reference_files(version: str) -> dict[str, bytes]:
    # 参照実装は学生コードとして扱うので、バイト列で読むだけ
    return {"library_submission.py": (MATERIALS / "reference" / version / "library_submission.py").read_bytes()}


def _resolve(v, names):
    if isinstance(v, str) and v.startswith("$new:"):
        return names.setdefault(v[5:], "loan-%s" % v[5:])
    if isinstance(v, str) and v.startswith("$") and "." in v:
        return names.setdefault(v[1:].split(".", 1)[0], "loan-%s" % v[1:].split(".", 1)[0])
    if isinstance(v, dict):
        return {k: _resolve(x, names) for k, x in v.items()}
    if isinstance(v, list):
        return [_resolve(x, names) for x in v]
    return v


def observe(steps: list) -> tuple[StepObservation, ...]:
    names: dict = {}
    out = []
    for i, s in enumerate(steps):
        if s["kind"] == "raise":
            out.append(StepObservation(i, "raise", None, s["exception"]))
        elif s["kind"] == "state":
            out.append(StepObservation(i, "state", None, None))
        else:
            out.append(StepObservation(i, "return", _resolve(s["value"], names), None))
    return tuple(out)


class FakeRunner:
    """versions: sha256(library_submission.py) -> "original" | "mutant"。

    overrides: (version, case_id) -> "fail" | CaseOutcome 名 | "absent"。status: version -> "infra_error"。
    """

    def __init__(self, tmpl, versions: dict[str, str], *, overrides=None, status=None, digest=None):
        self.tmpl = tmpl
        self.versions = versions
        self.overrides = overrides or {}
        self.status = status or {}
        self.digest = digest or {}
        self.calls: list[dict] = []

    def __call__(self, *, code_files, case_scripts, limits_id, run_meta):
        sha = hashlib.sha256(code_files["library_submission.py"]).hexdigest()
        version = self.versions.get(sha, "unknown")
        self.calls.append({"run_id": run_meta.run_id, "version": version,
                           "case_ids": [s["case_id"] for s in case_scripts]})
        by_id = {c.case_id: c for c in self.tmpl.cases.values()}
        cases = []
        for script in case_scripts:
            asset = by_id[script["case_id"]]
            ov = self.overrides.get((version, asset.case_id))
            if ov == "absent":
                continue
            steps = asset.mutant_steps if version.startswith("mutant") else asset.original_steps
            if version == "unknown":
                steps = []
            obs = observe(steps)
            outcome = "completed"
            if ov == "fail":
                obs = obs[:-1] + (StepObservation(len(obs) - 1, "raise", None, "OtherException:Boom"),)
            elif ov is not None:
                outcome, obs = ov, ()
            cases.append(CaseResult(asset.case_id, "n", outcome, obs, None, None, 1))
        st = self.status.get(version, "ok")
        return RunResult(run_meta.run_id, "n1.run/v1", st, "boom" if st != "ok" else None,
                         self.digest.get(version, "sha256:test"), limits_id, tuple(cases), "t0", "t1", "log")
