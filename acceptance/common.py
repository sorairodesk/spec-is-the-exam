"""検収の実行器の共通部品（L7）。Python 3.12 の標準ライブラリだけを使う。

- 候補の SHA は必ず引数で渡す。作業ツリーの製品部分がその commit と1バイトでも違えば動かない。
- 結果は JSON と Markdown の表の両方で出す。cookie などの秘密は記録しない。
- 期待値は固定したファイルか設計の本文から取る。製品の出力から期待値を作らない。
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import subprocess
import sys
import unicodedata
from fractions import Fraction
from pathlib import Path

JST = dt.timezone(dt.timedelta(hours=9))
PRODUCT_PATHS = ("src", "materials", "runner", "deploy", "pyproject.toml")

PASS, FAIL, NOT_RUN, SKIP = "PASS", "FAIL", "NOT_RUN", "SKIP"
UNEVALUATED = "未評価"
OWN_HEAD = {".json": '{\n "schema": "n1.acceptance/v1"', ".md": "# G"}  # 上書きしてよい、この実行器の結果の書き出し


class Refuse(SystemExit):
    """前提が満たされないので、検収を始めない。終了コード 2。"""

    def __init__(self, message: str):
        print("REFUSED:", message, file=sys.stderr)
        super().__init__(2)


def now_jst() -> str:
    return dt.datetime.now(JST).isoformat(timespec="seconds")


def sh(args: list[str], timeout: int = 120) -> tuple[int, str, str]:
    p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout, p.stderr


def git(repo: Path, *args: str) -> str:
    rc, out, err = sh(["git", "-C", str(repo), *args])
    if rc != 0:
        raise Refuse(f"git {' '.join(args)}: {err.strip()}")
    return out


# ---------------------------------------------------------------- 正規 JSON（interfaces §1 を独立に実装）

def _norm(v):
    if isinstance(v, bool) or v is None or isinstance(v, int):
        return v
    if isinstance(v, float):
        raise ValueError("正規 JSON では float を使えない")
    if isinstance(v, str):
        return v.replace("\r\n", "\n").replace("\r", "\n")
    if isinstance(v, list):
        return [_norm(x) for x in v]
    if isinstance(v, dict):
        return {_norm(k): _norm(x) for k, x in v.items()}
    raise ValueError(f"正規 JSON にできない型: {type(v).__name__}")


def canonical_bytes(v) -> bytes:
    return json.dumps(_norm(v), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def canonical_sha(v) -> str:
    return hashlib.sha256(canonical_bytes(v)).hexdigest()


def file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def frac(v) -> Fraction | None:
    """有理数の表し方（整数、"1/2"、{"num","den"}）を Fraction にそろえる。"""
    if v is None:
        return None
    if isinstance(v, dict):
        return Fraction(v["num"], v["den"])
    return Fraction(str(v))


# ---------------------------------------------------------------- 候補

def add_common_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--src", type=Path, default=Path(__file__).resolve().parents[1], help="候補の作業ツリー")
    p.add_argument("--candidate", required=True, help="候補の commit（40桁）。省略や短縮はできない")
    p.add_argument("--mode", choices=("trial", "gate"), required=True, help="trial＝試運転、gate＝Day 5 の検収")
    p.add_argument("--out", type=Path, required=True, help="結果の JSON")
    p.add_argument("--report", type=Path, help="結果の表（Markdown）")


def full_sha(value: str) -> str:
    if len(value) != 40 or any(c not in "0123456789abcdef" for c in value):
        raise Refuse(f"commit は40桁の小文字の16進数で渡す: {value!r}")
    return value


def pin_candidate(src: Path, candidate: str) -> dict:
    """作業ツリーの製品部分が、候補の commit と完全に同じことを確かめる。"""
    full_sha(candidate)
    git(src, "cat-file", "-e", candidate + "^{commit}")
    paths = [p for p in PRODUCT_PATHS if (src / p).exists()]
    diff = git(src, "diff", "--name-only", candidate, "--", *PRODUCT_PATHS).split()
    extra = git(src, "status", "--porcelain", "--untracked-files=all", "--", *paths).splitlines()
    if diff or extra:
        raise Refuse(f"製品の部分が候補 {candidate[:12]} と違う: {(diff + extra)[:10]}")
    here = Path(__file__).resolve().parents[1]
    return {"candidate_sha": candidate, "worktree_head": git(src, "rev-parse", "HEAD").strip(),
            "acceptance_head": git(here, "rev-parse", "HEAD").strip(),
            "acceptance_dirty": bool(git(here, "status", "--porcelain", "--", "acceptance").strip()),
            "acceptance_sha256": {p.name: file_sha(p) for p in sorted(Path(__file__).parent.glob("*.py"))}}


def in_work_area(path: Path) -> bool:
    """リンクを解決した先が、検収専用の一時領域（/tmp/n1-l7-*/）の中にあるか。"""
    parts = path.resolve().parts
    return len(parts) > 3 and parts[1] == "tmp" and parts[2].startswith("n1-l7-")


def check_outputs(args) -> None:
    """結果の書き込み先を、実行の前と書き込みの直前に確かめる。

    書けるのは /tmp/n1-l7-*/ の下と、表（Markdown）の docs/reports/acceptance-*.md だけ。JSON はリポジトリの中に書けない。
    --sealed の中には、表も含めて何も書かない。候補の作業ツリーの中に書けるのは、その直下の docs/reports の表だけ。
    リンクと、この実行器の結果ではない既存のファイルにも書かない。
    拒否の文に置き場所のパスは出さない。
    """
    reports = Path(__file__).resolve().parents[1] / "docs" / "reports"
    src = args.src.resolve()
    sealed = args.sealed.resolve() if getattr(args, "sealed", None) else None
    if args.report and args.out.resolve() == args.report.resolve():
        raise Refuse("--out と --report が同じファイルを指している")
    for name, path, suffix in (("--out", args.out, ".json"), ("--report", args.report, ".md")):
        if path is None:
            continue
        real = path.resolve()
        is_report = suffix == ".md" and real.parent == reports and real.name.startswith("acceptance-")
        if real.suffix != suffix:
            raise Refuse(f"{name} の拡張子は {suffix} にする")
        in_src = real.is_relative_to(src) and not (is_report and reports == src / "docs" / "reports")
        if in_src or (sealed and real.is_relative_to(sealed)) or not (is_report or in_work_area(path)):
            raise Refuse(f"{name} は /tmp/n1-l7-*/ の下" + ("か docs/reports/acceptance-*.md" if suffix == ".md" else "") + "にする")
        if path.is_symlink() or (real.exists() and (not real.is_file() or real.stat().st_nlink != 1)):
            raise Refuse(f"{name} の先がリンクか、通常のファイルではない")
        if real.exists() and not real.read_text("utf-8", errors="replace").startswith(OWN_HEAD[suffix]):
            raise Refuse(f"{name} の先に、この実行器の結果ではないファイルがある")


def use_product(src: Path, data_dir: Path) -> None:
    """製品の公開関数を読み込めるようにする。Run の保存先は /tmp/n1-l7-*/ の下に限る。"""
    if not in_work_area(data_dir) or data_dir.resolve().is_relative_to(src.resolve()):
        raise Refuse("データの置き場所は /tmp/n1-l7-*/ の下で、候補の作業ツリーの外にする")
    data_dir.mkdir(parents=True, exist_ok=True)
    os.environ["N1_DATA_DIR"] = str(data_dir)
    os.environ.pop("ANTHROPIC_API_KEY", None)
    os.environ.pop("N1_RUNNER_SOCKET", None)
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(src / "src"))


def fixed_diff(src: Path, fixed: str, candidate: str, path: str) -> list[str]:
    full_sha(fixed)
    return git(src, "diff", "--name-status", fixed, candidate, "--", path).splitlines()


def image_id(image: str) -> str | None:
    rc, out, _ = sh(["podman", "image", "inspect", "--format", "{{.Id}}", image])
    return "sha256:" + out.strip().removeprefix("sha256:") if rc == 0 else None


def containers(prefix: str) -> list[str]:
    """自分の接頭辞が付いたコンテナだけを数える。"""
    rc, out, err = sh(["podman", "ps", "-a", "--filter", f"name=^n1-run-{prefix}", "--format", "{{.Names}}"])
    if rc != 0:
        raise RuntimeError(f"podman ps: {err.strip()}")
    return out.split()


# ---------------------------------------------------------------- 結果

def same(a, b) -> bool:
    """値と型が、入れ子の中まで同じか。Python の == は 1 と True、1 と 1.0 を同じとみなすので使わない。"""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return {(type(k), k) for k in a} == {(type(k), k) for k in b} and all(same(v, b[k]) for k, v in a.items())
    if isinstance(a, (list, tuple)):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, (set, frozenset)):
        return {(type(x), x) for x in a} == {(type(x), x) for x in b}
    return a == b


class Checks:
    """1行の中の照合。予定と実測を分けて残す。"""

    def __init__(self):
        self.items: list[dict] = []

    def eq(self, label: str, planned, observed) -> bool:
        ok = same(planned, observed)
        self.items.append({"check": label, "ok": ok, "planned": planned, "observed": observed})
        return ok

    def true(self, label: str, cond, detail=None) -> bool:
        self.items.append({"check": label, "ok": bool(cond), "planned": True,
                           "observed": bool(cond) if detail is None else detail})
        return bool(cond)

    @property
    def failed(self) -> list[dict]:
        return [i for i in self.items if not i["ok"]]

    def status(self) -> str:
        return NOT_RUN if not self.items else (FAIL if self.failed else PASS)


class Result:
    def __init__(self, gate: str, mode: str, meta: dict, expected_ids: list[str]):
        if len(set(expected_ids)) != len(expected_ids):
            raise Refuse("期待する行の ID が重複している")
        self.gate, self.mode, self.meta = gate, mode, dict(meta)
        self.meta["started_jst"] = now_jst()
        self.expected_ids = expected_ids
        self.rows: dict[str, dict] = {}
        self.pre = Checks()
        if mode == "gate":  # 検収に使った実行器を commit で特定できるようにする
            self.pre.eq("acceptance/ に未コミットの変更がない", False, self.meta.get("acceptance_dirty"))
        self.extra: dict = {}

    def row(self, row_id: str, status: str, **fields) -> None:
        if row_id in self.rows:
            raise RuntimeError(f"行が2度書かれた: {row_id}")
        self.rows[row_id] = {"id": row_id, "status": status, **fields}

    def finish(self, troubles: dict) -> dict:
        """troubles は {"runs", "case_timeout", "infra_error"} の件数。合否にかかわらず結果に必ず出す。"""
        if set(troubles) != {"runs", "case_timeout", "infra_error"} or any(type(v) is not int for v in troubles.values()):
            raise RuntimeError(f"時間切れと基盤の失敗の件数がそろっていない: {troubles}")
        for i in self.expected_ids:
            if i not in self.rows:
                self.row(i, NOT_RUN, note="結果が出ていない")
        counts: dict[str, int] = {PASS: 0, FAIL: 0, NOT_RUN: 0, SKIP: 0, UNEVALUATED: 0}
        for r in self.rows.values():
            counts[r["status"]] = counts.get(r["status"], 0) + 1
        unexpected = sorted(set(self.rows) - set(self.expected_ids))
        good = (counts[PASS] == len(self.expected_ids) == len(self.rows) and not unexpected
                and self.pre.items and not self.pre.failed)
        self.meta["ended_jst"] = now_jst()
        return {"schema": "n1.acceptance/v1", "gate": self.gate, "mode": self.mode,
                "mode_note": "試運転。ゲートの判定ではない" if self.mode == "trial" else "Day 5 の検収",
                "verdict": PASS if good else FAIL, "meta": self.meta, "expected_rows": len(self.expected_ids),
                "counts": counts, "run_troubles": troubles, "unexpected_rows": unexpected, "preconditions": self.pre.items,
                "rows": list(self.rows.values()), **self.extra}


def cell(v, width: int = 160) -> str:
    """表の1マス。制御文字や書式の文字は消し、縦棒は退避する。"""
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    s = "".join(c if unicodedata.category(c)[0] != "C" else " " for c in s).replace("|", "\\|")
    return s if len(s) <= width else s[: width - 1] + "…"


def table(head: list[str], rows: list[list]) -> list[str]:
    return ["| " + " | ".join(head) + " |", "|" + " --- |" * len(head),
            *("| " + " | ".join(cell(c) for c in r) + " |" for r in rows)]


def troubles_text(doc: dict) -> str:
    t = doc["run_troubles"]
    return f"case_timeout {t['case_timeout']} 件、infra_error {t['infra_error']} 件（worker の Run {t['runs']} 件）"


def markdown(doc: dict, body: list[str]) -> str:
    kind = "試運転" if doc["mode"] == "trial" else "検収"
    verdict = f"{doc['verdict']}（試運転の結果。ゲートの判定ではない）" if doc["mode"] == "trial" else doc["verdict"]
    m = doc["meta"]
    lines = [f"# {doc['gate']} の{kind}", "", *table(["項目", "値"], [
        ["結果", verdict],
        ["件数", "、".join(f"{k} {v}" for k, v in doc["counts"].items()) + f"（予定 {doc['expected_rows']}）"],
        ["時間切れと基盤の失敗", troubles_text(doc)],
        *[[k, v] for k, v in m.items() if k not in ("acceptance_sha256",)]]), "",
        "## 前提の照合", "", *table(["照合", "結果", "予定", "実測"], [
            [c["check"], PASS if c["ok"] else FAIL, c["planned"], c["observed"]] for c in doc["preconditions"]]), ""]
    return "\n".join(lines + body) + "\n"


def write(doc: dict, args, body: list[str]) -> int:
    check_outputs(args)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(doc, ensure_ascii=False, indent=1, default=str) + "\n", "utf-8")
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(markdown(doc, body), "utf-8")
    print(f"{doc['gate']} [{doc['mode_note']}] {doc['verdict']}: "
          + " ".join(f"{k}={v}" for k, v in doc["counts"].items()) + f" / 予定 {doc['expected_rows']} / {troubles_text(doc)}")
    for r in doc["rows"]:
        if r["status"] != PASS:
            print(" ", r["status"], r["id"], cell(r.get("note") or r.get("failed") or "", 300))
    for c in doc["preconditions"]:
        if not c["ok"]:
            print("  前提 FAIL", c["check"], cell(c["observed"], 300))
    return 0 if doc["verdict"] == PASS else 1


# ---------------------------------------------------------------- 実行結果の比較（製品の compare とは別に実装）

def observed_steps(case_result) -> list[dict]:
    out = []
    for s in case_result.steps:
        d = {"kind": s.kind}
        if s.kind == "return":
            d["value"] = s.value
        elif s.kind == "raise":
            d["exception"] = s.exception
        out.append(d)
    return out


def step_diffs(expected: list, observed: list) -> list:
    """$new:X は新しい ID を X に束縛する。$X.loan_id は束縛した値との一致を求める。型・キー・長さも照合する。"""
    diffs: list = []
    bound: dict = {}

    def walk(e, a, path):
        if isinstance(e, str) and e.startswith("$new:"):
            if not isinstance(a, str) or not a or a in bound.values() or e[5:] in bound:
                diffs.append([path, e, a])
            else:
                bound[e[5:]] = a
        elif isinstance(e, str) and e.startswith("$") and e.endswith(".loan_id"):
            if bound.get(e[1:-len(".loan_id")], object()) != a:
                diffs.append([path, e, a])
        elif isinstance(e, dict) and isinstance(a, dict) and set(e) == set(a):
            for k in e:
                walk(e[k], a[k], f"{path}.{k}")
        elif isinstance(e, list) and isinstance(a, list) and len(e) == len(a):
            for i, (x, y) in enumerate(zip(e, a)):
                walk(x, y, f"{path}[{i}]")
        elif type(e) is not type(a) or e != a:
            diffs.append([path, e, a])

    if len(expected) != len(observed):
        return [["steps", len(expected), len(observed)]]
    for i, (e, a) in enumerate(zip(expected, observed)):
        if e["kind"] != a["kind"]:
            diffs.append([f"[{i}].kind", e["kind"], a["kind"]])
        elif e["kind"] == "return":
            walk(e["value"], a.get("value"), f"[{i}].value")
        elif e["kind"] == "raise" and e["exception"] != a.get("exception"):
            diffs.append([f"[{i}].exception", e["exception"], a.get("exception")])
    return diffs
