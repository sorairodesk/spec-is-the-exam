"""G1：独立に作って封印した仕様と注釈で、ゲート規則 F01〜F14 を評価する。

安全装置（どれかが欠けると、置き場所に触れる前に止まる）:
  - `--mode gate` は、`--open-sealed` に候補の SHA をもう一度書き、日本時間で 2026-12-26 以後のときだけ動く。
  - `--mode trial` は、/tmp の下の合成データと `--ledger-file` だけを受け付ける。
  - 候補、規則の版、辞書の版は引数で明示する。版の照合と製品の試し実行は、置き場所に触れる前に済ませる。

公開してよいのは件数と、匿名の番号で示した誤判定だけ。置き場所のパス、仕様の名前、封印した文、仕様ごとの注釈や例外の文は、
結果の JSON・表・標準出力・エラーのどれにも書かず、`--private`（リポジトリの外、0700）の g1-private.json にだけ書く。
G1 の PASS は「評価の手順がすべて再現できた」という意味で、適合率・再現率の高さは判定に使わない（設計 §8）。

開発用の例と重なりのある仕様は、その仕様の判定をすべて除いてから指標を計算し、除いた件数を公開する（interfaces §9.15）。
注釈は仕様と規則の組に1つなので、重なった文だけを除くことはできない。除いたあとで陽性か陰性がなくなった規則は「未達」にする。

例（Day 5）:
  python3 acceptance/g1.py --mode gate --candidate <40桁> --open-sealed <同じ40桁> --sealed <置き場所> \
      --ruleset F-2026.12.22-1 --dictionary D-2026.12.22-1 --private /tmp/n1-l7-x/private \
      --out /tmp/n1-l7-x/g1.json --report /tmp/n1-l7-x/g1.md
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import stat
import sys
import traceback
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as c  # noqa: E402

LEDGER_COMMIT = "785c40ed35c1737a2443e2f81123f78135940d39"
LEDGER_PATH = "materials/g1-ledger.md"
SEAL_SHA = "53fb1d59f57e4959768f1ceef63bdc798d388e6f849d259babc0bf9d65a8e467"
OPEN_FROM = dt.date(2026, 12, 26)
RULES = [f"F{n:02d}" for n in range(1, 15)]
NONOVERLAP = "NONOVERLAP"
ROWS = [*RULES, NONOVERLAP]
POSITIVE, NEGATIVE = ("flag", "missing"), ("pass",)
STATUSES = (*POSITIVE, *NEGATIVE, "na")
PRIVATE_FILE = "g1-private.json"
UNKNOWN = "算出不能"  # 重なりを調べられず、除いた値を計算できない
UNMET = "未達"  # 重なりを除いたら、設計 §8 の「陽性・陰性があること」を満たさなくなった規則


# ---------------------------------------------------------------- 台帳

def parse_ledger(text: str) -> dict:
    files = {m[2]: m[1] for m in re.finditer(r"^\| `([0-9a-f]{64})` \| `([^`/]+)` \|$", text, re.M)}
    counts = {m[1]: tuple(int(x) for x in m.groups()[1:])
              for m in re.finditer(r"^\| (F\d\d) \| (\d+) \| (\d+) \| (\d+) \|$", text, re.M)}
    seal = re.search(r"まとめのハッシュ: `([0-9a-f]{64})`", text)
    n = re.search(r"正規化した文 (\d+)件、構造化入力 (\d+)件", text)
    if not files or not seal:
        raise c.Refuse("台帳からハッシュの表を読めない")
    return {"files": files, "counts": counts, "seal": seal[1], "nonoverlap": (int(n[1]), int(n[2])) if n else None}


def reason(exc: Exception) -> str:
    """例外の説明。OSError の文には置き場所のパスが入るので、種類と errno だけにする。"""
    return f"{type(exc).__name__} errno={exc.errno}" if isinstance(exc, OSError) else f"{type(exc).__name__}: {exc}"


def _open_dir(path: Path, parent_fd: int | None = None) -> int:
    """リンクをたどらずに開き、開いたものが本当に path にあることを確かめる。"""
    fd = os.open(path if parent_fd is None else path.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    if os.readlink(f"/proc/self/fd/{fd}") != str(path):
        os.close(fd)
        raise c.Refuse("--private の場所が、確かめている間に変わった")
    return fd


def check_private(args) -> int:
    """詳しい結果を書く非公開の一時領域。無ければ 0700 で作り、あれば自分の空の 0700 のディレクトリに限る。

    検査したディレクトリの記述子を返す。書き込みも同じ記述子で行うので、あとで名前を差し替えられても、別の場所には書かない。
    """
    d = args.private.absolute()
    if d != d.resolve() or not c.in_work_area(d / "x") or any(
            d.is_relative_to(x.resolve()) for x in (args.src, args.sealed, Path(__file__).resolve().parents[1])):
        raise c.Refuse("--private は /tmp/n1-l7-*/ の下で、リポジトリと置き場所の外にする（途中にリンクがあってもいけない）")
    try:
        d.parent.mkdir(parents=True, exist_ok=True)
        parent = _open_dir(d.parent)
        try:
            try:
                os.mkdir(d.name, 0o700, dir_fd=parent)
            except FileExistsError:
                pass
            fd = _open_dir(d, parent)
        finally:
            os.close(parent)
        st = os.fstat(fd)
        if stat.S_IMODE(st.st_mode) == 0o700 and st.st_uid == os.getuid() and not os.listdir(fd):
            return fd
        os.close(fd)
    except OSError as exc:
        raise c.Refuse(f"--private を安全に開けない（{reason(exc)}）") from None
    raise c.Refuse("--private は、自分だけが読める（0700）空のディレクトリにする")


def write_private(private_fd: int, detail: dict) -> None:
    fd = os.open(PRIVATE_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=private_fd)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"schema": "n1.acceptance-private/v1", "note": "公開しない", **detail}, f, ensure_ascii=False, indent=1, default=str)


def check_versions(src: Path, ruleset: str, dictionary: str, gate, dev: dict) -> None:
    """規則と辞書の版を公開の資産と照合し、開発用の仕様で製品が動くことまで確かめる。開封より前に呼ぶ。"""
    for name, key, want in (("ruleset.json", "ruleset_version", ruleset), ("ambiguity-dict.json", "dictionary_version", dictionary)):
        have = json.loads((src / "materials/rules" / name).read_text("utf-8")).get(key)
        if have != want:
            raise c.Refuse(f"{key} が公開の資産と違う（引数 {want!r}、資産 {have!r}）。封印した集合は開かない")
    if not dev:
        raise c.Refuse("開発用の仕様がない。封印した集合は開かない")
    for phase in ("p1", "p2"):
        try:
            got = gate(dev[min(dev)], phase, ruleset, dictionary)
        except Exception as exc:  # noqa: BLE001  ここは公開の仕様だけなので、文をそのまま出してよい
            raise c.Refuse(f"製品のゲートが開発用の仕様で動かない: {exc}。封印した集合は開かない") from None
        if (got.get("ruleset_version"), got.get("dictionary_version")) != (ruleset, dictionary):
            raise c.Refuse("製品のゲートが返した版が引数と違う。封印した集合は開かない")


def check_trial(folder: Path, ledger: dict, public: dict) -> None:
    """trial の入力が、封印した集合でもその写しでもないことを、中身を解釈する前に確かめる。"""
    real = folder.resolve()
    if folder.absolute() != real or not c.in_work_area(real) or not real.is_dir():
        raise c.Refuse("trial は /tmp/n1-l7-*/ の下の合成データだけを使う（途中にリンクがあってもいけない）")
    closed = {SEAL_SHA, public["seal"], *public["files"].values()}
    if {ledger["seal"], *ledger["files"].values()} & closed:
        raise c.Refuse("合成データの台帳に、封印した集合のハッシュが入っている")
    files = list(real.iterdir())
    for st in (f.lstat() for f in files):
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise c.Refuse("合成データの中に、リンクか通常のファイルでないものがある")
    if any(c.file_sha(f) in closed for f in files):  # 台帳を偽っても、写しそのものはここで止まる
        raise c.Refuse("合成データの中に、封印した集合と同じファイルがある")


def check_hashes(k: c.Checks, folder: Path, ledger: dict) -> bool:
    """中身を解釈する前に、ファイルの過不足とハッシュを調べる。読めないファイルも照合の失敗として残す。"""
    try:
        return _check_hashes(k, folder, ledger)
    except OSError as exc:
        return k.true("置き場所のファイルを読めた", False, reason(exc))


def _check_hashes(k: c.Checks, folder: Path, ledger: dict) -> bool:
    names, want_names = {p.name for p in folder.iterdir()}, {*ledger["files"], "SHA256SUMS"}
    k.eq("台帳にあって置き場所にないファイル", 0, len(want_names - names))
    k.eq("台帳にないファイル", 0, len(names - want_names))
    if k.failed:
        return False
    k.true("まとめのハッシュ", c.file_sha(folder / "SHA256SUMS") == ledger["seal"])
    want = "".join(f"{sha}  {name}\n" for name, sha in sorted(ledger["files"].items()))
    k.true("SHA256SUMS の中身が台帳の表と同じ", c.file_sha(folder / "SHA256SUMS") == hashlib.sha256(want.encode()).hexdigest())
    k.eq("ハッシュが台帳と違うファイル", 0, sum(c.file_sha(folder / name) != sha for name, sha in ledger["files"].items()))
    return not k.failed


# ---------------------------------------------------------------- 注釈

def read_annotation(doc, keys: dict) -> tuple[dict[str, str], str | None]:
    """注釈を {規則 ID: 状態} にそろえる。知らない形は推測せずに止める。

    受け付ける形：{<rules>: [{<rule>: "F01", <status>: "flag"}, …]} か {<rules>: {"F01": "flag" または {<status>: "flag"}}}。
    キー名は引数で変えられる。
    """
    body = doc.get(keys["rules"]) if isinstance(doc, dict) else None
    if isinstance(body, list):
        pairs = [(x[keys["rule"]], x[keys["status"]]) for x in body]
    elif isinstance(body, dict):
        pairs = [(r, x[keys["status"]] if isinstance(x, dict) else x) for r, x in body.items()]
    else:
        top = sorted(doc) if isinstance(doc, dict) else type(doc).__name__
        raise ValueError(f"注釈の形が想定と違う。最上位のキー: {top}")
    if sorted(r for r, _ in pairs) != RULES:
        raise ValueError("F01〜F14 が1件ずつそろっていない")
    bad = [(r, s) for r, s in pairs if s not in STATUSES]
    if bad:
        raise ValueError(f"知らない状態: {bad[:3]}")
    return dict(pairs), doc.get("phase")


def confusion(judgements: list[dict]) -> dict:
    """判定の表。陽性＝flag・missing、陰性＝pass。

    注釈が na のものは分母から外す。注釈が陽性なのに製品が na のものは見逃し（FN）に数える。注釈が陰性で製品が na の
    ものは TN に入れず、別の列（na_on_negative）に出す。どれも件数を隠さない。
    """
    n = {"TP": 0, "FP": 0, "FN": 0, "TN": 0, "na_annotated": 0, "na_on_positive": 0, "na_on_negative": 0}
    for j in judgements:
        want, got = j["annotated"], j["observed"]
        if want == "na":
            n["na_annotated"] += 1
        elif want in POSITIVE:
            n["TP" if got in POSITIVE else "FN"] += 1
            n["na_on_positive"] += got == "na"
        elif got == "na":
            n["na_on_negative"] += 1
        else:
            n["FP" if got in POSITIVE else "TN"] += 1

    def rate(num, den):
        return {"num": num, "den": den, "text": f"{num}/{den} = {num / den:.3f}" if den else "N/A（分母0）"}

    return {**n, "judged": len(judgements), "exact_status": sum(j["annotated"] == j["observed"] for j in judgements),
            "precision": rate(n["TP"], n["TP"] + n["FP"]), "recall": rate(n["TP"], n["TP"] + n["FN"])}


# ---------------------------------------------------------------- 非重複（台帳に書かれた手順）

def _strings(v) -> list[str]:
    if isinstance(v, str):
        return [v]
    if isinstance(v, dict):
        return [s for x in v.values() for s in _strings(x)]
    if isinstance(v, list):
        return [s for x in v for s in _strings(x)]
    return []


# 台帳には、文を分ける記号は書かれているが、その記号を前の文に残すか捨てるかは書かれていない。考えられる読み方を並べる。
# 照合は、どれか1つの読み方で集合の全体が完全に一致することを求める。文ごとに読み方を混ぜることと、記号を無視することはしない。
READINGS = {
    "英文の区切りだけ残す": r"[。！？\n]|(?<=[.!?;]) ",
    "区切りを捨てる": r"[。！？\n]|[.!?;] ",
    "区切りをすべて残す": r"(?<=[。！？])|\n|(?<=[.!?;]) ",
}
DEFAULT_READING = next(iter(READINGS))


def _tidy(s: str) -> str:
    """台帳に書かれた正規化。末尾の句読点は消さない。"""
    return re.sub(r"\s", "", unicodedata.normalize("NFKC", s))


def sentences(spec: dict, reading: str = DEFAULT_READING) -> set[str]:
    acs = [a.get("text", "") for a in spec.get("acceptance_criteria", [])]
    texts = [*spec.get("fields", {}).values(), *_strings(spec.get("out_of_scope", [])),
             *[r.get("text", "") for r in spec.get("requirements", [])], *acs,
             *_strings([{k: v for k, v in d.items() if k not in ("id", "op")} for d in spec.get("io_defs", [])]),
             *_strings([{k: v for k, v in d.items() if k not in ("id", "requirement", "requirements")}
                        for d in spec.get("tradeoff_items", [])]),
             *[s for d in spec.get("classes_def", []) for k, v in d.items() if "respons" in k for s in _strings(v)],
             (spec.get("revision") or {}).get("note") or ""]
    parts = [p for t in texts for p in re.split(READINGS[reading], t)]
    return {t for p in [*parts, *acs] if (t := _tidy(p))}


def structured(spec: dict) -> set[str]:
    return {json.dumps({k: a[k]}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            for a in spec.get("acceptance_criteria", []) for k in ("given", "input", "expected") if a.get(k)}


def listed_items(listing) -> tuple[set[str], set[str]]:
    """封印時の一覧から（文、構造化入力）を取り出す。項目とみなすのは、配列の中にある値だけ。

    構造化入力は、JSON 文字列でも、given・input・expected のどれか1つだけを持つ辞書のままでもよい。
    項目と見分けられない文字列は文に数えるので、知らない形の一覧は「余分」として照合に失敗する。
    """
    texts, inputs = set(), set()

    def one_input(v) -> bool:
        return isinstance(v, dict) and len(v) == 1 and next(iter(v)) in ("given", "input", "expected")

    def walk(v, in_list):
        if in_list and one_input(v):
            inputs.add(json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        elif isinstance(v, dict):
            for x in v.values():
                walk(x, in_list)
        elif isinstance(v, list):
            for x in v:
                walk(x, True)
        elif isinstance(v, str) and in_list:
            try:
                is_input = one_input(json.loads(v))
            except ValueError:
                is_input = False
            (inputs if is_input else texts).add(v)

    walk(listing, False)
    return texts, inputs


def overlaps(sealed: dict[str, dict], dev: dict[str, dict], readings=tuple(READINGS)) -> list[dict]:
    """開発用 fixture と完全に一致する文と構造化入力。両方を同じ読み方で分けて比べる。戻り値は公開しない。"""
    hits = []
    for name, spec in sorted(sealed.items()):
        for dname, dspec in sorted(dev.items()):
            same = set().union(*(sentences(spec, x) & sentences(dspec, x) for x in readings))
            hits += [{"sealed": name, "dev": dname, "kind": "文", "text": t} for t in sorted(same)]
            hits += [{"sealed": name, "dev": dname, "kind": "構造化入力", "text": t}
                     for t in sorted(structured(spec) & structured(dspec))]
    return hits


def recount(sealed: dict[str, dict], listing) -> dict:
    """文と構造化入力を数え直し、封印時の一覧との過不足を求める。戻り値は、読み方の名前と件数のほかは公開しない。

    readings は、一覧を過不足なく再現した読み方。1つもなければ、過不足が最も少ない読み方の数を返す。
    """
    all_i = set().union(*map(structured, sealed.values()))
    texts, inputs = listed_items(listing)
    theirs = {_tidy(x) for x in texts}
    mine = {x: set().union(*(sentences(s, x) for s in sealed.values())) for x in READINGS}
    best = min(READINGS, key=lambda x: len(mine[x] ^ theirs))
    return {"readings": [x for x in READINGS if mine[x] == theirs],
            "recomputed": [len(mine[best]), len(all_i)], "listed": [len(texts), len(inputs)],
            "missing": [sorted(mine[best] - theirs), sorted(all_i - inputs)],
            "extra": [sorted(theirs - mine[best]), sorted(inputs - all_i)]}


def _listing(folder: Path):
    return json.loads((folder / "nonoverlap.json").read_text("utf-8"))


# ---------------------------------------------------------------- 本体

def kind_of(j: dict) -> str:
    want, got = j["annotated"], j["observed"]
    if "na" in (want, got):
        return "N/A の違い"
    if (want in POSITIVE) == (got in POSITIVE):
        return "陽性どうしで状態が違う"
    return "見逃し" if want in POSITIVE else "誤検出"


def evaluate(res: c.Result, folder: Path, ledger: dict, dev: dict[str, dict], ruleset: str, dictionary: str,
             keys: dict, phases: dict[str, str], gate, detail: dict) -> None:
    """`gate(spec, phase, ruleset, dictionary)` が GateResult を返す。仕様ごとの内容は、公開しない detail にだけ入れる。"""
    if not check_hashes(res.pre, folder, ledger):
        res.extra["stopped"] = "ハッシュかファイルの一覧が台帳と違うので、中身を評価していない"
        return
    specs = sorted(n for n in ledger["files"] if re.fullmatch(r"spec-\d+\.json", n))
    sealed: dict[str, dict] = {}
    judgements, unstable, errors = [], [], []
    detail |= {"judgements": judgements, "unstable": unstable, "errors": errors}
    for name in specs:
        try:
            spec = json.loads((folder / name).read_text("utf-8"))
            sealed[name] = spec
            ann, phase = read_annotation(json.loads((folder / name.replace("spec", "annotation")).read_text("utf-8")), keys)
            if phase is None:
                phase = phases.get(name)
            elif phases.get(name, phase) != phase:
                raise ValueError(f"--phase-for {name}={phases[name]} が、注釈の段階 {phase} と違う")
            if phase not in ("p1", "p2"):
                raise ValueError(f"段階が決まらない。--phase-for {name}=p1 か p2 を渡す")
            got = gate(spec, phase, ruleset, dictionary)
            if c.canonical_bytes(got) != c.canonical_bytes(gate(spec, phase, ruleset, dictionary)):
                unstable.append(name)
            if sorted(r["rule_id"] for r in got["rules"]) != RULES:
                raise ValueError(f"製品の判定に F01〜F14 が1件ずつそろっていない: {[r['rule_id'] for r in got['rules']]}")
            by_rule = {r["rule_id"]: r for r in got["rules"]}
            bad = [r for r in RULES if by_rule[r]["status"] not in STATUSES]
            if bad:
                raise ValueError(f"製品が知らない状態を返した: {bad}")
            judgements += [{"spec": name, "phase": phase, "rule": r, "annotated": ann[r], "observed": by_rule[r]["status"],
                            "locations": by_rule[r].get("locations")} for r in RULES]
        except Exception as exc:  # noqa: BLE001  1件が読めなくても、残りは評価する
            errors.append({"spec": name, "error": reason(exc)})
    res.pre.eq("評価できなかった仕様の数", 0, len(errors))
    res.pre.eq("2度目の結果が違った仕様の数", 0, len(unstable))
    res.pre.eq("判定の数", len(specs) * len(RULES), len(judgements))
    try:
        readings = recount(sealed, _listing(folder))["readings"]
    except Exception:  # noqa: BLE001  理由は nonoverlap_row が記録する。読み方が決まらないときは、全部の読み方で重なりを探す
        readings = []
    try:
        hits = overlaps(sealed, dev, readings or tuple(READINGS))
    except Exception as exc:  # noqa: BLE001  重なりが分からなければ、除くべき分も分からないので、どの規則も PASS にしない
        hits = None
        detail["overlaps_error"] = reason(exc)
    dropped = {h["sealed"] for h in hits or ()}
    detail |= {"overlaps": hits, "excluded_specs": sorted(dropped)}
    kept = [j for j in judgements if j["spec"] not in dropped]

    def sides(js):
        return [sum(j["annotated"] in side for j in js) for side in (POSITIVE, NEGATIVE)]

    for rule in RULES:
        # 封印がそろっていることは除く前の数で、指標と分母は除いたあとの数で調べる
        every, mine = ([j for j in js if j["rule"] == rule] for js in (judgements, kept))
        k, m, before, after = c.Checks(), confusion(mine), sides(every), sides(mine)
        k.eq("判定がすべてそろった", len(specs), len(every))
        k.true("陽性と陰性がある", all(before), "陽性 {}、陰性 {}".format(*before))
        k.eq("台帳の件数（陽性・陰性・na）", list(ledger["counts"].get(rule, ())),
             [*before, sum(j["annotated"] == "na" for j in every)])
        k.eq("分母の合計", len(mine), sum(m[x] for x in ("TP", "FP", "FN", "TN", "na_annotated", "na_on_negative")))
        k.true("開発用の例との重なりを調べられた", hits is not None)
        unmet = k.status() == c.PASS and not all(after)
        # 重なりが分からなければ、除いた値は算出できない。除いていない値を、除いた値として出さない
        res.row(rule, UNMET if unmet else k.status(), metrics=m if hits is not None else None, failed=k.failed,
                excluded=len(every) - len(mine) if hits is not None else None,
                **({"note": "重なりを除くと 陽性 {}、陰性 {}".format(*after)} if unmet else {}))
    # 番号は規則と種類の順に振る。仕様の順が番号に残らず、番号から仕様をたどれるのは detail だけになる
    wrong = sorted((j for j in kept if j["annotated"] != j["observed"]), key=lambda j: (j["rule"], kind_of(j)))
    detail["misjudgements"] = [{"no": n, **j} for n, j in enumerate(wrong, 1)]
    res.extra |= {"total": confusion(kept) if hits is not None else None,
                  "excluded": None if hits is None else {
                      "overlaps": [sum(h["kind"] == x for h in hits) for x in ("文", "構造化入力")],
                      "specs": len(dropped), "judged": len(judgements) - len(kept),
                      "unmet_rules": [r for r in RULES if res.rows[r]["status"] == UNMET]},
                  "misjudgements": [{"no": n, "rule": j["rule"], "kind": kind_of(j)} for n, j in enumerate(wrong, 1)]
                  if hits is not None else None}
    nonoverlap_row(res, folder, ledger, sealed, dev, len(specs), detail)


def nonoverlap_row(res: c.Result, folder: Path, ledger: dict, sealed: dict, dev: dict, n_specs: int, detail: dict) -> None:
    """非重複の行。封印時の一覧と、数え直した集合が過不足なく同じことが必須。照合できなければ FAIL。

    一致があっても、その分は evaluate が除いて件数を公開するので、照合が通れば PASS にする（interfaces §9.15）。
    """
    k = c.Checks()
    k.true("開発用の例との重なりを調べられた", detail["overlaps"] is not None)
    try:
        no = recount(sealed, _listing(folder))
    except Exception as exc:  # noqa: BLE001
        detail["nonoverlap_error"] = reason(exc)
        k.true("非重複を照合できた", False, type(exc).__name__)
        res.row(NONOVERLAP, k.status(), failed=k.failed)
        return
    detail["nonoverlap"] = no
    k.eq("照合した仕様の数", n_specs, len(sealed))
    k.true("照合した開発用 fixture がある", dev, len(dev))
    k.eq("台帳の件数（文・構造化入力）", list(ledger["nonoverlap"] or ()), no["recomputed"])
    k.eq("封印時の一覧に足りない数（文・構造化入力）", [0, 0], [len(x) for x in no["missing"]])
    k.eq("封印時の一覧で余分な数（文・構造化入力）", [0, 0], [len(x) for x in no["extra"]])
    res.extra["nonoverlap"] = {"declared": ledger["nonoverlap"], "recomputed": no["recomputed"], "listed": no["listed"],
                               "missing": [len(x) for x in no["missing"]], "extra": [len(x) for x in no["extra"]],
                               "readings": no["readings"], "dev_fixtures": sorted(dev)}
    res.row(NONOVERLAP, k.status(), failed=k.failed, note="、".join(i["check"] for i in k.failed))


def main() -> int:
    p = argparse.ArgumentParser(description="G1：封印した集合でゲート規則を評価する")
    c.add_common_args(p)
    p.add_argument("--sealed", type=Path, required=True, help="封印した集合の置き場所（結果には書かない）")
    p.add_argument("--private", type=Path, required=True,
                   help="詳しい結果を書く非公開の領域。/tmp/n1-l7-*/ の下で、まだ無いか、空の 0700 のディレクトリ")
    p.add_argument("--open-sealed", help="開封の明示。候補の SHA をもう一度書く（gate のとき必須）")
    p.add_argument("--ruleset", required=True)
    p.add_argument("--dictionary", required=True)
    p.add_argument("--ledger-commit", default=LEDGER_COMMIT)
    p.add_argument("--ledger-file", type=Path, help="合成データの台帳（trial だけ）")
    p.add_argument("--rules-key", default="rules")
    p.add_argument("--rule-key", default="rule_id")
    p.add_argument("--status-key", default="status")
    p.add_argument("--phase-for", action="append", default=[], metavar="spec-01.json=p1")
    p.add_argument("--data", type=Path, default=Path("/tmp/n1-l7-acceptance/g1-data"))
    args = p.parse_args()
    if args.mode == "gate":
        if args.open_sealed != args.candidate:
            raise c.Refuse("--open-sealed に候補の SHA を書いていない。封印した集合は開かない")
        if dt.datetime.now(c.JST).date() < OPEN_FROM:
            raise c.Refuse(f"{OPEN_FROM} より前には開封しない")
        if args.ledger_file:
            raise c.Refuse("gate では、台帳は Git の commit から読む")
    elif not args.ledger_file:
        raise c.Refuse("trial は合成データと --ledger-file だけを使う")
    c.check_outputs(args)
    meta = c.pin_candidate(args.src, args.candidate)
    text = args.ledger_file.read_text("utf-8") if args.ledger_file \
        else c.git(args.src, "show", f"{args.ledger_commit}:{LEDGER_PATH}")
    ledger = parse_ledger(text)
    if args.mode == "gate" and ledger["seal"] != SEAL_SHA:
        raise c.Refuse("台帳のまとめのハッシュが、STATUS のゲート表に書かれた値と違う")
    c.use_product(args.src, args.data)
    from n1.specgate import parse, run_gate

    def gate(spec, phase, ruleset, dictionary):
        return run_gate(parse(spec), phase=phase, ruleset_version=ruleset, dictionary_version=dictionary)

    dev = {}
    for f in sorted((args.src / "materials/fixtures").rglob("*.json")):
        d = json.loads(f.read_text("utf-8"))
        if isinstance(d, dict) and d.get("schema") == "n1.spec/v1":
            dev[str(f.relative_to(args.src / "materials"))] = d
    check_versions(args.src, args.ruleset, args.dictionary, gate, dev)
    if args.mode == "trial":
        check_trial(args.sealed, ledger, parse_ledger(c.git(args.src, "show", f"{LEDGER_COMMIT}:{LEDGER_PATH}")))
    phases = dict(x.partition("=")[::2] for x in args.phase_for)
    if len(phases) != len(args.phase_for) or set(phases) - set(ledger["files"]) or set(phases.values()) - {"p1", "p2"}:
        raise c.Refuse("--phase-for は、台帳にある仕様に1度ずつ、p1 か p2 で渡す")
    keys = {"rules": args.rules_key, "rule": args.rule_key, "status": args.status_key}
    meta |= {"ruleset_version": args.ruleset, "dictionary_version": args.dictionary, "seal_sha256": ledger["seal"],
             "ledger": "合成データの台帳" if args.ledger_file else f"{args.ledger_commit}:{LEDGER_PATH}",
             "image": "使わない（podman を起動しない）", "answer_key_version": "使わない（手作業の注釈と照合する）",
             "annotation_keys": keys, "phase_overrides": len(phases)}
    private_fd = check_private(args)
    res, detail = c.Result("G1", args.mode, meta, ROWS), {}
    try:
        evaluate(res, args.sealed, ledger, dev, args.ruleset, args.dictionary, keys, phases, gate, detail)
    except Exception as exc:  # noqa: BLE001  例外の文と行の内容に封印した文が入りうるので、標準エラーには型だけを出す
        detail["crash"] = traceback.format_exc()
        raise c.Refuse(f"評価の途中で止まった（{type(exc).__name__}）。詳細は --private にだけ書いた") from None
    finally:
        write_private(private_fd, detail)
        os.close(private_fd)
    doc = res.finish({"runs": 0, "case_timeout": 0, "infra_error": 0})  # podman を起動しない

    def line(name, m):
        if m is None:
            return [name, *[UNKNOWN] * 11]
        return [name, *[m[x] for x in ("judged", "TP", "FP", "FN", "TN", "na_annotated", "na_on_positive", "na_on_negative",
                                       "exact_status")], m["precision"]["text"], m["recall"]["text"]]

    body = [doc.get("stopped", "")]
    if "total" in doc:
        no = doc.get("nonoverlap") or dict.fromkeys(
            ("declared", "recomputed", "listed", "missing", "extra", "readings", "dev_fixtures"))
        ex = doc["excluded"] or dict.fromkeys(("overlaps", "specs", "judged", "unmet_rules"), UNKNOWN)
        body = ["## 性能（PASS の条件ではない。開発用の例と重なった仕様を除いた値）", "", *c.table(
            ["規則", "判定", "TP", "FP", "FN", "TN", "注釈が N/A", "陽性で製品が N/A", "陰性で製品が N/A", "状態まで一致",
             "適合率", "再現率"],
            [line(r["id"], r["metrics"]) for r in doc["rows"] if "metrics" in r] + [line("総計", doc["total"])]), "",
            "陽性は flag と missing、陰性は pass。陽性なのに製品が N/A を返したものは FN に数えた。", "",
            "## 誤判定（番号は匿名。仕様との対応は公開しない）", "", *c.table(["番号", "規則", "種類"], [
                [j["no"], j["rule"], j["kind"]] for j in doc["misjudgements"]]
                if doc["misjudgements"] is not None else [[UNKNOWN] * 3]), "",
            "## 開発用 fixture との非重複", "", *c.table(["項目", "値"], [
                ["台帳の件数（文・構造化入力）", no["declared"]], ["数え直した件数", no["recomputed"]],
                ["封印時の一覧の件数", no["listed"]], ["一覧に足りない数", no["missing"]], ["一覧で余分な数", no["extra"]],
                ["一覧を再現した文の分け方（台帳に、区切りの記号を残すかどうかの記載がない）", no["readings"]],
                ["照合した fixture", no["dev_fixtures"]], ["fixture と一致した数（文・構造化入力。仕様と fixture の組ごとの延べ数）", ex["overlaps"]],
                ["一致があって除いた仕様の数", ex["specs"]], ["除いた判定の数", ex["judged"]],
                ["除いた結果、未達になった規則", ex["unmet_rules"]],
                ["行の結果", next(r["status"] for r in doc["rows"] if r["id"] == NONOVERLAP)]])]
    return c.write(doc, args, body)


if __name__ == "__main__":
    raise SystemExit(main())
