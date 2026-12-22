"""L2 隔離実行。公開 API は interfaces.md §7 の L2。"""
from . import limits
from .compare import classify, compare
from .supervisor import run_cases

__all__ = ["run_cases", "compare", "classify", "limits"]
