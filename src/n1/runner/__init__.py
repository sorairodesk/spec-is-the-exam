"""L2 隔離実行。公開 API は interfaces.md §7 の L2。

結果の型（StepObservation、CaseResult、RunResult）は n1.contracts のものを使う。RunMeta と CaseVerdict は
n1.contracts に無いので、ここから出す。
"""
from . import fake, limits, service, suite, supervisor
from .compare import CaseVerdict, classify, compare
from .fake import FakeRunner
from .service import (RunRecord, RunScore, contract_run, contract_scores, get_run, latest_run, mutation_runner,
                      run_score)
from .supervisor import RunMeta, run_cases

__all__ = [
    "run_cases", "compare", "classify", "limits", "suite", "supervisor", "service", "fake",
    "RunMeta", "CaseVerdict", "RunRecord", "RunScore", "contract_run", "contract_scores", "get_run", "latest_run",
    "mutation_runner", "run_score", "FakeRunner",
]
