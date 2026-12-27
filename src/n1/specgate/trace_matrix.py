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
from dataclasses import dataclass, field, replace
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
    unknown_names: dict = field(default_factory=dict)  # 静的に束縛を決められない名前 → 理由
    uncertain: str | None = None  # 名前表に載らない名前が公開されているかもしれない理由
    unparsed_file: str | None = None  # uncertain の原因になった、解析できないファイル

    def source(self) -> dict:
        return {"file": self.file, "status": self.status, "error": self.error}


_DEF_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_MAX_STEPS = 20000  # 1回の解析で評価する文と名前の総数の上限。超えたら、それ以降は unknown にする。
# 分岐の名前表のコピー・統合などで走査する件数の上限。1件が軽いので _MAX_STEPS とは別に数える。
_MAX_SCAN = 300_000
_TRY_TYPES = (ast.Try, ast.TryStar) if hasattr(ast, "TryStar") else (ast.Try,)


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


@dataclass(frozen=True)
class _Bind:
    """名前表の1件。kind は def / assign / module / external / unparsed / unknown。
    external は提出に含まれないモジュール由来（標準ライブラリなど）、unknown は静的に決められない束縛。"""
    kind: str
    file: str | None = None
    node: ast.AST | None = None
    reason: str | None = None
    seq: int = 0
    origin: str | None = None  # typing・typing.TYPE_CHECKING を import した束縛の出どころ


def _same_target(a: _Bind | None, b: _Bind | None) -> bool:
    """どちらも束縛があり、同じものを指すか（出どころと順番は見ない）。"""
    return (a is not None and b is not None and a.kind == b.kind and a.file == b.file
            and a.node is b.node and a.reason == b.reason)


def _same_bind(a: _Bind | None, b: _Bind | None) -> bool:
    """出どころまで同じ束縛か。出どころが変わると条件の値が変わる。"""
    return _same_target(a, b) and a.origin == b.origin


class _NS:
    """1つのモジュールを文の順に評価した名前表（静的。実行はしない）。"""

    def __init__(self, path: str):
        self.path = path
        self.names: dict[str, _Bind] = {}
        self.all_list: list[str] | None = None  # 静的に決まる __all__
        self.all_dynamic = False  # __all__ を静的に決められない
        self.uncertain: str | None = None  # 名前表に載らない名前が公開されているかもしれない理由
        self.unparsed: str | None = None  # 構文を解析できなかったファイル
        # try・ループで起きた束縛の記録（内側ほど後ろ）。名前 → [最初の束縛, 途中で変わったか]
        self.journals: list[dict] = []
        self.loops: list[bool] = []  # 評価中のループごとの、break に到達したか


class _Modules:
    """提出したファイルの間の import を、文の順に解決する（AST だけ）。

    モジュール名は library_submission.py のあるフォルダを起点に、`a.b` → `a/b/__init__.py`（通常パッケージ）
    を先、`a/b.py` を後に探す（Python と同じ順）。起点にないモジュール（標準ライブラリなど）はたどらない。
    名前表はモジュールごとに1度だけ作る。作っている最中のモジュールへ戻る import（循環）は、
    その時点までの名前表を使う。評価する量の総数に上限がある。
    """

    def __init__(self, code_files: dict, entry: str):
        self.files = code_files
        self.root = entry.rsplit("/", 1)[0] + "/" if "/" in entry else ""
        self._trees: dict[str, ast.Module | None] = {}
        self._ns: dict[str, _NS] = {}
        self._seq = 0
        self._steps = 0
        self._scanned = 0
        self._exhausted = False
        self._stores: dict[ast.AST, tuple] = {}  # _stored_names の結果（ノードごとに1度だけ走査する）

    def tree(self, path: str) -> ast.Module | None:
        if path not in self._trees:
            text = self.files[path]
            if isinstance(text, bytes):
                text = text.decode("utf-8", "replace")
            try:
                self._trees[path] = ast.parse(text, filename=path)
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                self._trees[path] = None
        return self._trees[path]

    def _path_for(self, dotted: str) -> str | None:
        if not dotted or not all(p.isidentifier() for p in dotted.split(".")):
            return None
        base = self.root + dotted.replace(".", "/")
        for cand in (base + "/__init__.py", base + ".py"):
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

    def _sub_module(self, path: str, node: ast.ImportFrom, name: str) -> str | None:
        """`from X import name` の name が、X の下のモジュールを指すときのファイル。"""
        probe = ast.ImportFrom(module=f"{node.module}.{name}" if node.module else name, names=[], level=node.level)
        return self.target(path, probe)

    # ---- 名前表

    def namespace(self, path: str) -> _NS:
        if path in self._ns:  # 作成済み、または作成中（循環）
            return self._ns[path]
        ns = _NS(path)
        if self._exhausted:
            ns.uncertain = "探索量の上限を超えた"
            return ns
        self._ns[path] = ns
        self._evaluate(ns)
        return ns

    def _tick(self, ns: _NS, n: int = 1) -> bool:
        self._steps += n
        if self._steps > _MAX_STEPS:
            self._exhaust(ns)
        return self._exhausted

    def _scan(self, ns: _NS, n: int) -> bool:
        """名前表や __all__ を n 件走査する前に呼ぶ。上限を超えたら True。"""
        self._scanned += n
        if self._scanned > _MAX_SCAN:
            self._exhaust(ns)
        return self._exhausted

    def _exhaust(self, ns: _NS) -> None:
        self._exhausted = True
        ns.uncertain = ns.uncertain or "探索量の上限を超えた"

    def _bind(self, ns: _NS, name: str, bind: _Bind, *, record: bool = True) -> None:
        if name == "__all__":  # 値を追えるのは、直接の代入と append・extend だけ
            self._lose_all(ns)
            return
        self._seq += 1
        ns.names[name] = _Bind(bind.kind, bind.file, bind.node, bind.reason, self._seq, bind.origin)
        if record:
            self._record(ns, name, ns.names[name])

    def _lose_all(self, ns: _NS) -> None:
        ns.all_list, ns.all_dynamic = None, True
        self._record(ns, "__all__", None)

    @staticmethod
    def _record(ns: _NS, name: str, bind: _Bind | None, mixed: bool = False) -> None:
        """try・ループの途中の束縛を残す。bind が None なら削除。"__all__" は書き換えたことだけを見る。"""
        if not ns.journals:
            return
        entry = ns.journals[-1].setdefault(name, [bind, mixed])
        if mixed or (entry[0] is not bind and not _same_bind(entry[0], bind)):
            entry[1] = True

    def _evaluate(self, ns: _NS) -> None:
        tree = self.tree(ns.path)
        if tree is None:
            ns.unparsed = ns.path
            ns.uncertain = f"{ns.path} の構文を解析できない"
            return
        self._run(ns, tree.body)

    def _run(self, ns: _NS, body: Iterable[ast.stmt]) -> bool:
        """文を順に評価する。if・try・ループは、通る道が静的に決まらなければ、それぞれの道の束縛を合わせる。

        戻り値は、どの道も break・continue で抜けるか。そのときは後ろの文を評価しない。
        """
        for node in body:
            if self._tick(ns):
                return False
            jumped = False
            self._untracked(ns, *_header_exprs(node))
            if isinstance(node, ast.If):
                jumped = self._branch(ns, node)
            elif isinstance(node, _TRY_TYPES):
                jumped = self._try(ns, node)
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
                jumped = self._loop(ns, node)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                jumped = self._with(ns, node)
            elif isinstance(node, ast.Match):
                jumped = self._match(ns, node)
            elif isinstance(node, (ast.Break, ast.Continue)):
                if ns.loops:
                    ns.loops[-1] = ns.loops[-1] or isinstance(node, ast.Break)
                    return True
            elif isinstance(node, _DEF_TYPES):
                self._bind(ns, node.name, _Bind("def", ns.path, node))
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                self._assign(ns, node)
            elif isinstance(node, ast.AugAssign):
                if isinstance(node.target, ast.Name) and node.target.id == "__all__":
                    self._extend_all(ns, node.value, ns.all_list is not None)
                else:
                    self._untracked(ns, node.target)
            elif isinstance(node, ast.ImportFrom):
                self._from_import(ns, node)
            elif isinstance(node, ast.Import):
                self._import(ns, node)
            elif isinstance(node, ast.Delete):
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        if t.id == "__all__":
                            self._lose_all(ns)
                        ns.names.pop(t.id, None)
                        self._record(ns, t.id, None)
                    else:
                        self._untracked(ns, t)
            elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                self._call(ns, node.value)
            if jumped:
                return True
        return False

    def _stored(self, node: ast.AST) -> tuple:
        names = self._stores.get(node)
        if names is None:
            names = self._stores[node] = _stored_names(node)
        return names

    def _untracked(self, ns: _NS, *nodes: ast.AST, reason: str = "追っていない構文で束縛される") -> None:
        """名前空間への書き込みを記録する唯一の入口（式の中のどこで起きても、ここを通す）。
        対象の名前が定まればその名前を、定まらなければ全部の名前と __all__ を不明にする。"""
        for node in nodes:
            names = self._stored(node)
            if not names:
                continue
            if self._scan(ns, len(names)):
                self._drop(ns)
                return
            for name in names:
                if name is None:
                    self._taint(ns, "名前空間への書き込み先を静的に決められない")
                else:
                    self._bind(ns, name, _Bind("unknown", reason=reason))

    def _with(self, ns: _NS, node: ast.With | ast.AsyncWith) -> bool:
        """コンテキストマネージャーは例外を握りつぶすことがあるので、本体の途中で後ろへ進む道も合わせる。"""
        before = self._state(ns)
        if not self._load(ns, before):
            return False
        ns.journals.append({})
        for item in node.items:
            self._untracked(ns, item.context_expr)
            if item.optional_vars is not None:
                self._untracked(ns, item.optional_vars)
        self._run(ns, node.body)
        journal = self._close_journal(ns)
        self._handler_entry(ns, before, self._state(ns), journal)
        return False  # 握りつぶすと後ろへ進むので、抜けると決めつけない

    def _match(self, ns: _NS, node: ast.Match) -> bool:
        """どの case を通るか（どれも通らないか）は決めない。"""
        # 捕捉は guard が偽でも束縛が残るので、分岐の前にまとめて不明にする
        for case in node.cases:
            self._untracked(ns, case.pattern)
            if case.guard is not None:
                self._untracked(ns, case.guard)
        before = self._state(ns)
        paths = [before]
        for case in node.cases:
            if not self._load(ns, before):
                return False
            if not self._run(ns, case.body):
                paths.append(self._state(ns))
        self._merge_states(ns, paths)
        return False

    # ---- 分岐

    def _truth(self, ns: _NS, node: ast.expr) -> bool | None:
        """モジュールの条件の値。定数のほか、import される提出では値が決まる TYPE_CHECKING と __name__ を扱う。"""
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            inner = self._truth(ns, node.operand)
            return None if inner is None else not inner
        if isinstance(node, ast.BoolOp):
            values = [self._truth(ns, v) for v in node.values]
            if isinstance(node.op, ast.And):
                return False if False in values else (None if None in values else True)
            return True if True in values else (None if None in values else False)
        if isinstance(node, ast.Name):
            bind = ns.names.get(node.id)
            return False if bind is not None and bind.origin == "typing.TYPE_CHECKING" else None
        if isinstance(node, ast.Attribute) and node.attr == "TYPE_CHECKING" and isinstance(node.value, ast.Name):
            owner = ns.names.get(node.value.id)
            return False if owner is not None and owner.origin == "typing" else None
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], (ast.Eq, ast.NotEq)):
            sides = (node.left, node.comparators[0])
            if (any(isinstance(s, ast.Name) and s.id == "__name__" for s in sides)
                    and any(isinstance(s, ast.Constant) and s.value == "__main__" for s in sides)
                    and "__name__" not in ns.names):
                return isinstance(node.ops[0], ast.NotEq)  # 提出は import して使うので "__main__" ではない
        return _const_truth(node)

    @staticmethod
    def _state(ns: _NS) -> tuple:
        return ns.names, ns.all_list, ns.all_dynamic

    @staticmethod
    def _drop(ns: _NS) -> None:
        """上限を超えて道を最後まで追えないときは、名前表を使わない（ns.uncertain により unknown になる）。"""
        ns.names, ns.all_list, ns.all_dynamic = {}, None, True

    def _load(self, ns: _NS, state: tuple) -> bool:
        """state の写しを名前表にする。上限を超えたら False。"""
        if self._exhausted or self._scan(ns, len(state[0])):
            self._drop(ns)
            return False
        ns.names, ns.all_list, ns.all_dynamic = dict(state[0]), state[1], state[2]
        return True

    def _join(self, ns: _NS, a: tuple, b: tuple) -> None:
        """どちらの道を通るか決められないときの名前表。両方で同じ束縛の名前だけを確定にする。"""
        side_a, side_b = a[0], b[0]
        if self._exhausted or self._scan(ns, len(side_a) + len(side_b)):
            self._drop(ns)
            return
        merged: dict[str, _Bind] = {}
        differ: list[tuple[str, str]] = []
        order = sorted(side_a.keys() | side_b.keys(),
                       key=lambda n: max(getattr(side_a.get(n), "seq", 0), getattr(side_b.get(n), "seq", 0)))
        for name in order:
            x, y = side_a.get(name), side_b.get(name)
            if x is None or y is None:
                differ.append((name, "条件によって定義されないことがある"))
            elif _same_target(x, y):
                merged[name] = y if x.origin == y.origin else replace(y, origin=None)
            else:
                differ.append((name, "条件分岐で束縛が違う"))
        ns.names = merged
        for name, reason in differ:
            self._bind(ns, name, _Bind("unknown", reason=reason))
        if a[1] is not None and b[1] is not None and self._scan(ns, len(a[1]) + len(b[1])):
            self._drop(ns)
            return
        if a[1:] == b[1:]:
            ns.all_list, ns.all_dynamic = a[1:]
        else:
            ns.all_list, ns.all_dynamic = None, True

    def _merge_states(self, ns: _NS, states: list) -> bool:
        """通りうる道の名前表を1つにまとめて、いまの名前表にする。上限を超えたら False。"""
        merged = states[0]
        for state in states[1:]:
            self._join(ns, merged, state)
            merged = self._state(ns)
        return self._load(ns, merged)

    def _branch(self, ns: _NS, node: ast.If) -> bool:
        truth = self._truth(ns, node.test)
        if truth is not None:
            return self._run(ns, node.body if truth else node.orelse)
        before = self._state(ns)
        if not self._load(ns, before):
            return False
        jumped_a = self._run(ns, node.body)
        side_a = self._state(ns)
        if not self._load(ns, before):
            return False
        jumped_b = self._run(ns, node.orelse)
        if not jumped_a and not jumped_b:
            self._join(ns, side_a, self._state(ns))
        elif not jumped_a:  # 抜けた側は、後ろの文へは来ない
            self._load(ns, side_a)
        return jumped_a and jumped_b

    def _close_journal(self, ns: _NS) -> dict:
        """いちばん内側の記録を閉じて返す。中身は外側の記録にも残す。"""
        journal = ns.journals.pop()
        for name, (bind, mixed) in journal.items():
            self._record(ns, name, bind, mixed)
        return journal

    def _try(self, ns: _NS, node: ast.stmt) -> bool:
        """本体が通る道と、本体の途中で失敗して except に入る道を合わせる。raise で終わる except の道は残らない。"""
        before = self._state(ns)
        if not self._load(ns, before):
            return False
        # 外側の try かループがあれば、raise で終わる except の束縛も、後で見える
        observed = bool(ns.journals or ns.loops)
        # finally が必ず抜けると、それより前の break は取り消されるので、finally の評価まで別に持つ
        holds_break = bool(ns.loops and node.finalbody)
        if holds_break:
            ns.loops.append(False)
        ns.journals.append({})  # finally より前の全部
        ns.journals.append({})  # 本体だけ
        body_jumped = self._run(ns, node.body)
        journal = self._close_journal(ns)
        after_body = self._state(ns)
        paths = []  # try の後ろへ進む道の名前表
        # 型式は、一致しなくても順に評価される。束縛は後ろの節と、どれにも一致しない道にも残る
        types: list[ast.expr] = []
        if not body_jumped and self._load(ns, after_body) and not self._run(ns, node.orelse):
            paths.append(self._state(ns))
        for handler in node.handlers:
            if handler.type is not None and self._stored(handler.type):
                types.append(handler.type)
            raises = bool(handler.body) and isinstance(handler.body[-1], ast.Raise)
            if raises and not observed:
                continue
            self._handler_entry(ns, before, after_body, journal)
            self._untracked(ns, *types)
            if not self._run_handler(ns, handler) and not raises:
                paths.append(self._state(ns))
        if types:  # どの節にも一致せず例外が抜ける道。記録にだけ残し、名前表は戻す
            state = self._state(ns)
            if self._load(ns, state):
                self._untracked(ns, *types)
                self._load(ns, state)
        whole = self._close_journal(ns)
        pending_break = ns.loops.pop() if holds_break else False
        finally_jumped = None  # finally の最初の評価が、どの道も抜けたか
        merged = None
        if paths and self._merge_states(ns, paths):
            merged = self._state(ns)
        # 例外が抜ける・break・continue で finally に入る道。束縛の記録と break の有無だけを使う
        if node.finalbody and (whole or merged is None):
            self._handler_entry(ns, before, after_body, whole)
            finally_jumped = self._run(ns, node.finalbody)
        jumped = True
        if merged is not None and not self._exhausted:
            jumped = self._load(ns, merged) and self._run(ns, node.finalbody)
            if finally_jumped is None:
                finally_jumped = jumped
        if pending_break and not finally_jumped:
            ns.loops[-1] = True
        if self._exhausted:
            self._drop(ns)
            return False
        return jumped

    def _handler_entry(self, ns: _NS, before: tuple, after_body: tuple, journal: dict) -> None:
        """except に入る時点の名前表。本体はどこまで進んだか分からないので、途中で変わる束縛は不明にする。"""
        self._join(ns, before, after_body)
        if self._scan(ns, len(journal)):
            self._drop(ns)
            return
        for name, (bind, mixed) in journal.items():
            if name == "__all__":
                ns.all_list, ns.all_dynamic = None, True
            elif mixed or not _same_bind(bind, before[0].get(name)):
                self._bind(ns, name, _Bind("unknown", reason="try・with の途中で例外が出ると束縛が決まらない"))

    def _run_handler(self, ns: _NS, handler: ast.ExceptHandler) -> bool:
        """except の節。`as 名前` は節の中だけの束縛で、節を出るときに削除される。"""
        name = handler.name
        if not name:
            return self._run(ns, handler.body)
        existed = name in ns.names
        self._bind(ns, name, _Bind("unknown", reason="except の例外の変数"), record=False)
        jumped = self._run(ns, handler.body)
        ns.names.pop(name, None)
        if existed:
            self._record(ns, name, None)
        return jumped

    def _loop(self, ns: _NS, node: ast.stmt) -> bool:
        """for・while の本体は、何回通るか分からない。

        本体のどこかで入る前と違う束縛・削除が起きる名前は、本体の入口・else の入口・ループの後ろで不明にする。
        不明にすると通る道が増えることがあるので、そういう名前が増えなくなるまで本体を評価し直す。
        """
        if isinstance(node, ast.While) and self._truth(ns, node.test) is False:
            return self._run(ns, node.orelse)
        before = self._state(ns)
        changed: set[str] = set()
        all_changed = broke = False
        while True:
            if not self._load(ns, before):
                return False
            for name in sorted(changed):
                self._bind(ns, name, _Bind("unknown", reason="ループの中で束縛が変わる"))
            if all_changed:
                ns.all_list, ns.all_dynamic = None, True
                self._record(ns, "__all__", None)
            entry = self._state(ns)
            if not self._load(ns, entry):
                return False
            ns.journals.append({})
            ns.loops.append(False)
            if not isinstance(node, ast.While):
                self._untracked(ns, node.target, reason="ループの変数")
            self._run(ns, node.body)
            broke = ns.loops.pop() or broke
            journal = self._close_journal(ns)
            if self._exhausted or self._scan(ns, len(journal)):
                self._drop(ns)
                return False
            new = {name for name, (bind, mixed) in journal.items()
                   if name != "__all__" and name not in changed
                   and (mixed or not (bind is before[0].get(name) or _same_bind(bind, before[0].get(name))))}
            new_all = "__all__" in journal and not all_changed
            if not new and not new_all:
                break
            changed |= new
            all_changed = all_changed or new_all
        if not self._load(ns, entry):
            return False
        if not node.orelse:
            return False
        if not broke:
            return self._run(ns, node.orelse)
        if not self._run(ns, node.orelse):  # break で抜けると else は通らない
            self._merge_states(ns, [self._state(ns), entry])
        else:
            self._load(ns, entry)
        return False

    def _taint(self, ns: _NS, reason: str) -> None:
        """静的に解決できない上書き。それより前の束縛も、上書きされたかもしれないので不確定にする。
        あとの明示的な再束縛で、その名前だけは確定に戻る。"""
        ns.uncertain = ns.uncertain or reason
        if self._scan(ns, len(ns.names) * 4):  # 束縛の作り直しは、走査より重い
            self._drop(ns)
            return
        for name in list(ns.names):
            self._bind(ns, name, _Bind("unknown", reason=reason))
        self._lose_all(ns)

    # ---- 代入・__all__

    def _assign(self, ns: _NS, node: ast.stmt) -> None:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        value = node.value
        for target in targets:
            if isinstance(target, ast.Name):
                if target.id == "__all__":
                    names = _const_strings(value) if value is not None else None
                    ns.all_list, ns.all_dynamic = names, names is None
                    self._record(ns, "__all__", None)
                else:
                    self._bind(ns, target.id, _Bind("assign", ns.path, node))
            elif isinstance(target, ast.Subscript) and _is_globals_call(target.value):
                self._untracked(ns, target.slice)
                key = target.slice
                if isinstance(key, ast.Constant) and isinstance(key.value, str) and value is not None:
                    self._bind(ns, key.value, self._value_bind(ns, value))
                else:
                    self._taint(ns, "globals()[...] の代入先を静的に決められない")
            else:
                self._untracked(ns, target)

    def _extend_all(self, ns: _NS, value: ast.expr | None, known: bool) -> None:
        self._record(ns, "__all__", None)
        names = _const_strings(value) if value is not None else None
        if (known and names is not None and ns.all_list is not None
                and not self._scan(ns, len(ns.all_list) + len(names))):
            ns.all_list = ns.all_list + names
        else:
            ns.all_list, ns.all_dynamic = None, True

    def _call(self, ns: _NS, call: ast.Call) -> None:
        func = call.func
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "__all__":
            if func.attr == "append" and len(call.args) == 1:
                self._extend_all(ns, ast.List(elts=[call.args[0]], ctx=ast.Load()), ns.all_list is not None)
            elif func.attr == "extend" and len(call.args) == 1:
                self._extend_all(ns, call.args[0], ns.all_list is not None)
            else:
                self._lose_all(ns)
        elif isinstance(func, ast.Attribute) and func.attr == "update" and _is_globals_call(func.value):
            if len(call.args) == 1 and not call.keywords:
                self._merge(ns, call.args[0])
            else:
                self._taint(ns, "globals().update の引数を静的に決められない")

    # ---- import

    def _from_import(self, ns: _NS, node: ast.ImportFrom) -> None:
        target = self.target(ns.path, node)
        from_typing = target is None and node.level == 0 and node.module == "typing"
        for alias in node.names:
            if alias.name == "*":
                if target is not None:
                    self._star(ns, self.namespace(target))
                elif from_typing:
                    self._bind(ns, "TYPE_CHECKING", _Bind("external", origin="typing.TYPE_CHECKING"))
                continue
            exported = alias.asname or alias.name
            sub = self._sub_module(ns.path, node, alias.name)
            if target is None:
                origin = "typing.TYPE_CHECKING" if from_typing and alias.name == "TYPE_CHECKING" else None
                self._bind(ns, exported, _Bind("module", sub) if sub else _Bind("external", origin=origin))
                continue
            tns = self.namespace(target)
            if alias.name in tns.names:
                self._bind(ns, exported, tns.names[alias.name])
            elif sub is not None:
                self._bind(ns, exported, _Bind("module", sub))
            elif tns.unparsed:
                self._bind(ns, exported, _Bind("unparsed", tns.unparsed))
            elif tns.uncertain:
                self._bind(ns, exported, _Bind("unknown", reason=tns.uncertain))
            else:
                self._bind(ns, exported, _Bind("external"))

    def _import(self, ns: _NS, node: ast.Import) -> None:
        for alias in node.names:
            if alias.asname:
                exported, file, imported = alias.asname, self._path_for(alias.name), alias.name
            else:  # `import a.b` は a に束縛される
                exported = imported = alias.name.split(".")[0]
                file = self._path_for(exported)
            origin = "typing" if imported == "typing" else None
            self._bind(ns, exported, _Bind("module", file) if file else _Bind("external", origin=origin))

    def _star(self, ns: _NS, tns: _NS) -> None:
        if tns.unparsed:
            ns.unparsed = ns.unparsed or tns.unparsed
        if tns.all_dynamic:  # どの名前が入ってくるか分からないので、いまの名前は全部上書きされうる
            self._taint(ns, tns.uncertain or f"{tns.path} の __all__ を静的に決められない")
            return
        if tns.uncertain:
            ns.uncertain = ns.uncertain or tns.uncertain
        if self._scan(ns, len(tns.names) if tns.all_list is None else len(tns.all_list)):
            return
        if tns.all_list is not None:
            names = [n for n in tns.all_list if n in tns.names]
            if tns.uncertain:  # 名前表に載らない名前も、__all__ にあれば入ってくる
                for name in tns.all_list:
                    if name not in tns.names:
                        self._bind(ns, name, _Bind("unknown", reason=tns.uncertain))
        else:
            names = [n for n in tns.names if not n.startswith("_")]
        if self._tick(ns, len(names)):
            return
        for name in sorted(names, key=lambda n: tns.names[n].seq):
            self._bind(ns, name, tns.names[name])

    # ---- globals().update(...)

    def _module_of(self, ns: _NS, expr: ast.expr) -> _NS | None:
        """`vars(m)`・`m.__dict__` が指すモジュールの名前表。"""
        inner = None
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id == "vars" \
                and len(expr.args) == 1 and not expr.keywords:
            inner = expr.args[0]
        elif isinstance(expr, ast.Attribute) and expr.attr == "__dict__":
            inner = expr.value
        if isinstance(inner, ast.Name):
            bind = ns.names.get(inner.id)
            if bind is not None and bind.kind == "module" and bind.file:
                return self.namespace(bind.file)
        return None

    def _absorb(self, ns: _NS, mod: _NS) -> None:
        if mod.unparsed:
            ns.unparsed = ns.unparsed or mod.unparsed
        if mod.uncertain:
            ns.uncertain = ns.uncertain or mod.uncertain

    def _merge_filtered(self, ns: _NS, expr: ast.DictComp) -> None:
        """`{k: v for k, v in vars(m).items() if <k だけの条件>}`。条件を名前ごとに静的に評価する。"""
        gen = expr.generators[0]
        it, tgt = gen.iter, gen.target
        mod = None
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Attribute) and it.func.attr == "items" and not it.args:
            mod = self._module_of(ns, it.func.value)
        if (mod is None or len(expr.generators) != 1 or gen.is_async or not isinstance(tgt, ast.Tuple)
                or len(tgt.elts) != 2 or not all(isinstance(e, ast.Name) for e in tgt.elts)
                or not (isinstance(expr.key, ast.Name) and expr.key.id == tgt.elts[0].id)
                or not (isinstance(expr.value, ast.Name) and expr.value.id == tgt.elts[1].id)):
            self._taint(ns, "globals().update の内包表記を静的に決められない")
            return
        self._absorb(ns, mod)
        var = tgt.elts[0].id
        conds = [_compile_condition(c, var) for c in gen.ifs]
        per_name = 1 + sum(c.unit for c in conds)  # 名前1つあたりの評価量
        if self._tick(ns, sum(c.setup for c in conds) + len(mod.names) * per_name):
            return
        for name, bind in sorted(mod.names.items(), key=lambda kv: kv[1].seq):
            verdicts = [c.fn(name) for c in conds]
            if None in verdicts:
                self._bind(ns, name, _Bind("unknown", reason="内包表記の条件を静的に決められない"))
            elif all(verdicts):
                self._bind(ns, name, bind)

    def _merge(self, ns: _NS, expr: ast.expr) -> None:
        mod = self._module_of(ns, expr)
        if mod is not None:
            self._absorb(ns, mod)
            if self._tick(ns, len(mod.names)):
                return
            for name, bind in sorted(mod.names.items(), key=lambda kv: kv[1].seq):
                self._bind(ns, name, bind)
        elif isinstance(expr, ast.DictComp):
            self._merge_filtered(ns, expr)
        elif isinstance(expr, ast.Dict):
            for key, value in zip(expr.keys, expr.values):
                if key is None:
                    self._merge(ns, value)
                elif isinstance(key, ast.Constant) and isinstance(key.value, str):
                    self._bind(ns, key.value, self._value_bind(ns, value))
                else:
                    self._taint(ns, "globals().update の辞書のキーを静的に決められない")
        elif isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id == "dict" \
                and len(expr.args) == 1 and not expr.keywords:
            self._merge(ns, expr.args[0])
        else:
            self._taint(ns, "globals().update の引数を静的に決められない")

    def _value_bind(self, ns: _NS, expr: ast.expr) -> _Bind:
        """辞書の値や globals()[k] の右辺が指す束縛。決められなければ unknown。"""
        if isinstance(expr, ast.Name) and expr.id in ns.names:
            return ns.names[expr.id]
        if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
            owner = ns.names.get(expr.value.id)
            if owner is not None and owner.kind == "module" and owner.file:
                tns = self.namespace(owner.file)
                if expr.attr in tns.names:
                    return tns.names[expr.attr]
        return _Bind("unknown", reason="束縛する値を静的に決められない")


def _const_strings(expr: ast.expr | None) -> list[str] | None:
    if isinstance(expr, (ast.List, ast.Tuple)) and all(
            isinstance(e, ast.Constant) and isinstance(e.value, str) for e in expr.elts):
        return [e.value for e in expr.elts]
    return None


@dataclass(frozen=True)
class _Cond:
    """内包表記の条件を、名前を入れる前に解析したもの。fn(name) は True・False・None（静的に決められない）。
    setup は解析にかかった量、unit は名前1つを評価する量（どちらも探索量の上限に数える）。"""
    fn: object
    setup: int = 0
    unit: int = 0


def _const_truth(node: ast.expr) -> bool | None:
    """変数を含まない条件の値。静的に決められなければ None。"""
    if isinstance(node, ast.Constant):
        return bool(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        inner = _const_truth(node.operand)
        return None if inner is None else not inner
    if isinstance(node, ast.BoolOp):
        values = [_const_truth(v) for v in node.values]
        if isinstance(node.op, ast.And):
            return False if False in values else (None if None in values else True)
        return True if True in values else (None if None in values else False)
    return None


def _compile_condition(node: ast.expr, var: str) -> _Cond:
    """変数 var に文字列を入れたときの条件。定数のリストは先に集合にして、名前ごとに作り直さない。"""
    const = _const_truth(node)
    if const is not None:
        return _Cond(lambda name: const, 1, 0)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        inner = _compile_condition(node.operand, var)
        return _Cond(lambda name: None if (r := inner.fn(name)) is None else not r, inner.setup + 1, inner.unit + 1)
    if isinstance(node, ast.BoolOp):
        parts = [_compile_condition(v, var) for v in node.values]
        is_and = isinstance(node.op, ast.And)

        def bool_fn(name):
            values = [p.fn(name) for p in parts]
            if None in values:
                return None
            return all(values) if is_and else any(values)

        return _Cond(bool_fn, sum(p.setup for p in parts) + 1, sum(p.unit for p in parts) + 1)
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("startswith", "endswith")
            and isinstance(node.func.value, ast.Name) and node.func.value.id == var and len(node.args) == 1
            and not node.keywords and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
        arg, attr = node.args[0].value, node.func.attr
        return _Cond(lambda name: getattr(name, attr)(arg), 1, len(arg) // 32 + 1)
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.left, ast.Name) and node.left.id == var:
        compiled = _compile_compare(node.ops[0], node.comparators[0])
        if compiled is not None:
            return compiled
    return _Cond(lambda name: None, 1, 1)


def _compile_compare(op: ast.cmpop, right: ast.expr) -> _Cond | None:
    """`k <op> right`（k は文字列）。== と in は別物として、Python の規則で評価する。"""
    is_str = isinstance(right, ast.Constant) and isinstance(right.value, str)
    if isinstance(op, (ast.Eq, ast.NotEq)):
        negate = isinstance(op, ast.NotEq)
        if is_str:
            const = right.value
            return _Cond(lambda name: (name == const) != negate, 1, len(const) // 32 + 1)
        if isinstance(right, (ast.List, ast.Tuple, ast.Set, ast.Dict, ast.Constant)):  # 文字列は文字列以外と等しくならない
            return _Cond(lambda name: negate, 1, 0)
        return None
    if isinstance(op, (ast.In, ast.NotIn)):
        negate = isinstance(op, ast.NotIn)
        if is_str:  # 文字列の右辺は部分文字列の判定
            const = right.value
            return _Cond(lambda name: (name in const) != negate, 1, len(const) // 32 + 1)
        if isinstance(right, (ast.List, ast.Tuple, ast.Set)) and all(
                isinstance(e, ast.Constant) and isinstance(e.value, str) for e in right.elts):
            members = frozenset(e.value for e in right.elts)
            return _Cond(lambda name: (name in members) != negate, len(right.elts) + 1, 1)
    return None


def _is_globals_call(node: ast.AST, names: tuple = ("globals",)) -> bool:
    """引数なしの globals()（names を渡せば、その名前の呼び出し）。値まで追うのは globals() だけ。"""
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in names \
        and not node.args and not node.keywords


def _is_sys_module(node: ast.AST) -> bool:
    """`sys.modules[...]`。このモジュールでないとは言い切れないので、どれも自分とみなす。"""
    return (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute)
            and node.value.attr == "modules" and isinstance(node.value.value, ast.Name)
            and node.value.value.id == "sys")


def _is_namespace(node: ast.AST, nested: bool) -> bool:
    """モジュールの名前空間の辞書。クラス本体と lambda の中の vars()・locals() は、その中の名前空間。"""
    if _is_globals_call(node, ("globals",) if nested else ("globals", "vars", "locals")):
        return True
    if isinstance(node, ast.Attribute) and node.attr == "__dict__":
        return _is_sys_module(node.value)
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "vars"
            and len(node.args) == 1 and _is_sys_module(node.args[0]))


def _const_key(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


_KEYED_WRITES = ("pop", "setdefault", "__setitem__", "__delitem__", "setitem", "delitem")
_BULK_WRITES = ("update", "popitem", "clear", "__ior__")
_ALL_MUTATORS = ("append", "extend", "insert", "remove", "pop", "clear", "__setitem__", "__delitem__", "__iadd__")


def _call_writes(call: ast.Call, nested: bool) -> list:
    """呼び出しがモジュールの名前空間に書き込む名前。定まらなければ None。"""
    func, args = call.func, call.args
    if isinstance(func, ast.Name):
        if func.id in ("setattr", "delattr") and len(args) > 1 and _is_sys_module(args[0]):
            return [_const_key(args[1])]
        if func.id in ("exec", "eval"):
            keywords = {k.arg: k.value for k in call.keywords}
            scope = args[1] if len(args) > 1 else keywords.get("globals")
            local = args[2] if len(args) > 2 else keywords.get("locals")
            if isinstance(local, ast.Constant) and local.value is None:
                local = None  # 省略と同じ
            if nested and local is not None and _is_globals_call(local, ("vars", "locals")):
                local = None  # クラス本体と lambda の中の名前空間
            if any(n is not None and not (isinstance(n, ast.Dict) and not n.keys) for n in (scope, local)):
                return [None]
            return [] if scope is not None or nested else [None]
        return []
    if not isinstance(func, ast.Attribute):
        return []
    if isinstance(func.value, ast.Name) and func.value.id == "__all__":
        return ["__all__"] if func.attr in _ALL_MUTATORS else []
    if func.attr not in _KEYED_WRITES + _BULK_WRITES:
        return []
    if _is_namespace(func.value, nested):
        keys = args
    elif (isinstance(func.value, ast.Name) and func.value.id in ("dict", "operator") and args
          and _is_namespace(args[0], nested)):  # dict.update(globals(), ...)・operator.setitem(globals(), ...)
        keys = args[1:]
    else:
        return []
    if func.attr in _BULK_WRITES:
        return [None]
    return [_const_key(keys[0]) if keys else None]


def _handled_by_call(call: ast.Call) -> bool:
    """文として書いた呼び出しのうち、_Modules._call が中身まで追うもの。"""
    func = call.func
    if not isinstance(func, ast.Attribute):
        return False
    if isinstance(func.value, ast.Name) and func.value.id == "__all__":
        return True
    return func.attr == "update" and _is_globals_call(func.value)


def _declared_global(body: list) -> frozenset:
    """クラス本体で global と宣言した名前（中の関数・クラスの分は、そちらで数える）。"""
    found: set = set()
    stack = list(body)
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Global):
            found.update(node.names)
        elif not isinstance(node, (*_DEF_TYPES, ast.Lambda)):
            stack.extend(ast.iter_child_nodes(node))
    return frozenset(found)


def _header_exprs(node: ast.stmt) -> list:
    """文の束縛（代入先・定義の名前・本体）より先に評価される式。中の `:=` は不明な束縛になる。"""
    if isinstance(node, (ast.If, ast.While)):
        parts = [node.test]
    elif isinstance(node, (ast.For, ast.AsyncFor)):
        parts = [node.iter]
    elif isinstance(node, ast.Match):
        parts = [node.subject]
    elif isinstance(node, (ast.Assign, ast.AugAssign)):
        parts = [node.value]
    elif isinstance(node, ast.AnnAssign):
        parts = [node.annotation, node.value]
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        parts = [*node.decorator_list, node.args, node.returns]
    elif isinstance(node, ast.ClassDef):
        parts = [node]  # 本体も定義のときに実行される
    elif isinstance(node, (ast.With, ast.AsyncWith, ast.Delete, ast.Import, ast.ImportFrom, *_TRY_TYPES)):
        parts = []  # それぞれの処理で扱う
    else:
        parts = [node]
    return [p for p in parts if p is not None]


def _stored_names(root: ast.AST) -> tuple:
    """root の評価で、モジュールの名前を束縛・削除しうる箇所の名前。定まらない書き込みがあれば None を含める。

    クラス本体と lambda の中では、名前への代入はその中のローカル（global 宣言を除く）なので数えず、
    名前空間への書き込みだけを見る。関数の本体は、呼ぶまで実行しないので見ない。
    """
    found: dict = {}
    handled = root.value if isinstance(root, ast.Expr) and isinstance(root.value, ast.Call) \
        and _handled_by_call(root.value) else None
    # (ノード, 中のスコープなら global 宣言した名前の集合。モジュール直下は None)
    stack: list = [(root, None)]
    while stack:
        node, scope = stack.pop()
        nested = scope is not None
        stored: list = []
        if isinstance(node, ast.comprehension):
            # 代入先の名前は内包表記のローカル。属性・添字への代入と、中の式は追う
            targets = [node.target]
            while targets:
                target = targets.pop()
                if isinstance(target, (ast.Tuple, ast.List)):
                    targets.extend(target.elts)
                elif isinstance(target, ast.Starred):
                    targets.append(target.value)
                elif not isinstance(target, ast.Name):
                    stack.append((target, scope))
            stack.extend((n, scope) for n in (node.iter, *node.ifs))
            continue
        if isinstance(node, ast.Lambda):
            stack.extend([(node.args, scope), (node.body, scope or frozenset())])
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if nested and node.name in scope:
                found[node.name] = None
            stack.extend((n, scope) for n in (*node.decorator_list, node.args, node.returns) if n is not None)
            continue
        if isinstance(node, ast.ClassDef):
            if nested and node.name in scope:
                found[node.name] = None
            stack.extend((n, scope) for n in (*node.decorator_list, *node.bases, *node.keywords))
            declared = _declared_global(node.body)
            stack.extend((n, declared) for n in node.body)
            continue
        if isinstance(node, ast.Name):
            if not isinstance(node.ctx, ast.Load) and (not nested or node.id in scope):
                stored = [node.id]
        elif isinstance(node, ast.AugAssign):
            # クラス本体の `__all__ += ...` は、モジュールのリストそのものを変える
            if isinstance(node.target, ast.Name) and node.target.id == "__all__":
                stored = ["__all__"]
        elif isinstance(node, ast.ExceptHandler):  # name は ast.Name ではなく文字列
            if nested and node.name in scope:
                stored = [node.name]
        elif isinstance(node, ast.alias):
            bound = node.asname or node.name.split(".")[0]
            if nested and bound in scope:
                stored = [bound]
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)):
            if node.name and (not nested or node.name in scope):
                stored = [node.name]
        elif isinstance(node, ast.MatchMapping):
            if node.rest and (not nested or node.rest in scope):
                stored = [node.rest]
        elif isinstance(node, ast.Subscript) and not isinstance(node.ctx, ast.Load):
            if _is_namespace(node.value, nested):
                stored = [_const_key(node.slice)]
            elif isinstance(node.value, ast.Name) and node.value.id == "__all__":
                stored = ["__all__"]
        elif isinstance(node, ast.Attribute) and not isinstance(node.ctx, ast.Load):
            if _is_sys_module(node.value):
                stored = [node.attr]
        elif isinstance(node, ast.Call) and node is not handled:
            stored = _call_writes(node, nested)
        for name in stored:
            found[name] = None
        stack.extend((n, scope) for n in ast.iter_child_nodes(node))
    return tuple(found)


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
    ns = modules.namespace(path)
    for name, bind in sorted(ns.names.items(), key=lambda kv: kv[1].seq):
        if name.startswith("_"):
            continue
        if bind.kind == "def":
            _add_definition(code, name, bind.file, bind.node)
        elif bind.kind == "assign":
            code.symbols[name] = _Symbol(name, "assign", bind.file, bind.node.lineno,
                                         bind.node.end_lineno or bind.node.lineno)
        elif bind.kind == "unparsed":
            code.unparsed_imports[name] = bind.file
        elif bind.kind == "unknown":
            code.unknown_names[name] = bind.reason or "静的に決められない"
    code.uncertain = ns.uncertain
    code.unparsed_file = ns.unparsed

    defs: list[tuple[str, ast.AST]] = []
    for node in _top_statements(tree.body):
        if isinstance(node, _DEF_TYPES):
            defs.append((node.name, node))
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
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
                elif sym is None and code.unparsed_file:
                    unknowns.append(("code_unparsed",
                                     f"{code.unparsed_file} の構文を解析できないため、{symbol} を確かめられない"))
                elif sym is None and (symbol.split(".")[1] in code.unknown_names or code.uncertain):
                    why = code.unknown_names.get(symbol.split(".")[1]) or code.uncertain
                    unknowns.append(("symbol_unresolved", f"{why}ため、{symbol} を確かめられない"))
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
