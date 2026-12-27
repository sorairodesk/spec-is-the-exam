"""YES/NO のペアを作り、学生版を採用するか参照ペアへ切り替えるかを決める（設計 §5.1）。

検証の順は「原版の契約 → AST 位置特定 → 変異後の検証」。最初に失敗した段が理由になる。

| 段 | 失敗したとき |
|---|---|
| 原版の YES・NO 入力が期待値どおりに完走しないか、ケースの時間・メモリ上限を超える | `p2_contract_fail` |
| 対象位置が一意に決まらない | `ast_unmatched` |
| 変異版の公開 API・YES の差・NO の一致・witness のどれかが成立しない | `witness_fail` |

worker の `infra_error`、2 つの Run のイメージ・上限の食い違い、参照ペアの失敗は理由にせず、
`PreparationPending`（準備保留）にする。

P2-6 の分類（§5.1 の追記、interfaces §9.19。12/23 22:00 の利用者の決定）。

- 原版の YES・NO 入力が case_timeout・case_memory で終わったら `p2_contract_fail`。時間切れは、
  実行器（`run_cases`）が行う 1 回の再実行のあとの結果で見る。L4 では再実行しない。
- 原版の case_output_limit・malformed・missing と、変異後の検証（原版の witness を含む）が完走しない
  場合は `UndecidedPolicy` を送出する（準備保留）。
- 原版に確かな不合格が 1 件でもあれば `p2_contract_fail`。確かな不合格がなく、決められない分類が
  1 件でも混ざれば `UndecidedPolicy`。

学生コードはホストで import も exec もしない。実行は runner（既定は L2 の `n1.runner.run_cases`）が
隔離 worker で行う。
"""
from __future__ import annotations

import hashlib
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

from n1.contracts import CaseResult, RunResult

from . import transforms as T
from .template import MutationTemplate, Reader

Runner = Callable[..., RunResult]
# 原版の YES・NO 入力でこの結果なら p2_contract_fail（P2-6）。case_output_limit は含めない
ORIGINAL_FAIL_LIMITS = ("case_timeout", "case_memory")


class PreparationPending(Exception):
    """準備保留（worker 障害・比較できない Run・参照ペアの失敗）。fallback_reason にはしない。"""

    def __init__(self, reason: str, detail: Any = None):
        super().__init__("%s: %s" % (reason, detail))
        self.reason = reason
        self.detail = detail


class UndecidedPolicy(Exception):
    """分類を決めない結果（P2-6）や並び順の未定義。仮置きせず、呼び出し側が準備保留にする。"""

    def __init__(self, reason: str, detail: Any = None):
        super().__init__("%s: %s" % (reason, detail))
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class QuizProblem:
    kind: Literal["YES", "NO"]          # staff のみ
    case_id: str                        # staff のみ（"-YES"/"-NO" を含む）
    script: dict
    key: dict                           # problem_key の形（staff のみ）


@dataclass(frozen=True)
class QuizPair:
    template_id: str
    ac_id: str
    source: Literal["student_revision", "reference"]
    fallback_reason: str | None         # 学生版は None、参照ペアは必須
    file: str
    qualname: str
    lineno: int
    before_line: str
    after_line: str
    original_sha256: str
    mutant_sha256: str
    yes: QuizProblem
    no: QuizProblem
    original_run_id: str
    mutant_run_id: str
    image_digest: str
    limits_id: str
    decisions: tuple = field(default=())   # 参照へ切り替えたときの各候補の FallbackDecision

    def problem(self, kind: str) -> QuizProblem:
        return self.yes if kind == "YES" else self.no


@dataclass(frozen=True)
class FallbackDecision:
    template_id: str
    fallback_reason: Literal["p2_contract_fail", "ast_unmatched", "witness_fail"]
    detail: tuple
    original_run_id: str | None
    mutant_run_id: str | None


# ---------------------------------------------------------------- 実行

def _default_runner() -> Runner:
    from n1.runner import run_cases
    return run_cases


def _run_meta(run_id: str):
    from n1.runner import RunMeta
    return RunMeta(run_id)


def _run_both(runner: Runner, jobs: list[tuple[str, dict[str, bytes]]], scripts: list[dict],
              limits_id: str) -> dict[str, RunResult]:
    """Run を並行に動かす。片方の例外でもう片方の後始末を妨げない。"""
    box: dict[str, Any] = {}

    def one(run_id, files):
        try:
            box[run_id] = runner(code_files=files, case_scripts=scripts, limits_id=limits_id,
                                 run_meta=_run_meta(run_id))
        except BaseException as exc:  # noqa: BLE001
            box[run_id] = exc

    threads = [threading.Thread(target=one, args=job) for job in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for run_id, _ in jobs:
        if isinstance(box.get(run_id), BaseException):
            raise box[run_id]
    return box


def _check_run(res: RunResult, label: str) -> None:
    if res.status != "ok":
        raise PreparationPending("worker_infra_error", "%s: %s" % (label, res.infra_reason))


def _verdict(res: RunResult, asset, version: str):
    """(verdict, outcome, diff)。Run に無いケースは ('invalid', 'missing', ...)。"""
    from n1.runner import compare
    by_id: dict[str, CaseResult] = {c.case_id: c for c in res.cases}
    cr = by_id.get(asset.case_id)
    if cr is None:
        return "invalid", "missing", [{"reason": "not_in_run"}]
    v = compare(asset.expected(version), cr, script=asset.script)
    return v.verdict, cr.outcome, v.diff


def _definite_fail(v) -> bool:
    verdict, outcome, _ = v
    return verdict == "fail" and outcome == "completed"


def _undecided(v) -> bool:
    verdict, outcome, _ = v
    return verdict != "pass" and not _definite_fail(v)


# ---------------------------------------------------------------- 1 候補の判定

def _scripts(template: MutationTemplate) -> list[dict]:
    return [template.cases[r].script for r in ("yes", "no", "witness")]


def _pair(template: MutationTemplate, mut: T.Mutation, source: str, reason: str | None,
          orig: RunResult, mutant: RunResult) -> QuizPair:
    return QuizPair(
        template_id=template.template_id, ac_id=template.ac_id, source=source, fallback_reason=reason,
        file=mut.match.path, qualname=mut.match.qualname, lineno=mut.match.lineno,
        before_line=mut.before_line, after_line=mut.after_line,
        original_sha256=hashlib.sha256(mut.original).hexdigest(),
        mutant_sha256=hashlib.sha256(mut.mutant).hexdigest(),
        yes=QuizProblem("YES", template.cases["yes"].case_id, template.cases["yes"].script, template.key("YES")),
        no=QuizProblem("NO", template.cases["no"].case_id, template.cases["no"].script, template.key("NO")),
        original_run_id=orig.run_id, mutant_run_id=mutant.run_id,
        image_digest=orig.image_digest, limits_id=orig.limits_id,
    )


def _new_prefix() -> str:
    return "mut-" + uuid.uuid4().hex[:16]


def build_quiz_pair(p2_code_files: dict[str, bytes], template: MutationTemplate, *, runner: Runner | None = None,
                    limits_id: str | None = None, run_prefix: str | None = None) -> QuizPair | FallbackDecision:
    """学生の P2 コードで 1 テンプレートのペアを作る。採用なら QuizPair、切替なら FallbackDecision。

    runner は `n1.runner.run_cases` と同じ呼び方（code_files・case_scripts・limits_id・run_meta）。
    §9.6 の `contract_run(purpose='mutation')` が入ったらそこにつなぐ。
    """
    runner = runner or _default_runner()
    if limits_id is None:
        from n1.runner import limits
        limits_id = limits.CURRENT
    prefix = "%s-%s" % (run_prefix or _new_prefix(), template.template_id)
    orig_id, mut_id = prefix + "-orig", prefix + "-mut"
    scripts = _scripts(template)

    try:
        made = T.mutate_files(template.transform, p2_code_files)
        transform_error = None
    except T.TransformError as exc:
        made, transform_error = None, str(exc)

    jobs = [(orig_id, p2_code_files)]
    if made is not None:
        jobs.append((mut_id, made[1]))
    runs = _run_both(runner, jobs, scripts, limits_id)
    orig, mutant = runs[orig_id], runs.get(mut_id)
    # 実行した Run に infra_error があれば、契約の判定より先に準備保留にする（interfaces §9.20）
    _check_run(orig, "original")
    if mutant is not None:
        _check_run(mutant, "mutant")

    # 1. 原版の契約（YES・NO 入力）
    contract = {r: _verdict(orig, template.cases[r], "original") for r in ("yes", "no")}
    failed = [r for r, v in contract.items() if _definite_fail(v)]
    pending = [(r, v[1]) for r, v in contract.items() if _undecided(v)]
    if not failed and pending:
        if any(outcome not in ORIGINAL_FAIL_LIMITS for _, outcome in pending):
            raise UndecidedPolicy("original_not_completed", {"template_id": template.template_id, "cases": pending})
        failed = [r for r, _ in pending]
    if failed:
        return FallbackDecision(template.template_id, "p2_contract_fail",
                                tuple((r, contract[r][2]) for r in failed), orig_id, None)

    # 2. AST 位置特定
    if made is None and transform_error is None:
        found = T.locate(template.transform, p2_code_files)
        return FallbackDecision(template.template_id, "ast_unmatched",
                                (("matches", len(found.matches)), ("unparsable", found.unparsable)), orig_id, None)
    if made is None:
        return FallbackDecision(template.template_id, "witness_fail", (("public_api", transform_error),),
                                orig_id, None)

    # 3. 変異後の検証
    if orig.image_digest != mutant.image_digest or orig.limits_id != mutant.limits_id:
        raise PreparationPending("runs_not_comparable", {"image": (orig.image_digest, mutant.image_digest),
                                                          "limits": (orig.limits_id, mutant.limits_id)})
    checks = {
        "witness_original": _verdict(orig, template.cases["witness"], "original"),
        "yes_mutant": _verdict(mutant, template.cases["yes"], "mutant"),
        "no_mutant": _verdict(mutant, template.cases["no"], "mutant"),
        "witness_mutant": _verdict(mutant, template.cases["witness"], "mutant"),
    }
    failed = [k for k, v in checks.items() if _definite_fail(v)]
    if failed:
        return FallbackDecision(template.template_id, "witness_fail",
                                tuple((k, checks[k][2]) for k in failed), orig_id, mut_id)
    pending = [(k, v[1]) for k, v in checks.items() if _undecided(v)]
    if pending:
        raise UndecidedPolicy("mutant_not_completed", {"template_id": template.template_id, "cases": pending})
    return _pair(template, made[0], "student_revision", None, orig, mutant)


# ---------------------------------------------------------------- 参照ペアと候補の選択

def build_reference_pair(template: MutationTemplate, read: Reader, reason: str, *, runner: Runner | None = None,
                         limits_id: str | None = None, run_prefix: str | None = None,
                         decisions: tuple = ()) -> QuizPair:
    """承認済みの参照実装で同じテンプレートのペアを作る。成立しなければ準備保留（問題と成績を保留）。"""
    rp = template.reference_pair
    base = read(str(rp["base_reference"]))
    if base is None or hashlib.sha256(base).hexdigest() != rp["base_sha256"]:
        raise PreparationPending("reference_pair_failed", "参照実装が読めないか sha256 が違う")
    files = {"library_submission.py": base}
    try:
        result = build_quiz_pair(files, template, runner=runner, limits_id=limits_id,
                                 run_prefix=(run_prefix or _new_prefix()) + "-ref")
    except UndecidedPolicy as exc:
        # 参照実装が完走しないのは学生の扱いの問題ではない。問題と成績を保留する
        raise PreparationPending("reference_pair_failed", {"template_id": template.template_id,
                                                           "undecided": exc.detail}) from exc
    if isinstance(result, FallbackDecision):
        raise PreparationPending("reference_pair_failed", {"template_id": template.template_id,
                                                           "reason": result.fallback_reason,
                                                           "detail": result.detail})
    if result.mutant_sha256 != rp["mutant_sha256"]:
        raise PreparationPending("reference_pair_failed", "参照の変異版の sha256 が違う")
    return QuizPair(**{**result.__dict__, "source": "reference", "fallback_reason": reason,
                       "decisions": tuple(decisions)})


def choose_quiz_pair(p2_code_files: dict[str, bytes], candidates: list[MutationTemplate], read: Reader, *,
                     runner: Runner | None = None, limits_id: str | None = None,
                     run_prefix: str | None = None) -> QuizPair:
    """事前順の候補を順に試し、最初に採用できたペアを返す。

    どれも採用できなければ、先頭候補の最初に失敗した段の理由で、先頭候補の参照ペアを返す。
    候補が無いときは参照ペアも作れないので準備保留にする。
    """
    if not candidates:
        raise PreparationPending("no_template", "出題候補のテンプレートがない（ast_unmatched 相当）")
    prefix = run_prefix or _new_prefix()
    decisions: list[FallbackDecision] = []
    for t in candidates:
        result = build_quiz_pair(p2_code_files, t, runner=runner, limits_id=limits_id, run_prefix=prefix)
        if isinstance(result, QuizPair):
            return result
        decisions.append(result)
    first = decisions[0]
    return build_reference_pair(candidates[0], read, first.fallback_reason, runner=runner, limits_id=limits_id,
                                run_prefix=prefix, decisions=tuple(decisions))
