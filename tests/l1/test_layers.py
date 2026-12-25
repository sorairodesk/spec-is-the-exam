"""部品（src/n1/ の直下のパッケージ）どうしの依存の向きを、ast で調べて確かめる。

層の順（上が呼ぶ側。上から下へだけ依存する）:
  api > web > grading > specgate > mutation > generation > change > runner > booking > core > contracts

数える import:
- 関数の中の import、`if TYPE_CHECKING:` の中の import も、トップレベルと同じく依存として数える
  （関数の中に隠した import が循環の抜け道になっていたため。型だけの依存も部品の知識に違いはない）。
- `importlib.import_module("n1.x...")` と `_optional_module("n1.x...")` の文字列の引数も import として数える。
- 同じ部品の中の import は見ない。`n1.contracts` など部品の入口以外は、部品名（2つ目の要素）だけで判定する。
"""

import ast
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "n1"

# 部品ごとに、import してよい部品。ここにない向きは違反。
ALLOWED: dict[str, frozenset[str]] = {
    "contracts": frozenset(),
    "core": frozenset({"contracts"}),
    "booking": frozenset({"contracts", "core"}),
    "runner": frozenset({"contracts", "core"}),
    "change": frozenset({"contracts", "core"}),
    "generation": frozenset({"contracts", "core", "change"}),
    "mutation": frozenset({"contracts", "core", "change", "runner"}),
    "specgate": frozenset({"contracts", "core", "change", "generation", "mutation", "runner"}),
    "grading": frozenset({"contracts", "core", "change", "runner", "mutation", "specgate"}),
    "web": frozenset({"contracts", "booking", "change", "generation", "mutation", "specgate", "grading"}),
    "api": frozenset({"contracts", "core", "booking", "change", "generation", "mutation", "runner", "specgate",
                      "grading", "web"}),
}

# 表の向きに反するが、いまは残している import: (から, へ) -> 理由。
# 直したら、この一覧からも消す（使われない例外があるとテストが落ちる）。
EXCEPTIONS: dict[tuple[str, str], str] = {}

_DYNAMIC_CALLS = {"import_module", "_optional_module"}


def _package_parts(path: Path) -> list[str]:
    """そのファイルが属するパッケージの名前の要素（n1/a/b.py と n1/a/b/__init__.py の相対 import は n1.a）。"""
    return ["n1", *path.relative_to(SRC).parts[:-1]]


def _component(module: str) -> str | None:
    parts = module.split(".")
    return parts[1] if len(parts) >= 2 and parts[0] == "n1" else None


def _imports(path: Path) -> list[tuple[int, str]]:
    """(行, 絶対モジュール名) の一覧。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    pkg = _package_parts(path)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [(node.lineno, a.name) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg[: len(pkg) - (node.level - 1)]
                name = ".".join(base + ([node.module] if node.module else []))
            else:
                name = node.module or ""
            found.append((node.lineno, name))
            if name == "n1":  # `from n1 import change` は n1.change を読む
                found += [(node.lineno, f"n1.{a.name}") for a in node.names]
        elif isinstance(node, ast.Call):
            func = node.func
            fname = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if fname in _DYNAMIC_CALLS and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    found.append((node.lineno, arg.value))
    return found


def collect_edges() -> dict[tuple[str, str], list[str]]:
    """(から, へ) -> 'ファイル:行' の一覧（同じ部品の中は除く）。"""
    edges: dict[tuple[str, str], list[str]] = {}
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC)
        if len(rel.parts) < 2:
            continue
        src = rel.parts[0]
        for line, module in _imports(path):
            dst = _component(module)
            if dst is not None and dst != src:
                edges.setdefault((src, dst), []).append(f"{rel}:{line}")
    return edges


def _find_cycle(graph: dict[str, frozenset[str]]) -> list[str] | None:
    state: dict[str, int] = {}
    stack: list[str] = []

    def visit(node: str) -> list[str] | None:
        state[node] = 1
        stack.append(node)
        for nxt in sorted(graph.get(node, ())):
            if state.get(nxt) == 1:
                return stack[stack.index(nxt):] + [nxt]
            if nxt not in state and (cyc := visit(nxt)):
                return cyc
        stack.pop()
        state[node] = 2
        return None

    for n in sorted(graph):
        if n not in state and (cyc := visit(n)):
            return cyc
    return None


class ModuleLayerTest(unittest.TestCase):
    def test_every_component_is_in_the_table(self):
        actual = {p.name for p in SRC.iterdir() if p.is_dir() and (p / "__init__.py").exists()}
        self.assertEqual(actual, set(ALLOWED),
                         "src/n1 has a package that is not in ALLOWED (or the reverse). Add the new package "
                         "to the layer table in this test, in the layer where it belongs.")

    def test_allowed_table_has_no_cycle(self):
        cycle = _find_cycle(ALLOWED)
        self.assertIsNone(cycle, f"ALLOWED has a cycle: {' -> '.join(cycle or [])}. "
                                 "Layers must only point downward; split one side or merge the two.")

    def test_imports_follow_the_allowed_direction(self):
        problems = []
        for (src, dst), where in collect_edges().items():
            if dst in ALLOWED.get(src, frozenset()) or (src, dst) in EXCEPTIONS:
                continue
            problems.append(
                f"n1.{src} must not import n1.{dst} (at {', '.join(where[:3])}"
                f"{' ...' if len(where) > 3 else ''}). Dependencies go from upper layers to lower ones only. "
                f"Fix: if the code is a pure helper, move it down to a layer both sides may use; "
                f"if the lower layer needs to call upward, let it define a Protocol or callback and have the "
                f"upper layer pass the implementation in where they are wired together. "
                f"Only if it is truly impossible now, add ({src!r}, {dst!r}) to EXCEPTIONS with a reason.")
        self.assertEqual(problems, [], "\n" + "\n".join(problems))

    def test_exceptions_are_still_needed(self):
        edges = collect_edges()
        stale = [pair for pair in EXCEPTIONS if pair not in edges or pair[1] in ALLOWED.get(pair[0], frozenset())]
        self.assertEqual(stale, [],
                         f"EXCEPTIONS entries no longer needed: {stale}. Delete them from EXCEPTIONS in this test.")


if __name__ == "__main__":
    unittest.main()
