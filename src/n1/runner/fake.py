"""隔離実行をしない偽の実行器（interfaces §9.6）。テストと podman の無い環境で使う。

学生コードを実行しない（ホストで import も exec もしない。podman も呼ばない）。各ケースの判定は
コンストラクタで決めた値を返すだけで、学生コードの良し悪しとは関係がない。記録する runs.result_json には
contract_run が必ず "runner": "fake" を入れる。画面はこれを見て、偽の実行であることを表示する（L6）。

使い方（他層のテスト）：

    from n1.runner import service
    from n1.runner.fake import FakeRunner

    # 1) 全件 pass、status=ok（既定）。runner に "fake" を渡しても同じ
    rec = service.contract_run(conn, attempt_id=a, snapshot_id=s, purpose="p1_contract", runner="fake")

    # 2) 判定を指定する。verdicts にないケースは default の判定
    runner = FakeRunner(default="pass", verdicts={"P1-BRW-01": "fail", "P1-RET-02": "invalid"})

    # 3) worker 全体の障害（infra_error）を起こす。次の呼び出しで作り直される
    runner = FakeRunner(status="infra_error")

    # 4) アプリ全体の既定を fake にする（Config.runner_mode="fake" の起動時に呼ぶ）
    service.configure("fake")

    # 5) 変異の Run（L4）。code_files が必須。run_cases と同じ呼び方の adapter もある
    rec = service.contract_run(conn, attempt_id=a, snapshot_id=p2, purpose="mutation", runner="fake",
                               code_files={"library_submission.py": mutant_bytes})
    run = service.mutation_runner(conn, attempt_id=a, snapshot_id=p2, runner=FakeRunner())

    # 6) 点の材料（L5）
    service.run_score(rec)                  # RunScore（採点対象・合格・前提の件数）
    service.contract_scores(conn, a)        # {"p1_contract": {"passed", "denominator"}, "f2p": ..., ...}

runner.calls に呼び出しごとの (run_id, ケース ID の一覧, コードのファイル名の一覧) を残す。
判定 "pass"・"fail" は outcome=completed、"invalid" は outcome=missing として記録する。

観測（steps）：判定が "pass" のケースは、L0 の期待値（materials/expected の steps）から作った観測を返す。
"$new:<名前>" は偽の貸出 ID（"fake-<番号>-<名前>"）に、"$<名前>.…" はその ID に置き換える。変異の Run で
RunMeta.code_role が "mutant" なら、期待値の x_mutant_steps（なければ steps）から作る。L4 の
build_quiz_pair はこの観測を期待値と照合するので、fake でも P2 の凍結から出題の準備まで進む。
変異版の Run は、渡されたコードがどのテンプレートの変異かを見ずに、全ケースで x_mutant_steps を返す。
"fail"・"invalid" のケースの観測は空のまま。
"""
from __future__ import annotations

from typing import Any

from n1.contracts import CaseResult, RunResult, StepObservation
from n1.core.db import utc_now

from .compare import CaseVerdict

FAKE_IMAGE_DIGEST = "fake"
VERDICTS = ("pass", "fail", "invalid")


def observed_steps(expected_steps: Any) -> tuple[StepObservation, ...]:
    """期待値の steps から、それに一致する観測を決定的に作る（compare の照合規則の裏返し）。"""
    if not isinstance(expected_steps, list):
        return ()
    names: dict[str, str] = {}

    def value(v):
        if isinstance(v, str) and v.startswith("$new:"):
            return names.setdefault(v[5:], "fake-%d-%s" % (len(names) + 1, v[5:]))
        if isinstance(v, str) and v.startswith("$") and "." in v:
            name = v[1:].split(".", 1)[0]
            return names.setdefault(name, "fake-%d-%s" % (len(names) + 1, name))
        if isinstance(v, dict):
            return {k: value(x) for k, x in v.items()}
        if isinstance(v, list):
            return [value(x) for x in v]
        return v

    out = []
    for i, s in enumerate(expected_steps):
        kind = s.get("kind") if isinstance(s, dict) else None
        if kind == "return":
            out.append(StepObservation(i, "return", value(s.get("value")), None))
        elif kind == "raise":
            out.append(StepObservation(i, "raise", None, s.get("exception")))
        else:
            out.append(StepObservation(i, "state", None, None))
    return tuple(out)


def _expected_steps(case, role: str | None):
    expected = getattr(case, "expected", None) or {}
    if role == "mutant" and isinstance(expected.get("x_mutant_steps"), list):
        return expected["x_mutant_steps"]
    return expected.get("steps")


class FakeRunner:
    name = "fake"

    def __init__(self, *, default: str = "pass", verdicts: dict[str, str] | None = None, status: str = "ok"):
        if default not in VERDICTS or any(v not in VERDICTS for v in (verdicts or {}).values()):
            raise ValueError("判定は %s のどれか" % (VERDICTS,))
        if status not in ("ok", "infra_error"):
            raise ValueError("status は ok か infra_error")
        self.default = default
        self.verdicts = dict(verdicts or {})
        self.status = status
        self.calls: list[tuple[str, list[str], list[str]]] = []

    def run(self, *, code_files, cases, limits_id, run_meta, contract, image_digest):
        now = utc_now()
        self.calls.append((run_meta.run_id, [c.case_id for c in cases], sorted(code_files)))
        if self.status == "infra_error":
            res = RunResult(run_meta.run_id, "n1.run/v1", "infra_error", "fake: infra_error", FAKE_IMAGE_DIGEST,
                            limits_id, (), now, now, "")
            return res, {c.case_id: CaseVerdict(c.case_id, "invalid", [{"reason": "not_in_run"}]) for c in cases}
        role = getattr(run_meta, "code_role", None)
        results, verdicts = [], {}
        for c in cases:
            v = self.verdicts.get(c.case_id, self.default)
            outcome = "missing" if v == "invalid" else "completed"
            steps = observed_steps(_expected_steps(c, role)) if v == "pass" else ()
            results.append(CaseResult(c.case_id, "fake", outcome, steps, None, None, 0))
            verdicts[c.case_id] = CaseVerdict(c.case_id, v, [{"reason": "fake"}] if v != "pass" else [])
        res = RunResult(run_meta.run_id, "n1.run/v1", "ok", None, FAKE_IMAGE_DIGEST, limits_id, tuple(results),
                        now, now, "")
        return res, verdicts
