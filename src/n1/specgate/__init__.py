"""L3 仕様ゲート（interfaces.md §7）と、UI・HTTP から呼ぶ service 関数。"""

from .assets import AssetError, Assets, load as load_assets
from .gate import GATE_LABEL, format_rate, run_gate
from .trace_matrix import MATRIX_SCHEMA, STATUSES, Cell, Matrix, load_ledger, matrix, render_traceability
from .service import freeze, generate, latest_spec, save_spec
from .service import freeze_revised as freeze_p2  # UI 向けの形（-> Attempt）。HTTP 向けは service.freeze_p2
from .spec import FIELD_NAMES, SpecDoc, parse
from .p1trace import p1_trace
from .slides import slides_info, upload_slides

__all__ = [
    "AssetError", "Assets", "load_assets", "GATE_LABEL", "format_rate", "run_gate",
    "FIELD_NAMES", "SpecDoc", "parse", "save_spec", "latest_spec", "freeze", "freeze_p2", "generate",
    "MATRIX_SCHEMA", "STATUSES", "Cell", "Matrix", "load_ledger", "matrix", "render_traceability",
    "p1_trace", "slides_info", "upload_slides",
]
