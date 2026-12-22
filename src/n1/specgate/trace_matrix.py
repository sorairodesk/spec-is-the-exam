"""M3 行列（設計 §2.1・§4、interfaces §7）と traceability.md の再生成。

基準は承認された仕様。学生の ID 対応宣言（spec.trace）、`library_submission.py` の AST にある公開シンボル、
テストの関数名（テスト ID）を突き合わせる。学生コードは ast.parse で読むだけで、import も実行もしない。

セルは5種類（色だけで区別しないよう、英語のラベルとアイコンを必ず付ける）。
- linked: R→A→実装→テストがすべて解決する。
- partial: 仕様にあるが、コードかテストがない。
- missing_requirement: 課題（L0 の台帳）にある要件が仕様にない。
- unspecified_implementation: 仕様の裏付けがない公開関数が実装にある。内部ヘルパー（同じモジュールから
  呼ばれる関数）、クラス、定数は「機能」とみなさない。import した名前は、提出したほかのファイルに定義が
  あるときだけ、定義のあるファイルまでたどって公開シンボルに数える（interfaces §9.8。標準ライブラリなどは数えない）。

複数ファイルの提出では、いちばん浅い所の library_submission.py を入口にする。テストは test_files の全部
（サブフォルダも含む）から探す。
- unknown: 対応が取れない（宣言した R・AC が仕様にない、シンボルの形が読めない、コードを解析できない等）。

赤＋・赤−は改訂差分の±とは別物で、AI 作者の推定も使わない。reason は人と機械に同じ文を返す。
"""

from __future__ import annotations

import ast
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from .spec import SpecDoc

MATRIX_SCHEMA = "n1.matrix/v1"
MATRIX_LABEL = "M3 traceability matrix (AST only; student code is not executed)"
SUBMISSION_FILE = "library_submission.py"
SUBMISSION_MODULE = "library_submission"
DEFAULT_LEDGER_PATH = Path(__file__).resolve().parents[3] / "materials" / "ledger" / "teacher-ledger.json"

STATUSES = ("linked", "partial", "missing_requirement", "unspecified_implementation", "unknown")
PRESENTATION = {
    "linked": {"label": "Linked", "icon": "=", "color": "green"},
    "partial": {"label": "Partial", "icon": "~", "color": "yellow"},
    "missing_requirement": {"label": "Missing requirement", "icon": "-", "color": "red"},
    "unspecified_implementation": {"label": "Unspecified implementation", "icon": "+", "color": "red"},
    "unknown": {"label": "Unknown", "icon": "?", "color": "gray"},
}


# ---------------------------------------------------------------- 台帳

def load_ledger(path: Path | str | None = None) -> dict:
    """L0 の R/AC/操作 ID 台帳を読む（書き換えない）。"""
    with open(path or DEFAULT_LEDGER_PATH, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or not isinstance(data.get("requirements"), list):
        raise ValueError("台帳に requirements がない")
    return data


def _ledger_requirement_ids(ledger: dict) -> list[str]:
    return [r["id"] for r in ledger.get("requirements", []) if isinstance(r, dict) and isinstance(r.get("id"), str)]


def _ledger_operations(ledger: dict) -> dict[str, str]:
    """操作 ID → 公開の呼び出し名（OP-due → due_date）。"""
    out = {}
    for op in ledger.get("operations", []):
        if isinstance(op, dict) and isinstance(op.get("id"), str) and isinstance(op.get("call"), str):
            out[op["id"]] = op["call"]
    return out


# ---------------------------------------------------------------- 結果の形

@dataclass(frozen=True)
class Cell:
    key: str
    status: str
    reason_code: str
    reason: str
    requirement: str | None = None
    ac: str | None = None
    symbol: str | None = None
    test_id: str | None = None
    evidence: tuple = ()

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "status": self.status,
            **PRESENTATION[self.status],
            "reason_code": self.reason_code,
            "reason": self.reason,
            "requirement": self.requirement,
            "ac": self.ac,
            "symbol": self.symbol,
            "test_id": self.test_id,
            "evidence": [dict(e) for e in self.evidence],
        }


@dataclass(frozen=True)
class Matrix:
    spec_sha: str
    cells: tuple
    sources: dict = field(default_factory=dict)

    def summary(self) -> dict:
        counts = {s: 0 for s in STATUSES}
        for c in self.cells:
            counts[c.status] += 1
        return counts

    def to_dict(self) -> dict:
        return {
            "schema": MATRIX_SCHEMA,
            "label": MATRIX_LABEL,
            "spec_sha": self.spec_sha,
            "statuses": [{"status": s, **PRESENTATION[s]} for s in STATUSES],
            "summary": self.summary(),
            "cells": [c.to_dict() for c in self.cells],
            "sources": self.sources,
        }


# ---------------------------------------------------------------- コードの解析（AST だけ）

@dataclass(frozen=True)
class _Symbol:
    name: str
    kind: str  # function / class / method / assign
    file: str
    start_line: int
    end_line: int

    def evidence(self) -> dict:
        return {"kind": "code", "file": self.file, "symbol": self.name,
                "start_line": self.start_line, "end_line": self.end_line}


def _top_statements(body: Iterable[ast.stmt]) -> Iterable[ast.stmt]:
    """モジュール直下の文。if・try・with の中に置いた定義も直下として数える。"""
    for node in body:
        yield node
        if isinstance(node, ast.If):
            yield from _top_statements(node.body)
            yield from _top_statements(node.orelse)
        elif isinstance(node, ast.Try):
            for part in (node.body, node.orelse, node.finalbody):
                yield from _top_statements(part)
            for handler in node.handlers:
                yield from _top_statements(handler.body)
        elif isinstance(node, ast.With):
            yield from _top_statements(node.body)


def _loaded_names(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}


@dataclass
class _Code:
    status: str  # parsed / absent / unparsed / ambiguous
    file: str | None = None
    error: str | None = None
    symbols: dict = field(default_factory=dict)  # 名前 → _Symbol（関数・クラス・代入・Class.method）
    functions: list = field(default_factory=list)  # 公開のトップレベル関数（行順）
    used_inside: set = field(default_factory=set)  # 同じモジュールの別の場所から参照される名前
    unparsed_imports: dict = field(default_factory=dict)  # import した名前 → 解析できなかった定義先のファイル

    def source(self) -> dict:
        return {"file": self.file, "status": self.status, "error": self.error}


_DEF_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_IMPORT_DEPTH = 16  # re-export をたどる段数の上限（循環 import でも止まる）


def _depth(path: str) -> int:
    return path.count("/")


def _find_entry(code_files: dict) -> tuple[str | None, _Code | None]:
    """採点の入口の library_submission.py。いちばん浅い所に1つだけあればそれを使う。"""
    paths = sorted(p for p in code_files if p.rsplit("/", 1)[-1] == SUBMISSION_FILE)
    if not paths:
        return None, _Code(status="absent", error=f"{SUBMISSION_FILE} がない")
    top = min(_depth(p) for p in paths)
    shallowest = [p for p in paths if _depth(p) == top]
    if len(shallowest) > 1:
        return None, _Code(status="ambiguous", file=shallowest[0],
                           error=f"{SUBMISSION_FILE} が複数ある: {', '.join(shallowest)}")
    return shallowest[0], None


class _Modules:
    """提出したファイルの間の `from X import name` を、定義のあるファイルまでたどる（AST だけ）。

    モジュール名は library_submission.py のあるフォルダを起点に、`a.b` → `a/b.py` か `a/b/__init__.py`。
    起点にないモジュール（標準ライブラリなど）はたどらない。
    """

    def __init__(self, code_files: dict, entry: str):
        self.files = code_files
        self.root = entry.rsplit("/", 1)[0] + "/" if "/" in entry else ""
        self._trees: dict[str, ast.Module | None] = {}

    def tree(self, path: str) -> ast.Module | None:
        if path not in self._trees:
            text = self.files[path]
            if isinstance(text, bytes):
                text = text.decode("utf-8", "replace")
            try:
                self._trees[path] = ast.parse(text, filename=path)
            except (SyntaxError, ValueError):
                self._trees[path] = None
        return self._trees[path]

    def _path_for(self, dotted: str) -> str | None:
        if not dotted or not all(p.isidentifier() for p in dotted.split(".")):
            return None
        base = self.root + dotted.replace(".", "/")
        for cand in (base + ".py", base + "/__init__.py"):
            if cand in self.files:
                return cand
        return None

    def target(self, path: str, node: ast.ImportFrom) -> str | None:
        """path のファイルにある from-import が指すファイル。"""
        if node.level == 0:
            return self._path_for(node.module or "")
        rel = path[len(self.root):] if path.startswith(self.root) else path
        package = rel.split("/")[:-1]  # __init__.py ならそのフォルダ、ほかは親のフォルダ
        up = node.level - 1
        if up > len(package):
            return None
        parts = package[: len(package) - up] + (node.module.split(".") if node.module else [])
        return self._path_for(".".join(parts))

    def find(self, path: str, name: str, depth: int = 0) -> tuple[str, ast.AST] | None | str:
        """path で name に束縛される定義（ファイル, 節点）。解析できないファイルに当たったら、そのパス（str）。"""
        if depth > _IMPORT_DEPTH:
            return None
        tree = self.tree(path)
        if tree is None:
            return path
        for node in _top_statements(tree.body):
            if isinstance(node, _DEF_TYPES) and node.name == name:
                return path, node
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name == "*" or (alias.asname or alias.name) == name:
                        target = self.target(path, node)
                        if target is None:
                            continue
                        found = self.find(target, alias.name if alias.name != "*" else name, depth + 1)
                        if found is not None:
                            return found
        return None


def _add_definition(code: _Code, exported: str, file: str, node: ast.AST) -> None:
    """公開名 exported で、file にある定義 node を記録する（クラスはメソッドも）。"""
    kind = "class" if isinstance(node, ast.ClassDef) else "function"
    sym = _Symbol(exported, kind, file, node.lineno, node.end_lineno or node.lineno)
    code.symbols.setdefault(exported, sym)
    if kind == "function":
        code.functions.append(sym)
        return
    for item in node.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and not item.name.startswith("_"):
            qual = f"{exported}.{item.name}"
            code.symbols.setdefault(qual, _Symbol(qual, "method", file, item.lineno, item.end_lineno or item.lineno))


def _add_imports(code: _Code, modules: _Modules, path: str, node: ast.ImportFrom) -> None:
    """library_submission.py の from-import のうち、提出したファイルに定義のあるものを公開シンボルにする。"""
    target = modules.target(path, node)
    if target is None:
        return
    _add_names(code, modules, target, node.names)


def _add_star_module(code: _Code, modules: _Modules, target: str) -> None:
    """`from <target のモジュール> import *` と同じ扱いにする。"""
    _add_names(code, modules, target, [ast.alias(name="*")])


def _module_aliases(modules: _Modules, path: str, tree: ast.Module) -> dict[str, str]:
    """入口のファイルで、提出したモジュールを指す名前 → そのファイル。
    `from pkg import mod [as m]`・`import pkg.mod as m` の形（`import pkg.mod` は pkg に束縛されるので数えない）。"""
    out: dict[str, str] = {}
    for node in _top_statements(tree.body):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "*":
                    continue
                sub = _sub_module(modules, path, node, alias.name)
                if sub is not None:
                    out[alias.asname or alias.name] = sub
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    sub = modules._path_for(alias.name)  # noqa: SLF001
                    if sub is not None:
                        out[alias.asname] = sub
    return out


def _sub_module(modules: _Modules, path: str, node: ast.ImportFrom, name: str) -> str | None:
    """`from X import name` の name が、X の下のモジュール（name.py か name/__init__.py）を指すときのファイル。"""
    probe = ast.ImportFrom(module=f"{node.module}.{name}" if node.module else name, names=[], level=node.level)
    return modules.target(path, probe)


def _updates_globals_from(node: ast.stmt, aliases: dict[str, str]) -> list[str]:
    """`globals().update(...)` の引数に出てくるモジュール名の指すファイル（vars(m)・m.__dict__ など）。"""
    call = node.value if isinstance(node, ast.Expr) else None
    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "update"):
        return []
    owner = call.func.value
    if not (isinstance(owner, ast.Call) and isinstance(owner.func, ast.Name) and owner.func.id == "globals"):
        return []
    return [aliases[n] for n in sorted(_loaded_names(call)) if n in aliases]


def _add_names(code: _Code, modules: _Modules, target: str, names_: list) -> None:
    for alias in names_:
        if alias.name == "*":
            tree = modules.tree(target)
            names = [n.name for n in _top_statements(tree.body) if isinstance(n, _DEF_TYPES)] if tree else []
        else:
            names = [alias.name]
        for name in names:
            exported = alias.asname or name
            if exported.startswith("_"):
                continue
            found = modules.find(target, name)
            if isinstance(found, str):
                code.unparsed_imports.setdefault(exported, found)
            elif found is not None and exported not in code.symbols:
                _add_definition(code, exported, *found)


def _scan_code(code_files: dict) -> _Code:
    path, problem = _find_entry(code_files)
    if problem is not None:
        return problem
    text = code_files[path]
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    try:
        tree = ast.parse(text, filename=path)
    except (SyntaxError, ValueError) as exc:
        line = getattr(exc, "lineno", None)
        return _Code(status="unparsed", file=path, error=f"構文を解析できない（{line} 行目）" if line else "構文を解析できない")

    code = _Code(status="parsed", file=path)
    modules = _Modules(code_files, path)
    aliases = _module_aliases(modules, path, tree)
    defs: list[tuple[str, ast.AST]] = []
    for node in _top_statements(tree.body):
        for module_file in _updates_globals_from(node, aliases):
            _add_star_module(code, modules, module_file)
        if isinstance(node, _DEF_TYPES):
            defs.append((node.name, node))
            if node.name.startswith("_"):
                continue
            _add_definition(code, node.name, path, node)
        elif isinstance(node, ast.ImportFrom):
            _add_imports(code, modules, path, node)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and not target.id.startswith("_"):
                    code.symbols.setdefault(
                        target.id, _Symbol(target.id, "assign", path, node.lineno, node.end_lineno or node.lineno))
            code.used_inside |= _loaded_names(node)
        elif not isinstance(node, (ast.If, ast.Try, ast.With, ast.Import, ast.ImportFrom)):
            code.used_inside |= _loaded_names(node)
        elif isinstance(node, ast.If):
            code.used_inside |= _loaded_names(node.test)

    # 内部ヘルパー：自分以外の定義の中から参照される名前
    for name, node in defs:
        code.used_inside |= _loaded_names(node) - {name}
    return code


# ---------------------------------------------------------------- テストの解析（AST だけ）

def _norm_test(name: str) -> str:
    n = name.strip().lower()
    for prefix in ("test_", "t_"):
        if n.startswith(prefix):
            n = n[len(prefix):]
    return n


@dataclass
class _Tests:
    files: list = field(default_factory=list)
    unparsed: list = field(default_factory=list)
    by_norm: dict = field(default_factory=dict)  # 正規化した ID → 根拠（最初の1件）

    def source(self) -> dict:
        return {"files": list(self.files), "unparsed": list(self.unparsed)}


def _scan_tests(test_files: dict) -> _Tests:
    tests = _Tests()
    for path in sorted(test_files):
        text = test_files[path]
        if isinstance(text, bytes):
            text = text.decode("utf-8", "replace")
        if not path.endswith(".py"):
            continue
        tests.files.append(path)
        try:
            tree = ast.parse(text, filename=path)
        except (SyntaxError, ValueError) as exc:
            line = getattr(exc, "lineno", None)
            tests.unparsed.append({"file": path, "error": f"構文を解析できない（{line} 行目）" if line else "構文を解析できない"})
            continue
        found: list[tuple[str, ast.AST]] = []
        for node in _top_statements(tree.body):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found.append((node.name, node))
            elif isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        found.append((f"{node.name}.{item.name}", item))
        for qual, node in found:
            short = qual.rsplit(".", 1)[-1]
            key = _norm_test(short)
            if not key or not (short.lower().startswith("test") or short.startswith("T_")):
                continue
            tests.by_norm.setdefault(key, {
                "kind": "test", "file": path, "name": qual,
                "start_line": node.lineno, "end_line": node.end_lineno or node.lineno,
            })
    return tests


# ---------------------------------------------------------------- 突合

def _str(value) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _spec_loc(spec_file: str, path: str, text: str | None = None) -> dict:
    return {"kind": "spec", "file": spec_file, "path": path, "start": 0, "end": len(text) if text else 0}


def _resolve_symbol(symbol: str, code: _Code) -> tuple[str, _Symbol | None]:
    """('ok'|'bad_form', シンボル)。シンボルは library_submission.<名前>[.<メソッド>]。"""
    parts = symbol.strip().split(".")
    if len(parts) < 2 or parts[0] != SUBMISSION_MODULE or not all(p.isidentifier() for p in parts[1:]) or len(parts) > 3:
        return "bad_form", None
    return "ok", code.symbols.get(".".join(parts[1:]))


def _spec_ops(spec: SpecDoc, op_ids: dict[str, str]) -> set[str]:
    """仕様のどこかで名前を挙げた公開操作（要件の ops、AC の op、入出力定義の op、trace のシンボル）。"""
    named: set[str] = set()
    for r in spec.data["requirements"]:
        for op in r.get("ops", []) or []:
            if isinstance(op, str):
                named.add(op_ids.get(op, op))
    for key in ("acceptance_criteria", "io_defs"):
        for item in spec.data[key]:
            op = item.get("op")
            if isinstance(op, str):
                named.add(op_ids.get(op, op))
    for t in spec.data["trace"]:
        sym = _str(t.get("symbol"))
        if sym and sym.startswith(SUBMISSION_MODULE + "."):
            named.add(sym.split(".")[1])
    return named


def matrix(spec: SpecDoc, code_files: dict, test_files: dict, ledger: dict, *, spec_file: str = "spec.json") -> Matrix:
    """M3 行列を作る。code_files・test_files はパス → 本文。学生コードは AST で読むだけ。

    セルの順序は決定的：trace の順 → trace のない AC → AC のない要件 → 台帳にあって仕様にない要件
    → 仕様の裏付けがない公開関数（行順）。
    """
    code = _scan_code(code_files or {})
    tests = _scan_tests(test_files or {})
    op_ids = _ledger_operations(ledger)

    reqs: dict[str, tuple[int, dict]] = {}
    for i, r in enumerate(spec.data["requirements"]):
        reqs.setdefault(r["id"], (i, r))
    acs: dict[str, tuple[int, dict]] = {}
    for i, a in enumerate(spec.data["acceptance_criteria"]):
        acs.setdefault(a["id"], (i, a))

    cells: list[Cell] = []
    traced_acs: set[str] = set()
    traced_symbols: set[str] = set()

    for i, t in enumerate(spec.data["trace"]):
        r_id, ac_id = _str(t.get("requirement")), _str(t.get("ac"))
        symbol, test_id = _str(t.get("symbol")), _str(t.get("test_id"))
        evidence = [_spec_loc(spec_file, f"trace[{i}]")]
        key = f"trace[{i}]"

        def unknown(code_: str, reason: str) -> Cell:
            return Cell(key, "unknown", code_, reason, r_id, ac_id, symbol, test_id, tuple(evidence))

        if r_id is None or r_id not in reqs:
            cells.append(unknown("requirement_not_declared",
                                 f"trace[{i}] の要件 {r_id or '（空）'} が仕様の要件にないので、対応が取れない"))
            continue
        evidence.append(_spec_loc(spec_file, f"requirements[{r_id}].text", reqs[r_id][1].get("text")))
        if ac_id is None or ac_id not in acs:
            cells.append(unknown("ac_not_declared",
                                 f"trace[{i}] の AC {ac_id or '（空）'} が仕様の受け入れ条件にないので、対応が取れない"))
            continue
        ac = acs[ac_id][1]
        evidence.append(_spec_loc(spec_file, f"acceptance_criteria[{ac_id}].text", ac.get("text")))
        if r_id not in (ac.get("requirements") or []):
            cells.append(unknown("ac_not_linked_to_requirement",
                                 f"{ac_id} は {r_id} を参照していないので、{r_id}→{ac_id} の対応が取れない"))
            continue
        traced_acs.add(ac_id)

        gaps: list[tuple[str, str]] = []
        unknowns: list[tuple[str, str]] = []
        # 実装
        if symbol is None:
            gaps.append(("symbol_not_declared", f"{ac_id} の実装シンボルが宣言されていない"))
        else:
            form, sym = _resolve_symbol(symbol, code)
            if form == "bad_form":
                unknowns.append(("symbol_not_resolvable",
                                 f"シンボル {symbol} は {SUBMISSION_MODULE}.<名前> の形ではないので、実装と突き合わせられない"))
            else:
                traced_symbols.add(symbol.split(".")[1])
                if code.status in ("unparsed", "ambiguous"):
                    unknowns.append((f"code_{code.status}", f"{code.error}ため、{symbol} を確かめられない"))
                elif code.status == "absent":
                    gaps.append(("code_absent", f"{SUBMISSION_FILE} がないので、{symbol} の実装がない"))
                elif sym is None and symbol.split(".")[1] in code.unparsed_imports:
                    unknowns.append(("code_unparsed",
                                     f"{code.unparsed_imports[symbol.split('.')[1]]} の構文を解析できないため、"
                                     f"{symbol} を確かめられない"))
                elif sym is None:
                    gaps.append(("symbol_not_found", f"{symbol} が {code.file} の公開シンボルにない"))
                else:
                    evidence.append(sym.evidence())
        # テスト
        if test_id is None:
            gaps.append(("test_not_declared", f"{ac_id} のテスト ID が宣言されていない"))
        else:
            hit = tests.by_norm.get(_norm_test(test_id))
            if hit is not None:
                evidence.append(dict(hit))
            elif tests.unparsed:
                unknowns.append(("tests_unparsed",
                                 f"解析できないテストのファイルがあるため、{test_id} の有無を確かめられない"))
            else:
                gaps.append(("test_not_found", f"テスト {test_id} がテストの関数にない"))

        if unknowns:
            code_, reason = unknowns[0]
            cells.append(unknown(code_, reason))
        elif gaps:
            cells.append(Cell(key, "partial", gaps[0][0], "。".join(g[1] for g in gaps),
                              r_id, ac_id, symbol, test_id, tuple(evidence)))
        else:
            cells.append(Cell(key, "linked", "linked",
                              f"{r_id}→{ac_id}→{symbol}→{test_id} がすべて解決する",
                              r_id, ac_id, symbol, test_id, tuple(evidence)))

    # trace のない AC
    for ac_id, (i, ac) in acs.items():
        if ac_id in traced_acs:
            continue
        refs = [r for r in (ac.get("requirements") or []) if isinstance(r, str)]
        r_id = refs[0] if refs else None
        evidence = (_spec_loc(spec_file, f"acceptance_criteria[{ac_id}].text", ac.get("text")),
                    _spec_loc(spec_file, "trace"))
        cells.append(Cell(f"acceptance_criteria[{ac_id}]", "partial", "trace_absent",
                          f"{ac_id} は仕様にあるが、対応する実装とテストの宣言（trace）がない",
                          r_id, ac_id, None, None, evidence))

    # AC のない要件
    referenced = {r for _, a in acs.values() for r in (a.get("requirements") or []) if isinstance(r, str)}
    for r_id, (i, r) in reqs.items():
        if r_id in referenced:
            continue
        cells.append(Cell(f"requirements[{r_id}]", "partial", "ac_absent",
                          f"{r_id} は仕様にあるが、これを参照する受け入れ条件がない",
                          r_id, None, None, None,
                          (_spec_loc(spec_file, f"requirements[{r_id}].text", r.get("text")),)))

    # 課題にあって仕様にない要件（台帳の題名は出さない）
    for r_id in _ledger_requirement_ids(ledger):
        if r_id in reqs:
            continue
        cells.append(Cell(f"missing[{r_id}]", "missing_requirement", "requirement_absent",
                          f"課題の要件 {r_id} が仕様の要件にない",
                          r_id, None, None, None, (_spec_loc(spec_file, "requirements"),)))

    # 仕様の裏付けがない公開関数
    if code.status == "parsed":
        calls = set(op_ids.values())
        named_ops = _spec_ops(spec, op_ids)
        for sym in code.functions:
            if sym.name in traced_symbols or sym.name in code.used_inside:
                continue
            if sym.name in calls:
                if sym.name in named_ops:
                    continue
                reason = f"公開操作 {sym.name} は実装にあるが、仕様の要件・AC・入出力・trace のどこにも出てこない"
                code_ = "operation_not_in_spec"
            else:
                reason = f"公開関数 {sym.name} は実装にあるが、仕様の trace から参照されず、同じモジュールからも呼ばれない"
                code_ = "public_function_not_in_spec"
            cells.append(Cell(f"code[{sym.name}]", "unspecified_implementation", code_, reason,
                              None, None, f"{SUBMISSION_MODULE}.{sym.name}", None,
                              (sym.evidence(), _spec_loc(spec_file, "trace"))))

    sources = {"spec": {"file": spec_file}, "code": code.source(), "tests": tests.source()}
    return Matrix(spec_sha=spec.spec_sha, cells=tuple(cells), sources=sources)


# ---------------------------------------------------------------- traceability.md

def _md(text) -> str:
    if text is None or text == "":
        return "—"
    s = str(text).replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ").strip()
    return s.replace("\\", "\\\\").replace("|", "\\|") or "—"


def _loc_text(e: dict) -> str:
    if e.get("kind") == "code":
        return f'{e["file"]}:{e["start_line"]}-{e["end_line"]}'
    if e.get("kind") == "test":
        return f'{e["file"]}:{e["start_line"]}-{e["end_line"]} {e["name"]}'
    return ""


def render_traceability(m: Matrix, *, attempt_id: str, phase: str, snapshot_id: str, git_commit: str,
                        decisions: Iterable[dict] = ()) -> str:
    """traceability.md（要件 ID→AC→実装／テスト ID→学生の判断→コミット SHA）。

    凍結した snapshot（Git の commit）と DB の判断ログから再生成する。同じ入力なら同じバイト列
    （判断は server_time_utc・decision_id の順、改行は LF、末尾は改行1つ）。
    """
    ds = sorted((dict(d) for d in decisions), key=lambda d: (str(d.get("server_time_utc") or ""),
                                                            str(d.get("decision_id") or "")))
    lines = [
        "# traceability.md",
        "",
        "凍結した版と判断ログから再生成した一覧。手で書き換えない。",
        "",
        f"- attempt: `{attempt_id}`",
        f"- phase: `{phase}`",
        f"- snapshot: `{snapshot_id}`",
        f"- commit: `{git_commit}`",
        f"- spec_sha: `{m.spec_sha}`",
        "",
        "## 対応",
        "",
        "| 状態 | 要件 | AC | 実装 | テスト | 判断 | コミット | 理由 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for c in m.cells:
        p = PRESENTATION[c.status]
        code_loc = next((_loc_text(e) for e in c.evidence if e.get("kind") == "code"), "")
        test_loc = next((_loc_text(e) for e in c.evidence if e.get("kind") == "test"), "")
        impl = c.symbol + (f" ({code_loc})" if code_loc else "") if c.symbol else ""
        test = (c.test_id or "") + (f" ({test_loc})" if test_loc else "")
        ids = {x for x in (c.requirement, c.ac) if x}
        refs = [d["decision_id"] for d in ds if ids & {r for r in d.get("requirement_refs") or [] if isinstance(r, str)}]
        lines.append("| " + " | ".join([
            _md(f'[{p["icon"]}] {p["label"]}'), _md(c.requirement), _md(c.ac), _md(impl), _md(test),
            _md(", ".join(refs)), _md(git_commit[:12]), _md(c.reason),
        ]) + " |")
    lines += ["", "## 判断", ""]
    if not ds:
        lines.append("記録された判断はない。")
    for d in ds:
        refs = ", ".join(r for r in d.get("requirement_refs") or [] if isinstance(r, str))
        lines += [
            f'### {_md(d.get("decision_id"))}（{_md(d.get("phase"))}、{_md(d.get("server_time_utc"))}）',
            "",
            f"- 対象: {_md(refs)}",
            f'- 理由: {_md(d.get("reason"))}',
            f'- 採らなかった案: {_md(d.get("rejected_alternative"))}',
            f'- 代償: {_md(d.get("cost"))}',
            "",
        ]
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines) + "\n"
