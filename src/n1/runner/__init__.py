"""L2 隔離実行。公開 API は interfaces.md §7 の L2。

結果の型（StepObservation、CaseResult、RunResult）は n1.contracts のものを使う。RunMeta と CaseVerdict は
n1.contracts に無いので、ここから出す。
"""
from . import limits, suite, supervisor
from .compare import CaseVerdict, classify, compare
from .supervisor import RunMeta, run_cases

__all__ = ["run_cases", "compare", "classify", "limits", "suite", "supervisor", "RunMeta", "CaseVerdict"]
