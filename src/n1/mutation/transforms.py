"""AST による変異の位置特定と適用（設計 §5.1、レビュー P2-4）。

許す変換は 4 種（boundary・initial_value・order・exception）で、どれも 1 か所だけを変える。
学生コードは import も exec もしない。`ast.parse` で木を作り、位置（行・列）から UTF-8 の
バイト列を書き換えるだけにする。`ast` の col_offset は UTF-8 のバイト単位なので、行頭の
バイト位置に足せばそのままバイト列の位置になる。

位置の一致は AST の構造（`ast.dump`、位置情報なし）で見る。空白・改行・コメントの違いは
一致に影響しない。テンプレートの `from` と同じ構造の箇所が、`library_contract.py` を除く
全 `.py` ファイルを通してちょうど 1 か所のときだけ変異を作る。
"""
from __future__ import annotations

import ast
import textwrap
from dataclasses import dataclass

KINDS = ("boundary", "initial_value", "order", "exception")
CONTRACT_NAME = "library_contract.py"
PUBLIC_OPS = ("init_library", "borrow", "return_book", "due_date", "active_loans")


class TransformError(ValueError):
    """テンプレートの from/to が、その種類の変換として読めない（テンプレート側の誤り）。"""


@dataclass(frozen=True)
class Edit:
    start: int          # 置き換える範囲の先頭（バイト位置）
    end: int            # 範囲の末尾（含まない）
    text: bytes         # 置き換え後のバイト列


@dataclass(frozen=True)
class Match:
    path: str           # code_files のキー
    qualname: str       # 一致した箇所を囲む関数・クラス（モジュール直下は "<module>"）
    lineno: int         # 変える箇所の先頭行（1 始まり）
    edit: Edit


@dataclass(frozen=True)
class LocateResult:
    matches: tuple[Match, ...]
    unparsable: tuple[str, ...]     # 構文解析できなかったファイル

    @property
    def unique(self) -> Match | None:
        return self.matches[0] if len(self.matches) == 1 and not self.unparsable else None


@dataclass(frozen=True)
class Mutation:
    match: Match
    original: bytes
    mutant: bytes
    before_line: str        # 変える行（元版）
    after_line: str         # 変えた行（変異版）


# ---------------------------------------------------------------- 断片の読み取り

def _parse_snippet(text: str) -> ast.AST:
    """テンプレートの断片を 1 つの文（または呼び出し）として読む。

    `if x > 0:` のように本体のない if、`key=...)` のような呼び出しの途中も受ける。
    """
    src = textwrap.dedent(text)
    variants = (src, src.rstrip() + " pass", "f(" + src, "f(" + src + ")")
    for v in variants:
        try:
            mod = ast.parse(v)
        except SyntaxError:
            continue
        if len(mod.body) != 1:
            continue
        node = mod.body[0]
        if v.startswith("f(") and isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            return node.value
        if not v.startswith("f("):
            return node
    raise TransformError("断片を構文解析できない: %r" % text)


def _dump(node: ast.AST) -> str:
    return ast.dump(node, annotate_fields=True, include_attributes=False)


def _snippet_source(text: str, node: ast.AST, *, wrapped: bool) -> str:
    """断片の中の node の元の文字列（_parse_snippet と同じ読み方で）。"""
    src = textwrap.dedent(text)
    base = ("f(" + src) if wrapped else src
    seg = ast.get_source_segment(base, node)
    if seg is None:
        seg = ast.get_source_segment(base + ")", node)
    if seg is None:
        raise TransformError("断片の位置を取れない: %r" % text)
    return seg


# ---------------------------------------------------------------- 種類ごとの仕様

@dataclass(frozen=True)
class _Spec:
    kind: str
    from_text: str
    to_text: str
    pattern: ast.AST            # 元版で探す構造
    replacement: str            # 置き換え後の文字列（order は差し込む文字列）


def compile_transform(kind: str, from_text: str, to_text: str) -> _Spec:
    """テンプレートの ast_transform を検査し、探す構造と置き換えを決める。"""
    if kind not in KINDS:
        raise TransformError("未知の変換: %r" % kind)
    f = _parse_snippet(from_text)
    t = _parse_snippet(to_text)
    if kind == "initial_value":
        fv, ft = _assign_parts(f)
        tv, tt = _assign_parts(t)
        if fv is None or tv is None or _dump(ft) != _dump(tt):
            raise TransformError("initial_value は同じ名前への代入どうしでなければならない")
        if not isinstance(fv, ast.Constant) or not isinstance(tv, ast.Constant) or _dump(fv) == _dump(tv):
            raise TransformError("initial_value は異なる定数への置き換えでなければならない")
        return _Spec(kind, from_text, to_text, f, _snippet_source(to_text, tv, wrapped=False))
    if kind == "boundary":
        if not (isinstance(f, ast.If) and isinstance(t, ast.If)):
            raise TransformError("boundary は if の条件どうしでなければならない")
        fc, tc = f.test, t.test
        if not (isinstance(fc, ast.Compare) and isinstance(tc, ast.Compare)):
            raise TransformError("boundary の条件は比較式でなければならない")
        if _dump(fc) == _dump(tc) or _dump(fc.left) != _dump(tc.left):
            raise TransformError("boundary は比較の演算子か境界値だけを変える")
        return _Spec(kind, from_text, to_text, f, _snippet_source(to_text, tc, wrapped=False))
    if kind == "exception":
        if isinstance(f, ast.Raise):
            if not isinstance(t, ast.Pass):
                raise TransformError("exception は raise を pass にする")
            return _Spec(kind, from_text, to_text, f, "pass")
        if isinstance(f, ast.If) and isinstance(t, ast.If):
            if _dump(f.test) != _dump(t.test) or len(f.body) != len(t.body) or f.orelse or t.orelse:
                raise TransformError("exception の if は条件と文の数を変えない")
            diffs = [i for i, (a, b) in enumerate(zip(f.body, t.body)) if _dump(a) != _dump(b)]
            if len(diffs) != 1 or not isinstance(f.body[diffs[0]], ast.Raise) or not isinstance(t.body[diffs[0]], ast.Pass):
                raise TransformError("exception の if は raise 1 文だけを pass にする")
            return _Spec(kind, from_text, to_text, f, "pass")
        raise TransformError("exception の断片は raise 文か、raise を含む if でなければならない")
    # order
    if not (isinstance(f, ast.Call) and isinstance(t, ast.Call)):
        raise TransformError("order は呼び出しの引数でなければならない")
    fk = {k.arg: k for k in f.keywords}
    tk = {k.arg: k for k in t.keywords}
    if set(fk) != {"key"} or set(tk) != {"key", "reverse"} or f.args or t.args:
        raise TransformError("order は key= に reverse= を足す変換でなければならない")
    if _dump(fk["key"].value) != _dump(tk["key"].value):
        raise TransformError("order は key を変えない")
    rev = tk["reverse"].value
    if not (isinstance(rev, ast.Constant) and rev.value is True):
        raise TransformError("order は reverse=True を足す")
    return _Spec(kind, from_text, to_text, f, ", " + _snippet_source(to_text, tk["reverse"], wrapped=True))


def _assign_parts(node: ast.AST):
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        return node.value, node.targets[0]
    if isinstance(node, ast.AnnAssign) and node.value is not None:
        return node.value, node.target
    return None, None


# ---------------------------------------------------------------- 探索

class _Offsets:
    def __init__(self, data: bytes):
        self.starts = [0]
        for line in data.splitlines(keepends=True):
            self.starts.append(self.starts[-1] + len(line))

    def at(self, lineno: int, col: int) -> int:
        return self.starts[lineno - 1] + col


def _walk_with_qualname(tree: ast.AST):
    stack: list[tuple[ast.AST, str]] = [(tree, "")]
    while stack:
        node, qual = stack.pop()
        yield node, qual or "<module>"
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                stack.append((child, (qual + "." if qual else "") + child.name))
            else:
                stack.append((child, qual))


def _candidates(spec: _Spec, tree: ast.AST, off: _Offsets):
    """(node, qualname, Edit) を返す。"""
    p = spec.pattern
    for node, qual in _walk_with_qualname(tree):
        if spec.kind == "initial_value":
            pv, pt = _assign_parts(p)
            v, t = _assign_parts(node)
            if v is not None and type(node) is type(p) and _dump(t) == _dump(pt) and _dump(v) == _dump(pv):
                yield node, qual, Edit(off.at(v.lineno, v.col_offset), off.at(v.end_lineno, v.end_col_offset),
                                       spec.replacement.encode("utf-8"))
        elif spec.kind == "boundary":
            if isinstance(node, ast.If) and _dump(node.test) == _dump(p.test):
                c = node.test
                yield node, qual, Edit(off.at(c.lineno, c.col_offset), off.at(c.end_lineno, c.end_col_offset),
                                       spec.replacement.encode("utf-8"))
        elif spec.kind == "exception":
            if isinstance(p, ast.Raise):
                if isinstance(node, ast.Raise) and _dump(node) == _dump(p):
                    yield node, qual, _stmt_edit(node, off, spec.replacement)
            elif isinstance(node, ast.If) and _dump(node.test) == _dump(p.test) and not node.orelse \
                    and len(node.body) == len(p.body) \
                    and all(_dump(a) == _dump(b) for a, b in zip(node.body, p.body)):
                idx = next(i for i, s in enumerate(p.body) if isinstance(s, ast.Raise))
                yield node, qual, _stmt_edit(node.body[idx], off, spec.replacement)
        else:  # order
            if isinstance(node, ast.Call):
                kws = {k.arg: k for k in node.keywords}
                if "key" in kws and "reverse" not in kws and None not in kws \
                        and _dump(kws["key"].value) == _dump(p.keywords[0].value):
                    last = max(list(node.args) + [k.value for k in node.keywords],
                               key=lambda n: (n.end_lineno, n.end_col_offset))
                    pos = off.at(last.end_lineno, last.end_col_offset)
                    yield node, qual, Edit(pos, pos, spec.replacement.encode("utf-8"))


def _stmt_edit(stmt: ast.stmt, off: _Offsets, text: str) -> Edit:
    return Edit(off.at(stmt.lineno, stmt.col_offset), off.at(stmt.end_lineno, stmt.end_col_offset),
                text.encode("utf-8"))


def locate(spec: _Spec, code_files: dict[str, bytes]) -> LocateResult:
    matches: list[Match] = []
    bad: list[str] = []
    for path in sorted(code_files):
        if not path.endswith(".py") or path.rsplit("/", 1)[-1] == CONTRACT_NAME:
            continue
        data = code_files[path]
        try:
            tree = ast.parse(data.decode("utf-8"), filename=path)
        except (SyntaxError, UnicodeDecodeError, ValueError):
            bad.append(path)
            continue
        off = _Offsets(data)
        for node, qual, edit in _candidates(spec, tree, off):
            matches.append(Match(path, qual, data.count(b"\n", 0, edit.start) + 1, edit))
    return LocateResult(tuple(sorted(matches, key=lambda m: (m.path, m.edit.start))), tuple(bad))


# ---------------------------------------------------------------- 適用と事後検査

def _line_at(data: bytes, pos: int) -> str:
    start = data.rfind(b"\n", 0, pos) + 1
    end = data.find(b"\n", pos)
    return data[start:end if end >= 0 else len(data)].decode("utf-8")


def public_api(data: bytes) -> dict[str, str]:
    """モジュール直下の公開操作の定義（名前 -> 引数の構造）。"""
    tree = ast.parse(data.decode("utf-8"))
    out = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in PUBLIC_OPS:
            out[node.name] = _dump(node.args)
    return out


def apply(spec: _Spec, code_files: dict[str, bytes]) -> Mutation | None:
    """一意に特定できれば変異を作る。できなければ None（ast_unmatched）。

    作った変異は、構文解析でき、`from` の構造がもう残っておらず、公開操作の定義が
    変わっていないことを確かめる。満たさなければ TransformError（変換器の不具合）。
    """
    found = locate(spec, code_files)
    m = found.unique
    if m is None:
        return None
    original = code_files[m.path]
    mutant = original[:m.edit.start] + m.edit.text + original[m.edit.end:]
    try:
        ast.parse(mutant.decode("utf-8"))
    except SyntaxError as exc:
        raise TransformError("変異版が構文解析できない: %s" % exc) from exc
    if locate(spec, {m.path: mutant}).matches:
        raise TransformError("変異後も元の構造が残っている")
    if public_api(original) != public_api(mutant):
        raise TransformError("変異で公開操作の定義が変わった")
    return Mutation(m, original, mutant, _line_at(original, m.edit.start), _line_at(mutant, m.edit.start))


def mutate_files(spec: _Spec, code_files: dict[str, bytes]) -> tuple[Mutation, dict[str, bytes]] | None:
    mut = apply(spec, code_files)
    if mut is None:
        return None
    files = dict(code_files)
    files[mut.match.path] = mut.mutant
    return mut, files
