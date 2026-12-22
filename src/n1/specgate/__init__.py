"""L3 仕様ゲート（interfaces.md §7）と、UI・HTTP から呼ぶ service 関数。"""

from .assets import AssetError, Assets, load as load_assets
from .gate import GATE_LABEL, format_rate, run_gate
from .trace_matrix import MATRIX_SCHEMA, STATUSES, Cell, Matrix, load_ledger, matrix, render_traceability
from .service import freeze, generate, latest_spec, save_spec
from .spec import FIELD_NAMES, SpecDoc, parse

__all__ = [
    "AssetError", "Assets", "load_assets", "GATE_LABEL", "format_rate", "run_gate",
    "FIELD_NAMES", "SpecDoc", "parse", "save_spec", "latest_spec", "freeze", "generate",
    "MATRIX_SCHEMA", "STATUSES", "Cell", "Matrix", "load_ledger", "matrix", "render_traceability",
]
