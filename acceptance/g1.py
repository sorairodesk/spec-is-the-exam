"""G1：独立に作って封印した仕様と注釈で、ゲート規則 F01〜F14 を評価する。

安全装置（どれかが欠けると、置き場所に触れる前に止まる）:
  - `--mode gate` は、`--open-sealed` に候補の SHA をもう一度書き、日本時間で 2026-12-26 以後のときだけ動く。
  - `--mode trial` は、/tmp の下の合成データと `--ledger-file` だけを受け付ける。
  - 候補、規則の版、辞書の版は引数で明示する。

置き場所のパスは、結果の JSON・表・エラーのどれにも書かない。
G1 の PASS は「評価の手順がすべて再現できた」という意味で、適合率・再現率の高さは判定に使わない（設計 §8）。

例（Day 5）:
  python3 acceptance/g1.py --mode gate --candidate <40桁> --open-sealed <同じ40桁> --sealed <置き場所> \
      --ruleset F-2026.12.22-1 --dictionary D-2026.12.22-1 --out /tmp/n1-l7-x/g1.json --report /tmp/n1-l7-x/g1.md
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import stat
import sys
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
    names = sorted(p.name for p in folder.iterdir())
    ok = k.eq("ファイルの一覧", sorted([*ledger["files"], "SHA256SUMS"]), names)
    if not ok:
        return False
    k.eq("まとめのハッシュ", ledger["seal"], c.file_sha(folder / "SHA256SUMS"))
    want = "".join(f"{sha}  {name}\n" for name, sha in sorted(ledger["files"].items()))
    k.eq("SHA256SUMS の中身が台帳の表と同じ", hashlib.sha256(want.encode()).hexdigest(), c.file_sha(folder / "SHA256SUMS"))
    for name, sha in sorted(ledger["files"].items()):
        k.eq(f"ハッシュ {name}", sha, c.file_sha(folder / name))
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


def _tidy(s: str) -> str:
    return re.sub(r"\s", "", unicodedata.normalize("NFKC", s)).rstrip("。.!?;")


def sentences(spec: dict) -> set[str]:
    acs = [a.get("text", "") for a in spec.get("acceptance_criteria", [])]
    texts = [*spec.get("fields", {}).values(), *_strings(spec.get("out_of_scope", [])),
             *[r.get("text", "") for r in spec.get("requirements", [])], *acs,
             *_strings([{k: v for k, v in d.items() if k not in ("id", "op")} for d in spec.get("io_defs", [])]),
             *_strings([{k: v for k, v in d.items() if k not in ("id", "requirement", "requirements")}
                        for d in spec.get("tradeoff_items", [])]),
             *[s for d in spec.get("classes_def", []) for k, v in d.items() if "respons" in k for s in _strings(v)],
             (spec.get("revision") or {}).get("note") or ""]
    parts = [p for t in texts for p in re.split(r"[。！？\n]|(?<=[.!?;]) ", t)]
    return {t for p in [*parts, *acs] if (t := _tidy(p))}


def structured(spec: dict) -> set[str]:
    return {json.dumps({k: a[k]}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            for a in spec.get("acceptance_criteria", []) for k in ("given", "input", "expected") if a.get(k)}


def nonoverlap(sealed: dict[str, dict], dev: dict[str, dict], listing, declared) -> dict:
    hits = []
    all_s, all_i = set(), set()
    for name, spec in sorted(sealed.items()):
        s, i = sentences(spec), structured(spec)
        all_s |= s
        all_i |= i
        for dname, dspec in sorted(dev.items()):
            hits += [{"sealed": name, "dev": dname, "kind": "文", "text": t} for t in sorted(s & sentences(dspec))]
            hits += [{"sealed": name, "dev": dname, "kind": "構造化入力", "text": t} for t in sorted(i & structured(dspec))]
    listed = {_tidy(x) for x in _strings(listing)} | set(_strings(listing))
    mine = all_s | all_i
    found = {x for x in mine if x in listed or _tidy(x) in listed or hashlib.sha256(x.encode()).hexdigest() in listed}
    return {"declared": declared, "recomputed": [len(all_s), len(all_i)], "in_sealed_listing": f"{len(found)}/{len(mine)}",
            "dev_fixtures": sorted(dev), "overlaps": hits}


# ---------------------------------------------------------------- 本体

def evaluate(res: c.Result, folder: Path, ledger: dict, dev: dict[str, dict], ruleset: str, dictionary: str,
             keys: dict, phases: dict[str, str], gate) -> None:
    """`gate(spec, phase, ruleset, dictionary)` が GateResult を返す。"""
    if not check_hashes(res.pre, folder, ledger):
        res.extra["stopped"] = "ハッシュかファイルの一覧が台帳と違うので、中身を評価していない"
        return
    specs = sorted(n for n in ledger["files"] if re.fullmatch(r"spec-\d+\.json", n))
    judgements: list[dict] = []
    sealed: dict[str, dict] = {}
    unstable = []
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
            for rule in RULES:
                r = by_rule[rule]
                if r["status"] not in STATUSES:
                    raise ValueError(f"製品が知らない状態を返した: {rule} {r['status']}")
                judgements.append({"spec": name, "phase": phase, "rule": rule, "annotated": ann[rule],
                                   "observed": r["status"], "locations": r.get("locations")})
        except Exception as exc:  # 1件が読めなくても、残りは評価する
            res.pre.true(f"{name} を評価できた", False, reason(exc))
    res.pre.eq("2度目も同じ結果", [], unstable)
    res.pre.eq("判定の数", len(specs) * len(RULES), len(judgements))
    per_rule = {}
    for rule in RULES:
        mine = [j for j in judgements if j["rule"] == rule]
        k, m = c.Checks(), confusion(mine)
        pos = sum(j["annotated"] in POSITIVE for j in mine)
        neg = sum(j["annotated"] in NEGATIVE for j in mine)
        k.eq("判定がすべてそろった", len(specs), len(mine))
        k.true("陽性と陰性がある", pos and neg, f"陽性 {pos}、陰性 {neg}")
        k.eq("台帳の件数（陽性・陰性・na）", list(ledger["counts"].get(rule, ())), [pos, neg, m["na_annotated"]])
        k.eq("分母の合計", len(mine), sum(m[x] for x in ("TP", "FP", "FN", "TN", "na_annotated", "na_on_negative")))
        per_rule[rule] = m
        res.row(rule, k.status(), metrics=m, failed=k.failed)
    res.extra |= {"total": confusion(judgements), "judgements": judgements,
                  "misjudgements": [j for j in judgements if j["annotated"] != j["observed"]]}
    nonoverlap_row(res, folder, ledger, sealed, dev, len(specs))


def nonoverlap_row(res: c.Result, folder: Path, ledger: dict, sealed: dict, dev: dict, n_specs: int) -> None:
    """非重複の行。一致があれば「未評価」にして、漏洩（設計 §8 で未達）かどうかを人が決める。照合できなければ FAIL。"""
    k = c.Checks()
    try:
        listing = json.loads((folder / "nonoverlap.json").read_text("utf-8")) if "nonoverlap.json" in ledger["files"] else []
        no = nonoverlap(sealed, dev, listing, ledger["nonoverlap"])
    except Exception as exc:  # noqa: BLE001
        k.true("非重複を照合できた", False, reason(exc))
        res.row(NONOVERLAP, k.status(), failed=k.failed)
        return
    res.extra["nonoverlap"] = no
    k.eq("照合した仕様の数", n_specs, len(sealed))
    k.true("照合した開発用 fixture がある", dev, len(dev))
    if ledger["nonoverlap"]:
        k.eq("台帳の件数（文・構造化入力）", list(ledger["nonoverlap"]), no["recomputed"])
    status = k.status()
    if status == c.PASS and no["overlaps"]:
        status = c.UNEVALUATED
    res.row(NONOVERLAP, status, failed=k.failed,
            note="、".join(i["check"] for i in k.failed) or
            (f"一致が {len(no['overlaps'])} 件ある。漏洩かどうかを人が決める" if no["overlaps"] else ""))


def main() -> int:
    p = argparse.ArgumentParser(description="G1：封印した集合でゲート規則を評価する")
    c.add_common_args(p)
    p.add_argument("--sealed", type=Path, required=True, help="封印した集合の置き場所（結果には書かない）")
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
    if args.mode == "trial":
        check_trial(args.sealed, ledger, parse_ledger(c.git(args.src, "show", f"{LEDGER_COMMIT}:{LEDGER_PATH}")))
    phases = dict(x.partition("=")[::2] for x in args.phase_for)
    if len(phases) != len(args.phase_for) or set(phases) - set(ledger["files"]) or set(phases.values()) - {"p1", "p2"}:
        raise c.Refuse("--phase-for は、台帳にある仕様に1度ずつ、p1 か p2 で渡す")
    keys = {"rules": args.rules_key, "rule": args.rule_key, "status": args.status_key}
    meta |= {"ruleset_version": args.ruleset, "dictionary_version": args.dictionary, "seal_sha256": ledger["seal"],
             "ledger": "合成データの台帳" if args.ledger_file else f"{args.ledger_commit}:{LEDGER_PATH}",
             "image": "使わない（podman を起動しない）", "answer_key_version": "使わない（手作業の注釈と照合する）",
             "annotation_keys": keys, "phase_overrides": phases}
    c.use_product(args.src, args.data)
    from n1.specgate import parse, run_gate

    def gate(spec, phase, ruleset, dictionary):
        return run_gate(parse(spec), phase=phase, ruleset_version=ruleset, dictionary_version=dictionary)

    dev = {}
    for f in sorted((args.src / "materials/fixtures").rglob("*.json")):
        d = json.loads(f.read_text("utf-8"))
        if isinstance(d, dict) and d.get("schema") == "n1.spec/v1":
            dev[str(f.relative_to(args.src / "materials"))] = d
    res = c.Result("G1", args.mode, meta, ROWS)
    evaluate(res, args.sealed, ledger, dev, args.ruleset, args.dictionary, keys, phases, gate)
    doc = res.finish({"runs": 0, "case_timeout": 0, "infra_error": 0})  # podman を起動しない

    def line(name, m):
        return [name, *[m[x] for x in ("judged", "TP", "FP", "FN", "TN", "na_annotated", "na_on_positive", "na_on_negative",
                                       "exact_status")], m["precision"]["text"], m["recall"]["text"]]

    body = [doc.get("stopped", "")]
    if "total" in doc:
        no = doc.get("nonoverlap") or {"declared": None, "recomputed": None, "in_sealed_listing": None, "dev_fixtures": [],
                                       "overlaps": []}
        body = ["## 性能（PASS の条件ではない）", "", *c.table(
            ["規則", "判定", "TP", "FP", "FN", "TN", "注釈が N/A", "陽性で製品が N/A", "陰性で製品が N/A", "状態まで一致",
             "適合率", "再現率"],
            [line(r["id"], r["metrics"]) for r in doc["rows"] if "metrics" in r] + [line("総計", doc["total"])]), "",
            "陽性は flag と missing、陰性は pass。陽性なのに製品が N/A を返したものは FN に数えた。", "",
            "## 誤判定", "", *c.table(["仕様", "段階", "規則", "注釈", "製品", "位置"], [
                [j["spec"], j["phase"], j["rule"], j["annotated"], j["observed"], j["locations"]]
                for j in doc["misjudgements"]]), "",
            "## 開発用 fixture との非重複", "", *c.table(["項目", "値"], [
                ["台帳の件数（文・構造化入力）", no["declared"]], ["数え直した件数", no["recomputed"]],
                ["封印側の一覧にあった数", no["in_sealed_listing"]], ["照合した fixture", no["dev_fixtures"]],
                ["一致した数", len(no["overlaps"])], ["行の結果", next(r["status"] for r in doc["rows"] if r["id"] == NONOVERLAP)]]), "",
            *c.table(["仕様", "fixture", "種類", "一致した文"], [
                [h["sealed"], h["dev"], h["kind"], h["text"]] for h in no["overlaps"]])]
    return c.write(doc, args, body)


if __name__ == "__main__":
    raise SystemExit(main())
