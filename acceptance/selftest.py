"""検収の実行器が、誤りをちゃんと FAIL にするかを調べる。合成データだけを使い、封印した集合は使わない。

  python3 acceptance/selftest.py --candidate <40桁> [--image-digest sha256:<64桁>]

podman は、--image-digest を渡したときだけ使う。
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import http.server
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import unittest.mock
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as c  # noqa: E402
import g1  # noqa: E402
import g4  # noqa: E402
import g6  # noqa: E402
import g6_class  # noqa: E402
import g6_readings  # noqa: E402
import preflight  # noqa: E402
import serve_shifted  # noqa: E402

HERE = Path(__file__).resolve().parent
SRC = HERE.parent
CANDIDATE = ""
IMAGE = ""
QUIET = {"runs": 0, "case_timeout": 0, "infra_error": 0}


class StepDiffs(unittest.TestCase):
    loan = {"type": "LoanRecord", "loan_id": "$new:L1", "days": 1}

    def diff(self, expected, observed):
        return bool(c.step_diffs(expected, observed))

    def test_match(self):
        want = [{"kind": "return", "value": self.loan}, {"kind": "return", "value": ["$L1.loan_id"]}]
        got = [{"kind": "return", "value": {**self.loan, "loan_id": "x"}}, {"kind": "return", "value": ["x"]}]
        self.assertFalse(self.diff(want, got))
        got[1]["value"] = ["y"]
        self.assertTrue(self.diff(want, got))

    def test_mismatch(self):
        for want, got in (
                ([{"kind": "raise", "exception": "ZeroPeriod"}], [{"kind": "raise", "exception": "OtherException:X"}]),
                ([{"kind": "raise", "exception": "ZeroPeriod"}], [{"kind": "return", "value": None}]),
                ([{"kind": "return", "value": 1}], [{"kind": "return", "value": True}]),
                ([{"kind": "return", "value": [1]}], [{"kind": "return", "value": [1, 2]}]),
                ([{"kind": "return", "value": {"a": 1}}], [{"kind": "return", "value": {"a": 1, "b": 2}}]),
                ([{"kind": "state"}], [])):
            self.assertTrue(self.diff(want, got), (want, got))


class ResultRules(unittest.TestCase):
    def verdict(self, rows, pre=True):
        r = c.Result("X", "trial", {}, ["a", "b"])
        r.pre.true("前提", pre)
        for i, s in rows:
            r.row(i, s)
        return r.finish(QUIET)["verdict"]

    def test_troubles_are_required(self):
        """時間切れと基盤の失敗の件数を渡さないと、結果を作れない。"""
        r = c.Result("X", "trial", {}, ["a"])
        for bad in ({}, {"runs": 1, "case_timeout": 0}, {**QUIET, "case_timeout": None}):
            with self.assertRaises(RuntimeError):
                r.finish(bad)
        doc = r.finish({"runs": 3, "case_timeout": 2, "infra_error": 1})
        self.assertIn("case_timeout 2 件、infra_error 1 件（worker の Run 3 件）", c.markdown(doc, []))

    def test_types_are_compared_deeply(self):
        for a, b in (([1], [True]), ({"a": [1]}, {"a": [1.0]}), ({1: "x"}, {True: "x"}), ([0], [False]), ((1,), [1]), ({1}, {True})):
            k = c.Checks()
            k.eq("型", a, b)
            self.assertEqual(k.status(), c.FAIL, (a, b))
        self.assertTrue(c.same({"a": [1, None, "x"]}, {"a": [1, None, "x"]}))

    def test_only_all_pass(self):
        self.assertEqual(self.verdict([("a", c.PASS), ("b", c.PASS)]), c.PASS)
        self.assertEqual(self.verdict([("a", c.PASS)]), c.FAIL)
        self.assertEqual(self.verdict([("a", c.PASS), ("b", c.SKIP)]), c.FAIL)
        self.assertEqual(self.verdict([("a", c.PASS), ("b", c.UNEVALUATED)]), c.FAIL)
        self.assertEqual(self.verdict([("a", c.PASS), ("b", c.PASS), ("z", c.PASS)]), c.FAIL)
        self.assertEqual(self.verdict([("a", c.PASS), ("b", c.PASS)], pre=False), c.FAIL)
        self.assertEqual(self.verdict([]), c.FAIL)

    def test_no_check_is_not_pass(self):
        self.assertEqual(c.Checks().status(), c.NOT_RUN)

    def test_gate_needs_committed_acceptance(self):
        for dirty, want in ((False, c.PASS), (True, c.FAIL), (None, c.FAIL)):
            r = c.Result("X", "gate", {} if dirty is None else {"acceptance_dirty": dirty}, ["a"])
            r.pre.true("前提", True)
            r.row("a", c.PASS)
            self.assertEqual(r.finish(QUIET)["verdict"], want)


class Outputs(unittest.TestCase):
    """結果の書き込み先。製品・期待値・封印した集合・ほかのファイルを上書きしないこと。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="n1-l7-out-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.dir)

    def allowed(self, out, report=None, **kw):
        try:
            c.check_outputs(argparse.Namespace(src=kw.pop("src", SRC), out=Path(out), report=report and Path(report), **kw))
        except SystemExit as exc:
            self.assertEqual(exc.code, 2)
            return False
        return True

    def test_places(self):
        self.assertTrue(self.allowed(self.dir / "a.json", self.dir / "a.md"))
        self.assertTrue(self.allowed(self.dir / "a.json", HERE.parent / "docs/reports/acceptance-zz.md"))
        for bad in (HERE.parent / "docs/reports/acceptance-zz.json", SRC / "materials/expected/g4/g4.json", HERE.parent / "docs/reports/other.json", "/tmp/a.json", "/tmp/n1-l7-a.json",
                    self.dir / "../x/a.json", self.dir / "a.txt", Path.home() / "a.json"):
            self.assertFalse(self.allowed(bad), bad)
        self.assertFalse(self.allowed(self.dir / "a.json", self.dir / "a.json"))
        self.assertFalse(self.allowed(self.dir / "set/a.json", sealed=self.dir / "set"))
        self.assertFalse(self.allowed(self.dir / "src/a.json", src=self.dir / "src"))

    def test_report_is_checked_like_the_json(self):
        """表の置き場所も、封印の中と、候補の作業ツリーの docs/reports 以外では拒否する。"""
        out, report = self.dir / "a.json", HERE.parent / "docs/reports/acceptance-zz.md"
        self.assertTrue(self.allowed(out, report, src=self.dir / "src", sealed=self.dir / "set"), "候補が別の作業ツリー")
        for sealed in (HERE.parent, HERE.parent / "docs", HERE.parent / "docs/reports"):
            self.assertFalse(self.allowed(out, report, sealed=sealed), sealed)
        for src in (HERE.parent.parent, HERE.parent / "docs", HERE.parent / "docs/reports"):
            self.assertFalse(self.allowed(out, report, src=src), src)
        self.assertFalse(self.allowed(out, self.dir / "set/a.md", sealed=self.dir / "set"))
        self.assertFalse(self.allowed(out, self.dir / "src/a.md", src=self.dir / "src"))
        self.assertFalse(self.allowed(out, self.dir / "src/docs/reports/acceptance-zz.md", src=self.dir / "src"))

    def test_existing_files_and_links(self):
        f = self.dir / "a.json"
        f.write_text('{"cases": []}', "utf-8")
        self.assertFalse(self.allowed(f), "ほかのファイル")
        f.write_text(json.dumps({"schema": "n1.acceptance/v1"}, indent=1), "utf-8")
        self.assertTrue(self.allowed(f), "前の結果は上書きしてよい")
        (self.dir / "hard.json").hardlink_to(f)
        self.assertFalse(self.allowed(self.dir / "hard.json"))
        (self.dir / "soft.json").symlink_to(self.dir / "none.json")
        self.assertFalse(self.allowed(self.dir / "soft.json"))
        (self.dir / "away").symlink_to(SRC / "materials")
        self.assertFalse(self.allowed(self.dir / "away/new.json"))


class G1Metrics(unittest.TestCase):
    def test_confusion(self):
        pairs = [("flag", "flag"), ("missing", "flag"), ("flag", "pass"), ("flag", "na"), ("pass", "missing"),
                 ("pass", "pass"), ("pass", "na"), ("na", "pass")]
        m = g1.confusion([{"annotated": a, "observed": o} for a, o in pairs])
        self.assertEqual([m[x] for x in ("TP", "FP", "FN", "TN", "na_annotated", "na_on_positive", "na_on_negative")],
                         [2, 1, 2, 1, 1, 1, 1])
        self.assertEqual(m["precision"]["text"], "2/3 = 0.667")
        self.assertEqual(m["recall"]["text"], "2/4 = 0.500")
        self.assertEqual(g1.confusion([])["precision"]["text"], "N/A（分母0）")


def copy_candidate(dest: Path):
    """候補の写しを dest に作り、その中で git を動かす関数を返す。"""
    subprocess.run(["git", "clone", "-q", "--shared", "--no-checkout", str(SRC), str(dest)], check=True)

    def git(*a):
        return subprocess.run(["git", "-C", str(dest), "-c", "user.name=selftest", "-c", "user.email=selftest@invalid", *a],
                              check=True, capture_output=True, text=True).stdout.strip()
    git("checkout", "-q", "--detach", CANDIDATE)
    return git


class G1Synthetic(unittest.TestCase):
    """開発用 fixture と G2 の固定した期待値から、小さな合成の「封印」を作る。

    封印の中身が開発用の fixture そのものなので、候補の写しの側で、開発用の仕様を別のものに差し替える。
    """

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="n1-l7-g1-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.dir)
        self.set = self.dir / "set"
        self.set.mkdir()
        self.src = self.dir / "src"
        self.git = copy_candidate(self.src)
        self.use_dev()
        mat = SRC / "materials"
        self.counts = {r: [0, 0, 0] for r in g1.RULES}
        for n in (1, 2, 3):
            shutil.copy(mat / f"fixtures/dev/spec-{n}.json", self.set / f"spec-0{n}.json")
            rules = []
            for r in g1.RULES:
                e = json.loads((mat / f"expected/g2/G2-{r}-dev{n}.json").read_text("utf-8"))
                s = e["expected"]["status"]
                rules.append({"rule_id": r, "status": s})
                self.counts[r][0 if s in g1.POSITIVE else 2 if s == "na" else 1] += 1
                self.versions = (e["ruleset_version"], e["dictionary_version"])
            (self.set / f"annotation-0{n}.json").write_text(json.dumps({"phase": e["phase"], "rules": rules}), "utf-8")
        specs = [json.loads((self.set / f"spec-0{n}.json").read_text("utf-8")) for n in (1, 2, 3)]
        self.listing = {"note": "合成の一覧", "sentences": sorted(set().union(*map(g1.sentences, specs))),
                        "structured": sorted(set().union(*map(g1.structured, specs)))}
        self.sizes = (len(self.listing["sentences"]), len(self.listing["structured"]))
        self.write_listing(self.listing)

    def use_dev(self, *sentences, specs=()):
        """写しの開発用の仕様を、重ならない1件（sentences を渡せば、その文だけが重なる）と specs に替えて commit する。"""
        for f in (self.src / "materials/fixtures").rglob("*.json"):
            if json.loads(f.read_text("utf-8")).get("schema") == "n1.spec/v1":
                f.unlink()
        own = {"schema": "n1.spec/v1", "fields": {"purpose": "。".join(["自己テストだけにある文", *sentences])}}
        for n, d in enumerate([own, *specs]):
            (self.src / f"materials/fixtures/dev/own-{n}.json").write_text(json.dumps(d, ensure_ascii=False), "utf-8")
        self.git("add", "-A", "materials/fixtures")
        self.git("commit", "-q", "-m", "test: 開発用の仕様を差し替えた写し")
        self.candidate = self.git("rev-parse", "HEAD")

    def spec(self, n):
        return json.loads((self.set / f"spec-0{n}.json").read_text("utf-8"))

    def write_listing(self, listing):
        (self.set / "nonoverlap.json").write_text(json.dumps(listing, ensure_ascii=False), "utf-8")
        self.seal()

    def seal(self):
        files = {p.name: c.file_sha(p) for p in sorted(self.set.iterdir()) if p.name != "SHA256SUMS"}
        sums = "".join(f"{s}  {n}\n" for n, s in sorted(files.items()))
        (self.set / "SHA256SUMS").write_text(sums, "utf-8")
        (self.dir / "ledger.md").write_text("\n".join([
            f"- まとめのハッシュ: `{hashlib.sha256(sums.encode()).hexdigest()}`",
            f"- 正規化した文 {self.sizes[0]}件、構造化入力 {self.sizes[1]}件",
            *[f"| `{s}` | `{n}` |" for n, s in files.items()],
            *[f"| {r} | {a} | {b} | {n} |" for r, (a, b, n) in self.counts.items()]]) + "\n", "utf-8")

    def run_g1(self, *extra, mode="trial", ledger=True, sealed=None, private=None, versions=None):
        self.private = private or Path(tempfile.mkdtemp(prefix="private-", dir=self.dir))
        ruleset, dictionary = versions or self.versions
        args = [sys.executable, "-B", str(HERE / "g1.py"), "--src", str(self.src), "--candidate", self.candidate, "--mode", mode,
                "--sealed", str(sealed or self.set), "--ruleset", ruleset, "--dictionary", dictionary,
                "--private", str(self.private),
                "--out", str(self.dir / "out.json"), "--report", str(self.dir / "out.md"),
                "--data", str(self.dir / "data"), *extra]
        if ledger:
            args += ["--ledger-file", str(self.dir / "ledger.md")]
        p = subprocess.run(args, capture_output=True, text=True)
        out = self.dir / "out.json"
        return p, json.loads(out.read_text("utf-8")) if out.exists() else None

    def detail(self) -> dict:
        return json.loads((self.private / "g1-private.json").read_text("utf-8"))

    def public(self, p) -> str:
        """だれでも読めるものすべて（標準出力、標準エラー、JSON、表）。"""
        return p.stdout + p.stderr + "".join(
            (self.dir / n).read_text("utf-8") for n in ("out.json", "out.md") if (self.dir / n).exists())

    def assertNoLeak(self, p):
        text = self.public(p)
        flat = "".join(text.split())
        found = [s for s in (str(self.set), "spec-0", "annotation-0", '"judgements"', '"annotated"', '"locations"') if s in text]
        # 「なし」のような短い語は、表の文言と区別できないので見ない
        found += [s for s in self.listing["sentences"] if len(s) >= 8 and s in flat]
        found += [s for s in self.listing["structured"] if s in text or json.dumps(s, ensure_ascii=False)[1:-1] in text]
        self.assertEqual(found[:3], [])

    def test_agreement(self):
        p, doc = self.run_g1()
        self.assertIsNotNone(doc, p.stderr)
        self.assertEqual(doc["total"]["judged"], 42)
        self.assertEqual((doc["total"]["FP"], doc["total"]["FN"], doc["misjudgements"]), (0, 0, []))
        self.assertEqual(doc["excluded"], {"overlaps": [0, 0], "specs": 0, "judged": 0, "unmet_rules": []})
        self.assertEqual((doc["nonoverlap"]["missing"], doc["nonoverlap"]["extra"]), ([0, 0], [0, 0]))
        self.assertEqual(len(self.detail()["judgements"]), 42)
        self.assertEqual((self.private / "g1-private.json").stat().st_mode & 0o777, 0o600)
        self.assertNoLeak(p)
        status = {r["id"]: r["status"] for r in doc["rows"]}
        self.assertEqual(status.pop(g1.NONOVERLAP), c.PASS)
        self.assertEqual({r: s for r, s in status.items() if s != c.PASS}, dict.fromkeys(self.lacking(), c.FAIL),
                         "重なりと関係なく足りない規則は、未達ではなく FAIL")

    def lacking(self, *dropped):
        """仕様 dropped を除くと、陽性か陰性が1件もなくなる規則。"""
        left = [json.loads((self.set / f"annotation-0{n}.json").read_text("utf-8"))["rules"] for n in (1, 2, 3) if n not in dropped]
        seen = {r: [x["status"] for rules in left for x in rules if x["rule_id"] == r] for r in g1.RULES}
        return {r for r, s in seen.items() if not set(s) & {"flag", "missing"} or "pass" not in s}

    def test_overlap_is_excluded_and_counted(self):
        """重なりのある仕様の判定だけを除き、件数を公開する。足りなくなった規則は未達、ほかは PASS のまま。"""
        only = {n: min(t for t in g1.sentences(self.spec(n)) if len(t) >= 8
                       and not any(t in g1.sentences(self.spec(m)) for m in (1, 2, 3) if m != n)) for n in (1, 2, 3)}
        seen = set()
        for n, text in only.items():
            self.use_dev(text)
            p, doc = self.run_g1()
            unmet = self.lacking(n) - self.lacking()
            self.assertEqual(doc["excluded"], {"overlaps": [1, 0], "specs": 1, "judged": 14, "unmet_rules": sorted(unmet)})
            self.assertEqual(doc["total"]["judged"], 28)
            status = {r["id"]: r["status"] for r in doc["rows"]}
            self.assertEqual({r for r, s in status.items() if s == "未達"}, unmet)
            self.assertEqual({r for r, s in status.items() if s == c.PASS}, {*g1.RULES, g1.NONOVERLAP} - self.lacking(n) - self.lacking())
            self.assertEqual((doc["verdict"], self.detail()["excluded_specs"]), (c.FAIL, [f"spec-0{n}.json"]))
            self.assertIn("| 一致があって除いた仕様の数 | 1 |", (self.dir / "out.md").read_text("utf-8"))
            self.assertNoLeak(p)
            seen |= {"未達"} if unmet else set()
            seen |= {c.PASS} & {status[r] for r in g1.RULES}
        self.assertEqual(seen, {"未達", c.PASS}, "足りなくなる規則と、足りたままの規則の両方を通す")

    def test_overlapping_structured_input_is_excluded(self):
        """文が違っても、構造化入力が一致すれば除く。"""
        others = set().union(*(g1.structured(self.spec(n)) for n in (2, 3)))
        text = min(t for t in g1.structured(self.spec(1)) if t not in others)
        self.use_dev(specs=[{"schema": "n1.spec/v1", "acceptance_criteria": [{"id": "Z1", "text": "自己テストの条件", **json.loads(text)}]}])
        _, doc = self.run_g1()
        self.assertEqual((doc["excluded"]["overlaps"], doc["excluded"]["specs"], doc["total"]["judged"]), ([0, 1], 1, 28))

    def test_everything_overlaps(self):
        """全部が重なったら、分母0のまま未達にし、合格にしない。誤判定も除いた分は出さない。"""
        self.use_dev(specs=[self.spec(n) for n in (1, 2, 3)])
        p, doc = self.run_g1()
        self.assertEqual((doc["verdict"], doc["total"]["judged"], doc["excluded"]["specs"], doc["misjudgements"]), (c.FAIL, 0, 3, []))
        self.assertTrue(min(doc["excluded"]["overlaps"]))
        self.assertEqual(set(doc["excluded"]["unmet_rules"]), set(g1.RULES) - self.lacking())
        self.assertNoLeak(p)

    def test_unknown_overlap_is_not_pass(self):
        """重なりを調べられなければ、除くべき分が分からないので、どの行も PASS にしない。"""
        res, detail = c.Result("G1", "trial", {}, g1.ROWS), {}
        ledger = g1.parse_ledger((self.dir / "ledger.md").read_text("utf-8"))

        def gate(spec, phase, *_):
            return {"rules": [{"rule_id": r, "status": "pass"} for r in g1.RULES]}
        with unittest.mock.patch.object(g1, "overlaps", side_effect=ValueError("himitsu")):
            g1.evaluate(res, self.set, ledger, {"x": {}}, "r", "d", {"rules": "rules", "rule": "rule_id", "status": "status"}, {}, gate, detail)
        self.assertEqual({r["status"] for r in res.rows.values()}, {c.FAIL})
        self.assertIsNone(res.extra["excluded"])
        self.assertNotIn("himitsu", json.dumps([res.rows, res.extra], ensure_ascii=False, default=str))
        self.assertEqual([(res.rows[r]["metrics"], res.rows[r]["excluded"]) for r in g1.RULES], [(None, None)] * 14)
        self.assertEqual((res.extra["total"], res.extra["misjudgements"]), (None, None), "除いていない値を、除いた値として出さない")

    def test_unknown_overlap_is_shown_as_unknown(self):
        """重なりを調べられないときの表。性能の行はどれも算出不能で、数を1つも出さない。"""
        args = ["g1.py", "--src", str(self.src), "--candidate", self.candidate, "--mode", "trial", "--sealed", str(self.set),
                "--ruleset", self.versions[0], "--dictionary", self.versions[1], "--ledger-file", str(self.dir / "ledger.md"),
                "--private", str(self.dir / "fresh"), "--out", str(self.dir / "out.json"), "--report", str(self.dir / "out.md"),
                "--data", str(self.dir / "data")]
        code = ("import sys; sys.path.insert(0, %r); import g1\n"
                "def boom(*a): raise ValueError('himitsu')\n"
                "g1.overlaps = boom; sys.argv = %r; sys.exit(g1.main())" % (str(HERE), args))
        p = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True)
        self.assertEqual(p.returncode, 1, p.stderr[-300:])
        text = (self.dir / "out.md").read_text("utf-8")
        rows = [x for x in text.split("## 性能")[1].split("## 誤判定")[0].splitlines() if x.startswith(("| F", "| 合計"))]
        self.assertGreaterEqual(len(rows), 14)
        for x in rows:
            self.assertEqual(set(x.strip("| ").split(" | ")[1:]), {g1.UNKNOWN}, x)
        self.assertNotIn("himitsu", text + p.stdout + p.stderr)

    def test_wrong_annotation_is_reported(self):
        f = self.set / "annotation-01.json"
        d = json.loads(f.read_text("utf-8"))
        old = d["rules"][0]["status"]
        d["rules"][0]["status"] = "flag" if old == "pass" else "pass"
        f.write_text(json.dumps(d), "utf-8")
        self.seal()
        p, doc = self.run_g1()
        self.assertEqual([(set(j), j["no"], j["rule"]) for j in doc["misjudgements"]], [({"no", "rule", "kind"}, 1, "F01")])
        self.assertEqual([(j["no"], j["spec"], j["rule"]) for j in self.detail()["misjudgements"]], [(1, "spec-01.json", "F01")])
        self.assertNoLeak(p)
        self.assertEqual(doc["total"]["FN"] + doc["total"]["FP"], 1)
        self.assertEqual({r["id"]: r["status"] for r in doc["rows"]}["F01"], c.FAIL, "台帳の件数と違う")

    def test_tampering_stops(self):
        with (self.set / "spec-02.json").open("a") as f:
            f.write("\n")
        p, doc = self.run_g1()
        self.assertEqual((p.returncode, doc["verdict"], doc["counts"][c.NOT_RUN]), (1, c.FAIL, 15))
        self.assertNotIn("total", doc)
        self.assertNoLeak(p)

    def test_extra_file_stops(self):
        (self.set / "extra.txt").write_text("x")
        p, doc = self.run_g1()
        self.assertIn("stopped", doc)
        self.assertNotIn("extra.txt", self.public(p))

    def test_unknown_annotation_shape(self):
        for bad in ({"himitsu-key": []}, {"phase": "p1", "rules": [
                {"rule_id": r, "status": "himitsu-value"} for r in g1.RULES]}):
            (self.set / "annotation-03.json").write_text(json.dumps(bad), "utf-8")
            self.seal()
            p, doc = self.run_g1()
            self.assertEqual((doc["verdict"], doc["total"]["judged"]), (c.FAIL, 28))
            self.assertNotIn("himitsu", self.public(p))
            self.assertIn("himitsu", json.dumps(self.detail()["errors"]))
            self.assertNoLeak(p)

    def test_listing_must_match(self):
        """封印時の一覧と、数え直した集合に過不足があれば FAIL。"""
        def row(change):
            d = json.loads(json.dumps(self.listing))
            change(d)
            self.write_listing(d)
            p, doc = self.run_g1()
            self.assertNoLeak(p)
            return {r["id"]: r["status"] for r in doc["rows"]}[g1.NONOVERLAP]
        self.assertEqual(row(lambda d: None), c.PASS)
        self.assertEqual(row(lambda d: d["sentences"].pop()), c.FAIL, "文が足りない")
        self.assertEqual(row(lambda d: d["structured"].pop()), c.FAIL, "構造化入力が足りない")
        self.assertEqual(row(lambda d: d["sentences"].append("一覧だけにある文")), c.FAIL, "文が余分")
        self.assertEqual(row(lambda d: d["structured"].append('{"input":{"zz":1}}')), c.FAIL, "構造化入力が余分")
        self.assertEqual(row(lambda d: d.update(structured=[json.loads(x) for x in d["structured"]])), c.PASS,
                         "構造化入力は辞書のままでもよい")
        (self.set / "nonoverlap.json").unlink()
        self.seal()
        _, doc = self.run_g1()
        self.assertEqual({r["id"]: r["status"] for r in doc["rows"]}[g1.NONOVERLAP], c.FAIL, "一覧がない")

    def test_listing_keeps_punctuation(self):
        """文の終わりの記号が違う一覧は通さない。分け方は、集合の全体で1つにそろっていなければならない。"""
        d = self.spec(1)
        d["fields"]["purpose"] += "\nSave! Keep. End"
        (self.set / "spec-01.json").write_text(json.dumps(d, ensure_ascii=False), "utf-8")
        specs = [self.spec(n) for n in (1, 2, 3)]

        def row(items):
            self.sizes = (len(items), len(self.listing["structured"]))
            self.write_listing({**self.listing, "sentences": sorted(items)})
            _, doc = self.run_g1()
            return {r["id"]: r["status"] for r in doc["rows"]}[g1.NONOVERLAP], doc["nonoverlap"]["readings"]
        for name in g1.READINGS:
            self.assertEqual(row(set().union(*(g1.sentences(x, name) for x in specs))), (c.PASS, [name]))
        kept = set().union(*map(g1.sentences, specs))
        self.assertLessEqual({"Save!", "Keep.", "End"}, kept)
        for old, new in (("Save!", "Save?"), ("Save!", "Save!!"), ("Save!", "Save"), ("Keep.", "Keep"), ("End", "End.")):
            self.assertEqual(row(kept - {old} | {new}), (c.FAIL, []), (old, new))

    def test_overlap_keeps_punctuation(self):
        """記号だけが違う文は、開発用の例との重なりに数えない。"""
        def hits(a, b):
            return [h["text"] for h in g1.overlaps({"s": {"fields": {"purpose": a}}}, {"d": {"fields": {"purpose": b}}})]
        self.assertEqual(hits("Save!", "Save?"), [])
        self.assertEqual(hits("Save!", "Save!!"), [])
        self.assertEqual(hits("Save!", "Save!"), ["Save!"])

    def test_versions_are_checked_before_opening(self):
        """規則と辞書の版が公開の資産と違えば、置き場所に触れる前に止まる。"""
        for versions in (("F-0", self.versions[1]), (self.versions[0], "D-0")):
            self.refused(versions=versions)
            p, doc = self.run_g1(versions=versions, sealed=self.dir / "none")  # 実在しない置き場所より先に版で止まる
            self.assertEqual((p.returncode, doc), (2, None))
            self.assertIn("封印した集合は開かない", p.stderr)

    def test_private_place(self):
        """詳しい結果の置き場所は、リポジトリと封印の外の、空の 0700 に限る。"""
        loose, used = self.dir / "loose", self.dir / "used"
        loose.mkdir()
        loose.chmod(0o755)
        used.mkdir(mode=0o700)
        (used / "x").write_text("x")
        (self.dir / "alias").symlink_to(self.dir / "fresh")
        for bad in (loose, used, self.dir / "alias", self.set / "p", HERE.parent / "docs/reports/p", Path("/tmp/p-n1-l7")):
            self.refused(private=bad)
            self.assertFalse((bad / "g1-private.json").exists())
        _, doc = self.run_g1(private=self.dir / "fresh")
        self.assertIsNotNone(doc)
        self.assertEqual((self.dir / "fresh").stat().st_mode & 0o777, 0o700)

    def test_private_place_is_not_swapped(self):
        """検査のあとで名前を差し替えられても、検査したディレクトリにだけ書く。"""
        place, moved = self.dir / "fresh", self.dir / "moved"
        for swap in (lambda: place.mkdir(mode=0o755), lambda: place.symlink_to(self.set)):
            fd = g1.check_private(argparse.Namespace(private=place, src=self.src, sealed=self.set))
            place.rename(moved)
            swap()
            g1.write_private(fd, {"x": 1})
            g1.os.close(fd)
            self.assertFalse((place / g1.PRIVATE_FILE).exists())
            self.assertEqual((moved / g1.PRIVATE_FILE).stat().st_mode & 0o777, 0o600)
            place.unlink() if place.is_symlink() else place.rmdir()
            shutil.rmtree(moved)

    def test_crash_does_not_print_contents(self):
        """評価の外側で落ちても、例外の文を公開側に出さない。"""
        args = ["g1.py", "--src", str(SRC), "--candidate", CANDIDATE, "--mode", "trial", "--sealed", str(self.set),
                "--ruleset", self.versions[0], "--dictionary", self.versions[1], "--ledger-file", str(self.dir / "ledger.md"),
                "--private", str(self.dir / "fresh"), "--out", str(self.dir / "out.json"), "--data", str(self.dir / "data")]
        code = ("import sys; sys.path.insert(0, %r); import g1\n"
                "def boom(*a): raise ValueError('himitsu')\n"
                "g1.nonoverlap_row = boom; sys.argv = %r; g1.main()" % (str(HERE), args))
        p = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True)
        self.assertEqual((p.returncode, (self.dir / "out.json").exists()), (2, False), p.stderr[-300:])
        self.assertNotIn("himitsu", p.stdout + p.stderr)
        self.assertIn("himitsu", (self.dir / "fresh/g1-private.json").read_text("utf-8"))

    def test_broken_listing_still_reports(self):
        (self.set / "nonoverlap.json").write_text("{", "utf-8")
        self.seal()
        _, doc = self.run_g1()
        self.assertEqual({r["id"]: r["status"] for r in doc["rows"]}[g1.NONOVERLAP], c.FAIL)
        self.assertEqual(doc["total"]["judged"], 42)

    def test_public_ledger(self):
        """公開の台帳（ハッシュと件数だけ）を、実行器が読めること。"""
        d = g1.parse_ledger(c.git(SRC, "show", f"{g1.LEDGER_COMMIT}:{g1.LEDGER_PATH}"))
        self.assertEqual((len(d["files"]), d["seal"], d["nonoverlap"]), (14, g1.SEAL_SHA, (146, 46)))
        self.assertEqual(sorted(d["counts"]), g1.RULES)
        self.assertEqual([sum(x) for x in zip(*d["counts"].values())], [31, 53, 0])

    def test_guards(self):
        """gate の安全装置。実在しない置き場所を渡し、触れる前に止まることを見る。"""
        missing = self.dir / "none"
        for extra in ((), ("--open-sealed", "0" * 40)):
            p, doc = self.run_g1(*extra, mode="gate", ledger=False, sealed=missing)
            self.assertEqual((p.returncode, doc), (2, None))
            self.assertIn("封印した集合は開かない", p.stderr)
        p, doc = self.run_g1(ledger=False)
        self.assertEqual((p.returncode, doc), (2, None))
        p, doc = self.run_g1(sealed=Path("/var/none"))
        self.assertEqual((p.returncode, doc), (2, None))

    def refused(self, *extra, **kw):
        p, doc = self.run_g1(*extra, **kw)
        self.assertEqual((p.returncode, doc), (2, None), p.stderr[-500:])
        self.assertIn("REFUSED", p.stderr)

    def test_trial_refuses_sealed_hashes(self):
        """公開の台帳のハッシュを合成の台帳に写すと、封印した集合を trial で開けてしまう。"""
        public = g1.parse_ledger(c.git(SRC, "show", f"{g1.LEDGER_COMMIT}:{g1.LEDGER_PATH}"))
        f = self.dir / "ledger.md"
        text = f.read_text("utf-8")
        f.write_text(text + f"| `{next(iter(public['files'].values()))}` | `spec-09.json` |\n", "utf-8")
        self.refused()

    def test_trial_refuses_links(self):
        (self.dir / "link").symlink_to(self.set)
        self.refused(sealed=self.dir / "link")
        kept = self.dir / "kept.json"
        (self.set / "spec-01.json").rename(kept)
        (self.set / "spec-01.json").symlink_to(kept)
        self.refused()
        (self.set / "spec-01.json").unlink()
        (self.set / "spec-01.json").hardlink_to(kept)
        self.refused()

    def test_phase_conflict(self):
        """段階の指定が注釈と違うとき、黙ってどちらかを使わない。"""
        self.refused("--phase-for", "spec-77.json=p1")
        self.refused("--phase-for", "spec-01.json=p3")
        real = json.loads((self.set / "annotation-01.json").read_text("utf-8"))["phase"]
        _, doc = self.run_g1("--phase-for", "spec-01.json=" + ("p2" if real == "p1" else "p1"))
        self.assertEqual((doc["verdict"], doc["total"]["judged"]), (c.FAIL, 28))

    def test_duplicated_product_rule(self):
        """製品が同じ規則を2度返したら、その仕様の判定を数えない。"""
        def gate(spec, phase, *_):
            return {"rules": [{"rule_id": r, "status": "pass"} for r in [*g1.RULES, "F01"]]}
        res = c.Result("G1", "trial", {}, g1.ROWS)
        ledger = g1.parse_ledger((self.dir / "ledger.md").read_text("utf-8"))
        keys = {"rules": "rules", "rule": "rule_id", "status": "status"}
        detail = {}
        g1.evaluate(res, self.set, ledger, {}, "r", "d", keys, {}, gate, detail)
        self.assertEqual((len(detail["judgements"]), len(detail["errors"])), (0, 3))
        self.assertEqual(res.finish(QUIET)["verdict"], c.FAIL)

    def test_unreadable_folder_hides_path(self):
        """置き場所を読めないとき、パスを出さずに照合の失敗として残す。"""
        k = c.Checks()
        self.assertFalse(g1.check_hashes(k, self.dir / "secret-place", {"files": {}, "seal": ""}))
        self.assertEqual(k.status(), c.FAIL)
        self.assertNotIn("secret-place", json.dumps(k.items, ensure_ascii=False, default=str))


class Broken(unittest.TestCase):
    """候補の写しを /tmp に作り、わざと壊して commit し、G2・G4 が FAIL になることを見る。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="n1-l7-broken-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.dir)
        self.src = self.dir / "src"
        self.git = copy_candidate(self.src)

    def edit(self, rel, change):
        f = self.src / rel
        d = json.loads(f.read_text("utf-8"))
        change(d)
        f.write_text(json.dumps(d, ensure_ascii=False, indent=2), "utf-8")

    def run_gate(self, name, *extra, candidate=None):
        if candidate is None:
            self.git("commit", "-qam", "test: わざと壊した写し")
            candidate = self.git("rev-parse", "HEAD")
        out = self.dir / "out.json"
        p = subprocess.run([sys.executable, "-B", str(HERE / f"{name}.py"), "--src", str(self.src), "--candidate", candidate,
                            "--mode", "trial", "--out", str(out), "--data", str(self.dir / "data"), *extra],
                           capture_output=True, text=True)
        return p, json.loads(out.read_text("utf-8")) if out.exists() else None

    def bad(self, doc):
        return {r["id"]: r["status"] for r in doc["rows"] if r["status"] != c.PASS}

    def test_g2_uncommitted_change_is_refused(self):
        self.edit("materials/expected/g2/G2-F01-dev1.json", lambda d: d["expected"].update(status="na"))
        p, doc = self.run_gate("g2", candidate=CANDIDATE)
        self.assertEqual((p.returncode, doc), (2, None), p.stderr[-500:])

    def test_g2_short_sha_is_refused(self):
        p, doc = self.run_gate("g2", candidate=CANDIDATE[:12])
        self.assertEqual((p.returncode, doc), (2, None))

    def test_g2_changed_expectation(self):
        """期待値を索引ごと書き換えて commit しても、固定 commit との差分で見つかる。"""
        rel = "materials/expected/g2/G2-F01-dev1.json"
        self.edit(rel, lambda d: d["expected"].update(status="na"))
        sha = c.canonical_sha(json.loads((self.src / rel).read_text("utf-8")))

        def reindex(d):
            next(e for e in d["cases"] if e["case_id"] == "G2-F01-dev1")["sha256"] = sha
        self.edit("materials/expected/g2/index.v2.json", reindex)
        p, doc = self.run_gate("g2")
        self.assertEqual((p.returncode, doc["verdict"], self.bad(doc)), (1, c.FAIL, {"G2-F01-dev1": c.FAIL}))
        self.assertEqual(sum(not x["ok"] for x in doc["preconditions"]), 2, "差分と索引のハッシュ")

    def test_g2_missing_case(self):
        self.edit("materials/expected/g2/index.v2.json", lambda d: d["cases"].pop())
        _, doc = self.run_gate("g2")
        self.assertEqual((doc["verdict"], doc["counts"][c.NOT_RUN], len(doc["rows"])), (c.FAIL, 1, 57))

    def test_g2_wrong_product(self):
        """製品が常に pass を返すと、期待が pass でない規則の行だけが FAIL になる。"""
        f = self.src / "src/n1/specgate/__init__.py"
        f.write_text(f.read_text("utf-8") + "\n_orig_run_gate = run_gate\n\n\ndef run_gate(*a, **k):\n"
                     "    r = _orig_run_gate(*a, **k)\n    for x in r['rules']:\n        x['status'] = 'pass'\n    return r\n", "utf-8")
        _, doc = self.run_gate("g2")
        want = set()
        for r in g1.RULES:
            for n in (1, 2, 3):
                e = json.loads((SRC / f"materials/expected/g2/G2-{r}-dev{n}.json").read_text("utf-8"))
                want |= {e["case_id"]} if e["expected"]["status"] != "pass" else set()
        self.assertTrue(want)
        self.assertEqual((doc["verdict"], set(self.bad(doc))), (c.FAIL, want))

    def test_g4_without_image(self):
        """イメージがなければ、1行も PASS にしない。"""
        _, doc = self.run_gate("g4", "--image-digest", "sha256:" + "0" * 64, candidate=CANDIDATE)
        self.assertEqual((doc["verdict"], doc["counts"][c.PASS], len(self.bad(doc))), (c.FAIL, 0, 5))

    def test_g4_changed_expectation(self):
        def change(d):
            row = next(r for r in d["rows"] if r["g4_id"] == "G4-3")
            row["q2_score"] = 1 - row["q2_score"]
        self.edit("materials/expected/g4/g4.json", change)
        _, doc = self.run_gate("g4", "--image-digest", IMAGE or "sha256:" + "0" * 64)
        self.assertEqual(doc["verdict"], c.FAIL)
        self.assertFalse(next(x for x in doc["preconditions"] if "差分" in x["check"])["ok"])
        if IMAGE:  # 実際に隔離 worker で動かし、壊した行だけが外れることを見る
            self.assertEqual(self.bad(doc), {"G4-3": c.FAIL})


class G4Projection(unittest.TestCase):
    def test_project(self):
        steps = [{"kind": "raise", "exception": "ZeroPeriod"},
                 {"kind": "return", "value": [{"copy_id": "B02"}, {"copy_id": "B01"}]},
                 {"kind": "return", "value": {"days": 0}}]
        for p, want in (({"kind": "outcome", "step": 0}, ["ZeroPeriod"]), ({"kind": "outcome", "step": 1}, ["success"]),
                        ({"kind": "copy_ids", "step": 1}, ["B02", "B01"]), ({"kind": "field", "step": 2, "field": "days"}, [0]),
                        ({"kind": "outcome_count", "outcome_step": 0, "count_step": 1}, ["ZeroPeriod", 2])):
            self.assertEqual(g4.project(steps, p), want)
        with self.assertRaises(ValueError):
            g4.project(steps, {"kind": "unknown"})

    def test_script_must_be_the_fixed_one(self):
        """worker に渡した台本が、行の台本と違うものでは合格にしない。"""
        fixed = {"case_id": "MUT-1-YES", "steps": [{"op": "borrow", "n": 1}]}
        self.assertTrue(g4.same_script([{"case_id": "other"}, dict(fixed)], "MUT-1-YES", fixed))
        for sent in ([], [{"case_id": "other", "steps": fixed["steps"]}], [fixed, fixed], [{**fixed, "steps": []}],
                     [{**fixed, "steps": [{"op": "borrow", "n": True}]}]):
            self.assertFalse(g4.same_script(sent, "MUT-1-YES", fixed), sent)

    def test_timeouts_are_not_retried(self):
        """製品の再実行を切って Run を頼み、初回の時間切れを件数に残すこと。"""
        mat = SRC / "materials"
        row = json.loads((mat / "expected/g4/g4.json").read_text("utf-8"))["rows"][0]
        asked = []

        def run_cases(**kw):
            asked.append(kw.get("retry_timeouts"))
            return argparse.Namespace(status="ok", infra_reason=None, cases=[argparse.Namespace(outcome="case_timeout")])

        def build_quiz_pair(files, template, *, runner, run_prefix):
            for more in ({}, {"retry_timeouts": True}):  # 製品が自分で True を渡しても切る
                runner(run_meta=argparse.Namespace(run_id=run_prefix), case_scripts=[], **more)

        mutation = argparse.Namespace(QuizPair=dict, build_quiz_pair=build_quiz_pair, directory_reader=lambda m: None, score_q123=None,
                                      load_template=lambda d, r: argparse.Namespace(ac_id=row["ac_id"]))
        out = {"runs": []}
        with unittest.mock.patch.dict(sys.modules, {"n1": argparse.Namespace(), "n1.mutation": mutation,
                                                    "n1.runner": argparse.Namespace(run_cases=run_cases)}):
            g4.run_row(mat, row, "p", "sha256:x", c.Checks(), out)
        self.assertEqual(asked, [False, False])
        self.assertEqual(g4.troubles([out]), {"runs": 2, "case_timeout": 2, "infra_error": 0})

    def test_troubles(self):
        rows = [{"runs": [{"case_timeout": 2, "status": "ok"}, {"case_timeout": 0, "status": "infra_error"}]}, {}]
        self.assertEqual(g4.troubles(rows), {"runs": 2, "case_timeout": 2, "infra_error": 1})


class FakeReadings:
    """§9.16・§9.18 のとおりに動く、1本の答案の代わり。bug を渡すと、その1か所だけが決まりと違う。"""

    BUGS = ("閲覧を記録しない", "開くたびに閲覧の時刻が変わる", "閲覧者が学生", "分類の前に読了できる", "分類の前に読了のフォームがある",
            "分類のあともフォームがない", "読了が2行になる", "読了のあともフォームが残る", "最初の分数を出す", "分数を上書きする",
            "再送で増える", "同じIDの違う本文を通す", "600を超える分数を通す", "長い分数で500", "読了の分数を無視する", "欄なしを0にする",
            "学生が記録できる", "学生の要求を断るが書く", "revisionが進む", "点が変わる", "分類が変わる", "確定のあとは断る",
            "学生の画面に分数", "学生のJSONに分数", "学生のJSONに閲覧の時刻", "学生の画面に入口", "確定のあとだけ学生に分数", "学生の画面が開かない",
            "初めて開くと点が変わる", "初めて開くとrevisionが進む", "開き直すと点が変わる", "再送を500で返す", "再送を409で断る",
            "再送の応答が最初の分数", "学生のJSONに読了の有無", "学生の画面に閲覧の有無", "確定のあとの記録だけ学生に印",
            "分数の欄がない", "分数の欄が隠し欄", "分数の欄が読み取り専用", "分数の欄が無効", "口頭だけ分数の欄がない",
            "分数の欄が見えない要素の中", "初回閲覧の直後だけ学生に印")

    def __init__(self, bug=None):
        assert bug is None or bug in self.BUGS, bug
        self.bug, self.name, self.att, self.state, self.rev, self.value = bug, "合成", "a", "READY", 7, 50
        self.stu = argparse.Namespace(get=self.student_get, post=lambda path, form: self.post("stu", form))
        self.prof = argparse.Namespace(get=self.staff_get, post=lambda path, form: self.post("prof", form))
        self.s, self.seen, self.tick, self.after_final = self, {}, 0, False
        self.db =sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            "CREATE TABLE attempts(attempt_id, course_id); CREATE TABLE enrollments(course_id, user_id, role);"
            "CREATE TABLE professor_views(attempt_id, professor_id, first_viewed_at_utc);"
            "CREATE TABLE professor_readings(reading_id, attempt_id, professor_id, kind, minutes, recorded_at_utc);"
            "CREATE TABLE grades(attempt_id, state); CREATE TABLE m8_results(attempt_id, v);"
            "CREATE TABLE m9_classifications(attempt_id, category);"
            "INSERT INTO attempts VALUES ('a','k'); INSERT INTO enrollments VALUES ('k','prof','professor'),('k','stu','student');")

    def q(self, sql, *params):
        return [dict(x) for x in self.db.execute(sql, params)]

    def grade(self):
        return {"total": self.value}

    def classified(self):
        return bool(self.q("SELECT * FROM m9_classifications"))

    def minutes(self, kind):
        got = [r["minutes"] for r in self.q("SELECT * FROM professor_readings WHERE kind=? ORDER BY rowid", kind)]
        return "" if not got else got[0 if self.bug == "最初の分数を出す" else -1]

    def student_get(self, path):
        if self.bug == "学生の画面が開かない":
            return 500, ""
        view, shown = self.q("SELECT * FROM professor_views"), self.minutes("oral")
        if path == "/ui/attempts/a":
            late = self.bug == "確定のあとだけ学生に分数" and self.state == "FINAL"
            marked = (self.bug == "学生の画面に閲覧の有無" and view) or (self.bug == "確定のあとの記録だけ学生に印" and self.after_final)
            # 要求 ID は、製品と同じく開くたびに変わる
            return 200, f'<p>7 of 10</p><input type="hidden" name="request_id" value="ui-{uuid.uuid4().hex}">' + (
                f"<p>{shown} min</p>" if self.bug == "学生の画面に分数" or late else "") + (
                '<a href="/ui/roster/a/reading">x</a>' if self.bug == "学生の画面に入口" else "") + ("<p>Opened</p>" if marked else "")
        return 200, {"state": self.state, "first_viewed_at_utc": "2026-12-23T00:00:00Z", **({"x": [{"spent": shown}]} if self.bug == "学生のJSONに分数" else {}),
                     **({"seen": view[0]["first_viewed_at_utc"]} if self.bug == "学生のJSONに閲覧の時刻" and view else {}),
                     **({"professor_read": bool(self.q("SELECT * FROM professor_readings WHERE kind='read'"))}
                        if self.bug == "学生のJSONに読了の有無" else {}),
                     # 教授が開き直すと消える印
                     **({"opened": True} if self.bug == "初回閲覧の直後だけ学生に印" and self.tick == 1 else {})}

    def minutes_field(self, kind, first=False):
        """分数の入力欄。first なら最後ではなく最初の分数を出す。"""
        attrs = {"分数の欄が隠し欄": 'type="hidden"', "分数の欄が読み取り専用": 'type="number" readonly',
                 "分数の欄が無効": 'type="number" disabled'}.get(self.bug, 'type="number"')
        if kind == "read" or self.bug == "分数の欄がない" or (self.bug == "口頭だけ分数の欄がない" and kind == "oral"):
            return ""
        value = self.q("SELECT minutes FROM professor_readings WHERE kind=? ORDER BY rowid", kind)[0]["minutes"] if first else self.minutes(kind)
        field = f'<input {attrs} name="minutes" value="{value}">'
        return f"<div hidden>{field}</div>" if self.bug == "分数の欄が見えない要素の中" else field

    def staff_get(self, path, stale=False):
        self.tick += 1
        at = f"2026-12-23T01:02:{self.tick:02d}Z"
        if self.bug != "閲覧を記録しない" and not self.q("SELECT * FROM professor_views"):
            self.db.execute("INSERT INTO professor_views VALUES ('a',?,?)", ("stu" if self.bug == "閲覧者が学生" else "prof", at))
            self.value += self.bug == "初めて開くと点が変わる"
            self.rev += self.bug == "初めて開くとrevisionが進む"
        elif self.bug == "開き直すと点が変わる" and not self.classified():
            self.value += 1
        if self.bug == "開くたびに閲覧の時刻が変わる":
            self.db.execute("UPDATE professor_views SET first_viewed_at_utc=?", (at,))
        done = self.q("SELECT * FROM professor_readings WHERE kind='read'")
        kinds = ["prep", "oral"] + ["read"] * (
            (self.classified() and (not done or self.bug == "読了のあともフォームが残る"))
            or (not self.classified() and self.bug == "分類の前に読了のフォームがある"))
        if self.bug == "分類のあともフォームがない":
            kinds = []
        return 200, "<!doctype html>" + "".join(
            f'<form method="post" action="/ui/roster/a/reading"><input type="hidden" name="request_id" value="p{self.tick}-{k}">'
            f'<input type="hidden" name="kind" value="{k}">'
            + self.minutes_field(k, stale and k == "prep") + "<button>Go</button></form>"
            for k in kinds)

    def post(self, who, form):
        kind, text, rid, bug = form["kind"], form.get("minutes"), form["request_id"], self.bug
        if who == "stu" and bug != "学生が記録できる":
            if bug == "学生の要求を断るが書く":
                self.add(who, kind, 5)
            return 403, {}
        if kind not in ("read", "prep", "oral"):
            return 422, {}
        if text is None and bug == "欄なしを0にする":
            text = "0"
        if kind == "read":
            if text is not None and bug != "読了の分数を無視する":
                return 422, {}
            minutes = None
        elif text is not None and len(text) > 4300 and bug == "長い分数で500":
            return 500, {}
        elif not text or not text.isdigit() or len(text) > 4 or int(text) > (999 if bug == "600を超える分数を通す" else 600):
            return 422, {}
        else:
            minutes = int(text)
        if rid in self.seen and bug != "再送で増える":
            if self.seen[rid] != (kind, minutes) and bug != "同じIDの違う本文を通す":
                return 409, {}
            if bug in ("再送を500で返す", "再送を409で断る"):
                return (500 if bug == "再送を500で返す" else 409), {}
            return self.staff_get("", stale=bug == "再送の応答が最初の分数")
        if kind == "read" and not self.classified() and bug != "分類の前に読了できる":
            return 409, {}
        if self.state == "FINAL" and bug == "確定のあとは断る":
            return 409, {}
        if rid in self.seen and self.seen[rid] != (kind, minutes):
            return 409, {}
        self.seen[rid] = (kind, minutes)
        if kind != "read" or bug == "読了が2行になる" or not self.q("SELECT * FROM professor_readings WHERE kind='read'"):
            if bug == "分数を上書きする" and self.q("SELECT * FROM professor_readings WHERE kind=?", kind):
                self.db.execute("UPDATE professor_readings SET minutes=? WHERE kind=?", (minutes, kind))
            else:
                self.add(who, kind, minutes)
        self.rev += bug == "revisionが進む"
        self.value += bug == "点が変わる"
        if bug == "分類が変わる":
            self.db.execute("UPDATE m9_classifications SET category='flag'")
        self.after_final = self.state == "FINAL"
        return self.staff_get("")  # 製品と同じく、記録のあとは1人分の画面へ戻る

    def add(self, who, kind, minutes):
        n = len(self.q("SELECT * FROM professor_readings"))
        self.db.execute("INSERT INTO professor_readings VALUES (?,'a',?,?,?,'x')", (f"rd_{n}", who, kind, minutes))

    def judge(self):
        """答案を READY から FINAL まで進めながら照合し、(状態, 外れた照合) を返す。"""
        k = c.Checks()
        r = g6_readings.Readings(k, self, ["/ui/attempts/a", "/attempts/a"], wait=0)
        r.first_view()
        r.refused("分類の前")
        self.db.execute("INSERT INTO m9_classifications VALUES ('a','sample_pool')")
        r.record()
        self.state = "FINAL"
        r.after_final()
        self.db.close()
        return k.status(), [x["check"] for x in k.failed]


class G6Rules(unittest.TestCase):
    """サーバーを使わずに、G6 の行の決め方と点の計算を調べる。"""

    def rows(self, book):
        r = c.Result("G6", "trial", {}, list(g6.ROWS))
        r.pre.true("前提", True)
        book.finish(r)
        return {k: v["status"] for k, v in r.rows.items()}, r.finish(QUIET)["verdict"]

    def test_image_must_be_the_fixed_one(self):
        """名前が別の Image を指していたら、サーバーを起動する前に止まる。"""
        real, other = "sha256:" + "a" * 64, "sha256:" + "b" * 64
        with unittest.mock.patch.object(c, "image_id", return_value=other):
            for digest in (real, "latest", "a" * 64, "sha256:" + "a" * 12):
                with self.assertRaises(SystemExit):
                    g6.fixed_image("localhost/x", digest)
            self.assertEqual(g6.fixed_image("localhost/x", other), other)
        with unittest.mock.patch.object(c, "image_id", return_value=None), self.assertRaises(SystemExit):
            g6.fixed_image("localhost/x", real)

    def test_over_limit(self):
        """P2 契約・F2P・P2P の Run を1つずつ調べる。1つでも正常に終わるか原因が分からなければ、止めた証拠に数えない。"""
        names, cause = ("p2_contract", "f2p", "p2p"), "worker terminated: cause=cpu(cgroup); exit=137"

        def judge(change=None, *, drop=None):
            runs = [{"run_id": n, "purpose": n, "status": "ok", "infra_reason": None} for n in names if n != drop]
            cases = {n: {"case_timeout": 3} for n in names}
            for n, (run, outcomes) in (change or {}).items():
                next(r for r in runs if r["run_id"] == n).update(run)
                cases[n] = outcomes
            return g6.over_limit(runs, [{"run_id": n, "outcome": o, "n": k} for n, v in cases.items() for o, k in v.items()])

        def infra(reason, **outcomes):
            return {"status": "infra_error", "infra_reason": reason}, outcomes

        self.assertTrue(judge())
        self.assertTrue(judge({"f2p": infra(cause, missing=3)}))
        self.assertTrue(judge({n: infra(cause) for n in names}))
        self.assertFalse(g6.over_limit([], []))
        for name in names:
            self.assertFalse(judge(drop=name), name)
            for bad in (({}, {"completed": 3}), ({}, {"case_timeout": 2, "completed": 1}), ({}, {"missing": 3}), ({}, {}),
                        ({}, {"case_timeout": 0}), infra("supervisor: no such image", missing=3),
                        infra("worker terminated: cause=infra; exit=125", missing=3), infra(cause, completed=1, missing=2),
                        infra(None, case_timeout=3)):
                self.assertFalse(judge({name: bad}), (name, bad))

    def test_http_stays_on_the_server(self):
        """環境のプロキシを通さず、別のオリジンへのリダイレクトを追わない。"""
        hits = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append((self.server.server_port, self.path))
                to = {"/same": "/ok", "/other": f"http://127.0.0.1:{other.server_port}/stolen",
                      "/name": f"http://localhost:{self.server.server_port}/ok", "/broken": "http://[himitsu/stolen",
                      "/nfkc": "http://himitsu\u2100.example/stolen".encode().decode("latin-1"),
                      "/loop": "/loop?token=himitsu"}.get(self.path.split("?")[0])
                self.send_response(303 if to else 200)
                if to:
                    self.send_header("Location", to)
                self.end_headers()
                if not to:
                    self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        servers = [http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) for _ in range(2)]
        main, other = servers
        for s in servers:
            threading.Thread(target=s.serve_forever, daemon=True).start()
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)
        client = g6.Client(main.server_port, [])
        client._cookie = "secret"
        proxy = f"http://127.0.0.1:{other.server_port}"
        with unittest.mock.patch.dict("os.environ", {"http_proxy": proxy, "HTTP_PROXY": proxy, "no_proxy": "", "NO_PROXY": ""}):
            self.assertEqual(client.get("/ok"), (200, {}))
            self.assertEqual(client.get("/same"), (200, {}))
            for path in ("/other", "/name"):
                with self.assertRaises(g6.Stop) as got:
                    client.get(path)
                self.assertEqual(str(got.exception), f"GET {path}: 追えないリダイレクト HTTP 303（オリジンは不一致）")
            self.assertEqual(hits, [(main.server_port, p) for p in ("/ok", "/same", "/ok", "/other", "/name")])
            for path in ("/broken", "/nfkc", "/loop"):
                with self.assertRaises(g6.Stop) as got:
                    client.get(path)
                self.assertNotIn("himitsu", str(got.exception), path)
        self.assertEqual({port for port, _ in hits}, {main.server_port})
        self.assertNotIn("himitsu", json.dumps(client.log))
        asked = "http://127.0.0.1:1/a"
        for to, want in ((None, "Location なし"), ("/b", "オリジンは一致"), ("http://127.0.0.1:1/b", "オリジンは一致"),
                         ("https://127.0.0.1:1/b", "オリジンは不一致"), ("//x/b", "オリジンは不一致"), ("http://[x", "オリジンは不一致")):
            self.assertEqual(g6.redirect_note(asked, to), want)

    # ---- Quick check

    TEMPLATES = sorted((SRC / "materials/mutation/templates").glob("*.v3.json"))

    @staticmethod
    def problem(t, kind):
        script = json.loads((SRC / "materials" / t["scripts"][kind]["script"]).read_text("utf-8"))
        tr = t["reference_pair"]
        source = (SRC / "materials" / tr["base_reference"]).read_text("utf-8")
        lines = zip(source.splitlines(), source.replace(tr["find"], tr["replace"]).splitlines())
        before, after = next((a, b) for a, b in lines if a != b)
        return {"input": script["steps"], "mutation": {"before": before, "after": after}}

    def test_solve_every_template(self):
        """現行の6種の両方の問題を、見える部分だけから特定して、教材の鍵と同じ答えを作れる。"""
        known = g6.load_templates(SRC / "materials")
        self.assertEqual(len(known), 6)
        for path in self.TEMPLATES:
            t = json.loads(path.read_text("utf-8"))
            for kind in ("yes", "no"):
                got = g6.solve(self.problem(t, kind), known)
                self.assertEqual((got["template_id"], got["q1"], got["q2"], got["q3"]),
                                 (t["template_id"], kind.upper(), t["q2"][f"{kind}_key"], sorted(t["q3"]["accepted"][kind])))
        p = self.problem(t, "yes")
        for bad in ({**p, "input": p["input"][:-1]}, {**p, "mutation": {"before": "x = 1", "after": "x = 2"}}):
            with self.assertRaises(g6.Stop):
                g6.solve(bad, known)

    def test_solve_compares_the_whole_line(self):
        """教材の変異を一部に含むだけの、別の変異を通さない。空白とコメントの違いは通す。"""
        known = g6.load_templates(SRC / "materials")
        headed = 0  # if か elif の見出しを変える教材の数
        for path in self.TEMPLATES:
            t = json.loads(path.read_text("utf-8"))
            p = self.problem(t, "yes")
            m = p["mutation"]

            def solve(before=m["before"], after=m["after"], p=p):
                return g6.solve({**p, "mutation": {"before": before, "after": after}}, known)["template_id"]
            self.assertEqual(solve("  " + m["before"] + "  # x", m["after"] + "  # y"), t["template_id"])
            bad = [{"after": m["before"]}, {"before": m["after"]}, {"before": m["after"], "after": m["before"]},
                   {"after": m["after"] + " x"}, {"before": "x = 1; " + m["before"].strip()}]
            if not m["after"].rstrip().endswith(":"):
                bad += [{"after": m["after"] + "; raise RuntimeError()"}, {"before": m["before"] + "; x = 1"}]
            for x in re.findall(r"\b\d+\b", m["after"]):
                bad.append({"after": m["after"].replace(x, x + "0")})
            if "reverse=True" in m["after"]:
                bad += [{"after": m["after"].replace("reverse=True", "reverse=False")},
                        {"after": m["after"].replace("tuple(", "list(")}, {"after": m["after"].replace("rows", "rows[1:]")}]
                # 変異の前後をそろえて変え、並べ替える対象や呼び出し先だけを教材と違うものにする
                bad += [{k: m[k].replace(x, y) for k in ("before", "after")} for x, y in (
                    ("sorted(rows", "sorted(rows[1:]"), ("sorted(rows", "sorted(other"), ("sorted(rows", "sorted(rows, None"),
                    ("sorted(rows", "sorted(*rows"), ("sorted(", "max("), ("sorted(", "self.sorted("), ("tuple(", "list("),
                    ("l.as_record()", "l"))]
            if re.match(r"\s*(el)?if\b", m["before"]):
                # 条件は同じで、if と elif だけが違う出題。前後の両方が違う場合と、片方だけが違う場合
                headed += 1
                other = {k: re.sub(r"\b(el)?if\b", lambda x: "if" if x[1] else "elif", m[k], count=1) for k in ("before", "after")}
                bad += [other, {"before": other["before"]}, {"after": other["after"]}]
            passed = []
            for change in bad:
                try:
                    solve(**change)
                    passed.append(change)
                except g6.Stop:
                    pass
            self.assertEqual(passed, [], t["template_id"])
        self.assertGreater(headed, 0)
        line = ("elif a > 0:", "elif a > 1:")
        self.assertTrue(g6.same_change(*line, "    elif a > 0:  # x", "    elif a > 1:"))
        self.assertFalse(g6.same_change(*line, "if a > 0:", "if a > 1:"))

    def quiz_drive(self, change=None, swap=False):
        """鍵の一部を変えた製品の代わり。出した回答を sent に残す。"""
        t = json.loads((SRC / "materials/mutation/templates/MUT-C2-A2-01.v3.json").read_text("utf-8"))
        views, staff, sent = [], [], []
        for slot, kind in enumerate(("no", "yes") if swap else ("yes", "no"), 1):
            view = {"quiz_id": f"z{slot}", "slot": slot, "problem": self.problem(t, kind)}
            key = {"q1": kind.upper(), "q2": t["q2"][f"{kind}_key"], "q3": t["q3"]["accepted"][kind]}
            views.append(view)
            staff.append({**view, "template_id": t["template_id"], "answer_key": {**key, **((change or {}) if slot == 1 else {})}})
        d = g6.Drive.__new__(g6.Drive)
        d.name, d.att, d.s = "合成", "a", argparse.Namespace(src=SRC)
        d.stu = argparse.Namespace(get=lambda path: (200, {"quizzes": views}))
        d.prof = argparse.Namespace(get=lambda path: (200, {"quizzes": staff}))
        d.do = lambda who, path, body: sent.extend(body["answers"])
        return d, sent

    def test_answers_do_not_come_from_the_product_key(self):
        """製品の鍵が誤っていても回答は変わらず、鍵の照合が外れる。"""
        right = [("YES", ["2026-12-15"], "O1"), ("NO", ["2026-12-08"], "O2")]
        for change, status in ((None, c.PASS), ({"q1": "NO"}, c.FAIL), ({"q2": ["2026-12-22"]}, c.FAIL), ({"q3": ["O3"]}, c.FAIL)):
            d, sent = self.quiz_drive(change)
            k = c.Checks()
            d.answer(k)
            self.assertEqual([(a["q1"], a["q2"], a["q3"]) for a in sent], right, change)
            self.assertEqual(k.status(), status, change)
        d, _ = self.quiz_drive(swap=True)
        k = c.Checks()
        d.answer(k)
        self.assertEqual(k.status(), c.FAIL)  # 表示順が slot_order と逆

    def test_marks_are_checked(self):
        """正しい回答に、製品が不正解を付けるか採点しなければ外れる。"""
        def row(i, seq=1, **kw):
            return {"quiz_id": i, "seq": seq, "q1": 1, "q2": 1, "q3": 1, **kw}
        for rows, want in (([row("a"), row("b")], c.PASS), ([row("a"), row("b", q2=0)], c.FAIL), ([row("a")], c.FAIL),
                           ([row("b", 2, q3=0), row("a"), row("b")], c.FAIL)):
            k = c.Checks()
            g6.check_marks(k, "合成", {"a": {}, "b": {}}, rows)
            self.assertEqual(k.status(), want, rows)

    # ---- 成績の Run、隔離できないとき

    def test_grade_runs(self):
        """成績が指す Run の目的・状態・試験版・イメージの、どれが違っても外れる。"""
        spec = {"x": 1}
        sha = c.canonical_sha(spec)
        snaps = {p: {"snapshot_id": p, "parent_snapshot_id": "P1", "spec_sha": sha, "code_sha": code, "student_test_sha": "t"}
                 for p, code in (("P1", "c1"), ("P2", "c"))}

        def judge(change=None, ids=None, side=({},), drop=None):
            runs = [{"run_id": p, "purpose": p, "snapshot_id": "P1" if p == "p1_contract" else "P2", "exam_version_id": "ev",
                     "status": "ok", "image_digest": "img", "phase": "P1" if p == "p1_contract" else "P2",
                     "code_sha": "c1" if p == "p1_contract" else "c"} for p in ("p1_contract", "p2_contract", "f2p", "p2p", "mutation")]
            runs.append({**runs[2], "run_id": "extra", **(change or {})})
            runs += [{**runs[0], "run_id": f"side{i}", "purpose": "p2_contract", **x} for i, x in enumerate(side)]
            runs = [r for r in runs if r["run_id"] != drop]
            ids = {"p1": "p1_contract", "f2p": "f2p", "p2p": "p2p", **(ids or {})}
            same = ids["f2p"] if ids["f2p"] == ids["p2p"] else None
            facts = {"snaps": snaps, "key": {}, "runs": runs, "grades": [
                {"state": "ready", "evidence_key_json": "{}", "components_json": json.dumps({"run_ids": ids}),
                 "p1_run_id": ids["p1"], "p2_run_id": same}],
                "orals": [{"question_id": q, "evidence_key_json": "{}", "target_spec_sha": sha, "target_code_sha": "c",
                           "target_student_test_sha": "t", "clause_id": "k", "question_variant_id": q} for q in ("q1", "q2")]}
            d = argparse.Namespace(name="合成", att="a", ev="ev", data=argparse.Namespace(spec1=spec, spec2=spec),
                                   s=argparse.Namespace(q=lambda *x: [{"snapshot_id": "P1"}]),
                                   oral_card={"clause_id": "k", "variants": {q: [{"id": q}] for q in ("q1", "q2")}})
            k = c.Checks()
            with unittest.mock.patch.object(g6, "frozen_facts", return_value=facts):
                g6.linkage(k, d, "img")
            return [i["check"] for i in k.failed]

        self.assertEqual(judge(), [])
        self.assertEqual(judge(ids={"f2p": "extra"}), [])
        for ids in ({"f2p": "p2p"}, {"p2p": "mutation"}, {"p1": "f2p"}, {"f2p": "p2_contract", "p2p": "p2_contract"}, {"p2p": None}):
            self.assertTrue(judge(ids=ids), ids)
        # ほかの照合（ok の Run の版とイメージ）に引っかからないよう、成績が指す Run だけを変える
        self.assertTrue(judge({"status": "infra_error"}, {"f2p": "extra"}))
        for change in ({"exam_version_id": "other"}, {"image_digest": "other"}):
            self.assertTrue(any("成績" in x for x in judge(change, {"f2p": "extra"})), change)
        # P1 側の Run：無い、失敗、別の試験版・イメージ・段階・コード、2本
        for side in ((), ({"status": "infra_error"},), ({"exam_version_id": "other"},), ({"image_digest": "other"},), ({"phase": "P2"},),
                     ({"phase": None},), ({"code_sha": "c"},), ({}, {})):
            self.assertEqual([x for x in judge(side=side) if "P1 の凍結版に p2_contract" not in x], [], side)
            self.assertEqual(len(judge(side=side)), 1, side)
        self.assertEqual(judge(side=({"status": "infra_error"}, {})), [])  # 失敗のあとの再送で ok になった
        self.assertTrue(judge(side=({"snapshot_id": "P2"},)))
        # P1 側の Run が、P2 の凍結版に要る Run の代わりにならない
        self.assertTrue(any("p2_contract の Run が P2" in x for x in judge(drop="p2_contract")))
        for change in ({"snapshot_id": "P1"}, {"snapshot_id": "P1", "purpose": "p2p"}, {"snapshot_id": "P2", "purpose": "p1_contract"},
                       {"snapshot_id": None}):
            self.assertTrue(any("ほかに付いていない" in x for x in judge(change)), change)

    # ---- P1 側の Run の表示、D3

    SNAPS = {p: {"snapshot_id": p, "code_sha": p} for p in ("P1", "P2")}

    @staticmethod
    def side_runs(side=True):
        rows = [("p1", "p1_contract", "P1"), ("s1", "p2_contract", "P1"), ("p2", "p2_contract", "P2"), ("f", "f2p", "P2"), ("k", "p2p", "P2")]
        return [{"run_id": f"run_{i}", "purpose": p, "snapshot_id": s, "phase": s, "status": "ok"} for i, p, s in rows if side or i != "s1"]

    def test_d3(self):
        """D3 の分数を DB から計算し、画面の値の違い・N/A・行の欠けを見つけること。"""
        ids = ["a", "b", "x"]
        good = dict.fromkeys(ids, "pass")
        for p1, p2, want in ((good, good, "3/3"), (good, {**good, "b": "fail"}, "2/3"), ({**good, "a": "fail"}, good, "2/2"),
                             ({**good, "a": "fail"}, {**good, "a": "fail", "b": "fail"}, "1/2"), (dict.fromkeys(ids, "fail"), good, None),
                             ({}, good, None), (good, {}, None), ({**good, "a": "invalid"}, good, None), (good, {**good, "a": None}, None)):
            self.assertEqual(g6.d3_value(ids, p1, p2), want, (p1, p2))
        self.assertIsNone(g6.d3_value([], {}, {}))

        def row(v):
            return f"<table><tr><th>{g6.D3_LABEL}</th><td>{v}</td></tr></table>"

        def judge(page, p1=good, p2=good, side=True, http=200):
            cases = {"run_s1": p1, "run_k": p2}
            d = argparse.Namespace(name="合成", att="a", facts={}, prof=argparse.Namespace(get=lambda path: (http, page)),
                                   s=argparse.Namespace(q=lambda sql, i: [{"case_id": k, "verdict": v} for k, v in cases[i].items()]))
            k = c.Checks()
            with unittest.mock.patch.object(g6, "p2p_ids", return_value=ids), unittest.mock.patch.object(
                    g6, "frozen_facts", return_value={"runs": self.side_runs(side), "snaps": self.SNAPS}):
                g6.maintained(k, d)
            return k.status()

        self.assertEqual([judge(row("3/3")), judge(row("<strong>3/3</strong>"))], [c.PASS, c.PASS])
        less = {**good, "b": "fail"}
        for bad in ((row("2/3"),), (row("N/A"),), ("",), (row("3/3") * 2,), (row("3/3"), less), (row("2/3"), good, less),
                    (row("N/A"), good, good, False), (row("3/3"), good, good, False), (row("3/3"), good, good, True, 500)):
            self.assertEqual(judge(*bad), c.FAIL, bad)

    def test_p2p_ids(self):
        """ケース索引を、試験版のマニフェストが指すコミットから読み、選んだカードの P2P だけを取る。"""
        index = {"suites": {"c2": [{"case_id": "k1", "purpose": "P2P"}, {"case_id": "k2", "purpose": "F2P"}],
                            "p1_contract": [{"case_id": "k3", "purpose": "P2P"}]}}

        def read(ref, rc=0):
            row = {"selected_card": "C2", "manifest_json": json.dumps({"entries": [{"item_id": "cases/index.json", "immutable_ref": ref}]})}
            d = argparse.Namespace(ev="ev", s=argparse.Namespace(src=SRC, q=lambda *x: [row]))
            with unittest.mock.patch.object(g6.common, "sh", return_value=(rc, json.dumps(index), "")) as sh:
                return g6.p2p_ids(d), sh.call_args[0][0][-1]

        ref = "a" * 40 + ":materials/cases/index.v2.json"
        self.assertEqual(read(f"git:{ref}"), (["k1"], ref))
        for bad in ((f"git:{ref}", 128), ("git:main:x",)):
            with self.assertRaises(g6.Stop):
                read(*bad)

    def test_freeze_hides_p1_side(self):
        """P2 の凍結の応答に P1 側の Run が混ざるか、P2 の Run と入れ替われば外れる。"""
        runs = self.side_runs()
        names = {"p2_contract": "run_p2", "f2p": "run_f", "p2p": "run_k"}

        def judge(change=None, extra=None, runs=runs):
            contracts = {p: {"run_id": i, "purpose": p, "status": "ok"} for p, i in names.items()}
            k = c.Checks()
            g6.freeze_hides_p1_side(k, "応答", {"contracts": {**contracts, **(change or {})}, "parent_snapshot_id": "P1", **(extra or {})},
                                    runs, self.SNAPS)
            return k.status()

        self.assertEqual(judge(), c.PASS)
        side = {"run_id": "run_s1", "purpose": "p2_contract"}
        for bad in (({"p1_side": side},), ({"p2_contract": side},), ({"f2p": None},), ({"p1_compare": {"status": "ok"}},),
                    (None, {"note": "run_s1"}), (None, {"compare": [{"purpose": "p2_contract", "status": "ok"}]}),
                    (None, {"contracts": None}), (None, None, self.side_runs(False)),
                    (None, {"contracts": ["run_p2"]}), (None, {"p1": {"p2_contract": {"status": "ok"}}}),
                    (None, {"compare": {"phase": "P1", "p2_contract": "ok"}}),
                    *(({"f2p": v},) for v in ("run_f", ["run_f"], 1, True, {"run_id": ["run_f"]}, {"run_id": {"x": 1}}, {}))):
            self.assertEqual(judge(*bad), c.FAIL, bad)
        k = c.Checks()
        g6.freeze_hides_p1_side(k, "応答", "x", runs, self.SNAPS)
        self.assertEqual(k.status(), c.FAIL)

    def test_screens_hide_p1_side(self):
        """学生の画面か JSON のどれか1つに P1 側の Run が出れば外れる。教授の一覧に無くても外れる。"""
        def table(*phases):
            shown = {"P1": "Part 1 (frozen)", "P2": "Part 2 (frozen)"}
            return "<table>" + "".join(f"<tr><td>Part 2 required checks</td><td>{shown.get(p, p)}</td><td>ok</td></tr>" for p in phases) + "</table>"

        def judge(pages=None, side=True):
            page = {"/ui/attempts/a": (200, table("P2")), **(pages or {})}
            d = argparse.Namespace(name="合成", att="a", stu=argparse.Namespace(get=lambda path: page.get(path, (200, {}))))
            k = c.Checks()
            with unittest.mock.patch.object(g6, "frozen_facts", return_value={"runs": self.side_runs(side), "snaps": self.SNAPS}):
                g6.screens_hide_p1_side(k, d, "いま")
            return k.status()

        self.assertEqual(judge(), c.PASS)
        self.assertEqual(judge({"/attempts/a/grade": (404, {})}), c.PASS)
        run = {"purpose": "p2_contract", "status": "ok"}
        for body in ({"runs": [{**run, "phase": "P2"}]}, {"runs": [{**run, "phase": "P2", "run_id": "run_p2"}], "latest": {"p2_contract": {"run_id": "run_p2"}}},
                     {"P2": {"p2_contract": {"status": "ok"}}}, {"P1": {"p1_contract": {"status": "ok"}, "p2_contract": None}},
                     {"phase": "P1", "runs": [{"purpose": "p1_contract", "snapshot_id": "P1"}], "later": {"phase": "P2", "runs": [run]}}):
            self.assertEqual(judge({"/attempts/a/grade": (200, body)}), c.PASS, body)
        for body in ({"runs": [{**run, "phase": "P1"}]}, {"runs": [{**run, "snapshot_id": "P1"}]}, {"phase": "P1", "runs": [run]},
                     {"a": [{"b": {"P1": {"runs": [run]}}}]}, {"p1": {"p2_contract": {"status": "ok"}}}, {"P1": {"p2_contract": "ok"}},
                     {"phase": "P1", "p2_contract": False}, {"runs": [run, run]}, [{**run, "phase": "P1"}],
                     {"runs": [{**run, "purpose": "Part 2 required checks", "phase": "P1"}]}):
            self.assertEqual(judge({"/attempts/a/grade": (200, body)}), c.FAIL, body)
        for path, answer in (("/ui/attempts/a", (200, table("P1", "P2"))), ("/ui/attempts/a", (200, table("—", "P2"))),
                             ("/ui/attempts/a", (200, table("P1"))), ("/ui/attempts/a", (200, table("Unknown", "P2"))),
                             ("/ui/attempts/a", (200, table("P2", "P2"))), ("/ui/attempts/a", (403, "")), ("/attempts/a", (500, {})),
                             ("/ui/attempts/a/runs", (500, "")), ("/ui/attempts/a/runs", (200, "<p>run_s1</p>")),
                             ("/attempts/a/grade", (200, {"runs": [{"run_id": "run_s1"}]}))):
            self.assertEqual(judge({path: answer}), c.FAIL, (path, answer))
        self.assertEqual(judge(side=False), c.FAIL)
        for answer, want in (((200, table("P1", "P2")), c.PASS), ((200, table("P2")), c.FAIL), ((403, table("P1")), c.FAIL)):
            k = c.Checks()
            g6.staff_sees_p1_side(k, argparse.Namespace(name="合成", att="a", prof=argparse.Namespace(get=lambda path, r=answer: r)))
            self.assertEqual(k.status(), want, answer)

    def test_run_rows_reads_the_product_page(self):
        """製品が今出す Run の一覧から、目的と段階を読める。表示の語が変わって読めなくなると、ここで外れる。"""
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from n1.web.pages.attempts import runs_table\n"
                "print(runs_table([{'purpose': 'p2_contract', 'phase': p, 'status': 'ok', 'result_json': '{}',\n"
                "                   'created_at_utc': '2026-12-25T00:00:00Z'} for p in ('P1', 'P2', None)]))")
        page = subprocess.run([sys.executable, "-B", "-c", code, str(SRC / "src")], capture_output=True, text=True, check=True).stdout
        self.assertEqual(g6.run_rows(page), [(g6.P2_CONTRACT_LABEL, p) for p in ("P1", "P2", "—")])

    def test_probe_p1_side(self):
        """無限ループの答案でも、P1 側の Run が無いか失敗していれば外れる。"""
        want = {"exam_version_id": "ev", "image_digest": "img", "code_sha": "P1"}
        for change, side, status in (({}, True, c.PASS), ({"status": "infra_error"}, True, c.FAIL), ({}, False, c.FAIL)):
            runs = [{**r, **want, **(change if r["run_id"] == "run_s1" else {})} for r in self.side_runs(side)]
            k = c.Checks()
            with unittest.mock.patch.object(g6, "frozen_facts", return_value={"runs": runs, "snaps": self.SNAPS}):
                g6.probe_p1_side(k, argparse.Namespace(name="合成", ev="ev"), "img")
            self.assertEqual(k.status(), status, (change, side))

    def test_overrun_counts_only_p2(self):
        """P1 側の正常な Run が、資源超過の判定と合格の件数に混ざらないこと。P2 側の合格は見つけること。"""
        def judge(p2_verdict="fail", p2_outcome="case_timeout", drop=None):
            db = sqlite3.connect(":memory:")
            self.addCleanup(db.close)
            db.row_factory = sqlite3.Row
            db.executescript("CREATE TABLE snapshots(snapshot_id, phase); CREATE TABLE run_cases(run_id, case_id, outcome, verdict);"
                             "CREATE TABLE runs(run_id, attempt_id, snapshot_id, purpose, status, result_json);"
                             "INSERT INTO snapshots VALUES ('P1','P1'),('P2','P2');")
            for r in self.side_runs():
                if r["run_id"] == drop:
                    continue
                db.execute("INSERT INTO runs VALUES (?,'a',?,?,'ok','{}')", (r["run_id"], r["snapshot_id"], r["purpose"]))
                case = ("completed", "pass") if r["snapshot_id"] == "P1" else (p2_outcome, p2_verdict)
                db.execute("INSERT INTO run_cases VALUES (?,'k',?,?)", (r["run_id"], *case))
            runs, cases, passed = g6.p2_code_results(lambda sql, *p: [dict(x) for x in db.execute(sql, p)], "a")
            return len(runs), g6.over_limit(runs, cases), passed

        self.assertEqual(judge(), (3, True, 0))
        self.assertEqual(judge("pass", "completed"), (3, False, 3))
        self.assertEqual(judge(drop="run_p2"), (2, False, 0))  # P1 側の Run は、欠けた P2 契約の Run の代わりにならない

    def test_grade_runs_whole(self):
        """専用の ok の Run が無いときだけ、p2_contract の Run を使ってよい。"""
        snaps = {p: {"snapshot_id": p} for p in ("P1", "P2")}
        runs = [{"run_id": p, "purpose": p, "snapshot_id": s, "exam_version_id": "ev", "status": "ok", "image_digest": "img"}
                for p, s in (("p1_contract", "P1"), ("p2_contract", "P2"))]
        want, got = g6.grade_runs(runs, {"p1": "p1_contract", "f2p": "p2_contract", "p2p": "p2_contract"}, snaps, "ev", "img")
        self.assertEqual(want, got)

    def test_not_isolated(self):
        """隔離できないときに、要求を断るか、コードが動くか、契約の点が付けば外れる。"""
        good = {"http": 200, "before": "AUTHORING", "after": "FROZEN", "contract": {"pending": True, "reason": "x"},
                "runs": [{"purpose": "p1_contract", "status": "infra_error"}], "outcomes": [{"outcome": "missing", "verdict": "invalid", "n": 30}]}
        refused = {**good, "http": 409, "after": "AUTHORING", "contract": None, "runs": [], "outcomes": []}

        def judge(s):
            k = c.Checks()
            g6.not_isolated(k, "API", s)
            return k.status()

        self.assertEqual(judge(good), c.PASS)
        ran = {"outcome": "completed", "verdict": "fail", "n": 1}
        for bad in (refused, {**good, "after": "AUTHORING"}, {**good, "after": None}, {**good, "contract": {"num": 0, "den": 1}}, {**good, "contract": {"num": 10, "den": 1}}, {**good, "contract": None},
                    {**good, "runs": []}, {**good, "runs": [{"purpose": "p1_contract", "status": "ok"}]},
                    {**good, "outcomes": [ran]}, {**good, "outcomes": [{**ran, "outcome": "case_timeout"}]},
                    {**refused, "after": "FROZEN"}, {**refused, "runs": [{"purpose": "p1_contract", "status": "ok"}]}):
            self.assertEqual(judge(bad), c.FAIL, bad)

    def no_podman(self, value, http=200, outcome="missing", run_status="infra_error", grades=0, after="FROZEN"):
        """T7 の隔離できない場面だけを、サーバーの代わりを使って通す。"""
        class Fake:
            def __init__(self, *args, **kw):
                self.log, self.stop = [], lambda: None

            def q(self, sql, *params):
                if "run_cases" in sql:
                    return [{"outcome": outcome, "verdict": "invalid", "n": 30}]
                return [{"purpose": "p1_contract", "status": run_status}]

            def n(self, *args):
                return grades

        class Drive:
            rev, ev, att, facts = 1, "ev", "a", {}

            def __init__(self, *args):
                self.state = "AUTHORING"
                self.stu = argparse.Namespace(post=self.post)

            def author(self):
                pass

            def a(self, tail):
                return tail

            def post(self, *args, **kw):
                self.state = "AUTHORING" if http >= 400 else after
                return http, {}

            def grade(self):
                return {"current": {"slots": [{"slot_id": "P1-CONTRACT", "part": "p1", "value": value}]}}

            def slots(self, part=None):
                return {"P1-CONTRACT": g6.val(value)}

        class Reached(Exception):
            pass

        class Drives(dict):  # 隔離の照合のあと、資源超過の照合に入るところで止める
            def __missing__(self, key):
                raise Reached

        student = argparse.Namespace(body=lambda *a: {"code_files": {"library_submission.py": "x"}, "test_files": {"t.py": "y"}})
        b = g6.Book()
        b.logs, b.servers, b.facts = [], [], {}
        with tempfile.TemporaryDirectory(prefix="n1-l7-selftest-") as tmp, unittest.mock.patch.object(g6, "Server", Fake), \
                unittest.mock.patch.object(g6, "Drive", Drive), self.assertRaises(Reached):
            g6.table_t7(b, SRC, Path(tmp), student, "img", Drives())
        return self.rows(b)[0]["G6-T7"]

    def test_t7_follows_the_checks(self):
        """要求を受け付け、コードを動かさず、契約の点を保留にすれば PASS。どれか1つでも外れれば FAIL（interfaces §9.15）。"""
        pending = {"pending": True, "reason": "x"}
        self.assertEqual(self.no_podman(pending), c.PASS)
        for name, value, kw in (("0点が付いた", {"num": 0, "den": 1}, {}), ("満点が付いた", {"num": 10, "den": 1}, {}),
                                ("コードが動いた", pending, {"outcome": "completed"}), ("Run が ok", pending, {"run_status": "ok"}),
                                ("成績の行がある", pending, {"grades": 1}), ("要求を断った", None, {"http": 409}),
                                ("受け付けたのに FROZEN にならない", pending, {"after": "AUTHORING"})):
            self.assertEqual(self.no_podman(value, **kw), c.FAIL, name)

    def test_readings_rules(self):
        """閲覧・読了・分数の照合。決まりどおりの製品なら PASS、1か所だけ違えば FAIL。"""
        self.assertEqual(FakeReadings().judge(), (c.PASS, []))
        self.assertEqual([bug for bug in FakeReadings.BUGS if FakeReadings(bug).judge()[0] != c.FAIL], [])

    def test_readings_page(self):
        """別の答案・別の送り先・押せないボタンのフォームを、記録のフォームに数えない。"""
        page = ('<form method="post" action="/ui/roster/a/reading"><input type="hidden" name="kind" value="prep">'
                '<input name="minutes" value="5"></form><form method="post" action="/ui/roster/b/reading"><input name="kind" value="read">'
                '</form><input name="kind" value="oral"><form action="/ui/roster/a/reading"><input name="kind" value="oral"></form>')
        self.assertEqual(g6_readings.reading_forms(page, "a"), {"prep": {"kind": "prep", "minutes": "5"}})
        for text, want in (("437 min", True), ("<td>437</td>", True), ('value="437"', True), ("437min", True), ("437.", True),
                           ('{"m": 437}', True), ("a_437", False), ("1437", False), ("437.5", False), ("0.437", False), ("437ab", False)):
            self.assertEqual(g6_readings.shows(text, 437), want, text)

    def test_minutes_editable(self):
        """分数の欄は、祖先の要素のせいで見えない・操作できないときも、書き換えられる欄に数えない。"""
        field = '<input type="number" name="minutes" value="5">'

        def editable(inner, outer="{}"):
            form = f'<form method="post" action="/ui/roster/a/reading"><input type="hidden" name="kind" value="prep">{inner}</form>'
            return g6_readings.minutes_editable("<!DOCTYPE html>" + outer.replace("{}", form), "a") == ["prep"]
        good = ("{}", "<div><p>{}</p></div>", "<div hidden></div>{}", "<div hidden><p>x</div>{}", "<br hidden>{}",
                '<div style="display: block; color: red">{}</div>', '<div style="opacity: 0.5">{}</div>',
                '<div style="visibility:hidden"><div style="visibility:visible">{}</div></div>',
                "<fieldset>{}</fieldset>", "<fieldset disabled></fieldset>{}", "<fieldset disabled><legend>{}</legend></fieldset>",
                "<template><p>x</p></template>{}", "<div inert></div>{}", "<dialog open>{}</dialog>",
                "<details><summary>x</summary>{}</details>", "<details open>{}</details>")
        bad = ("<div hidden>{}</div>", "<div hidden><p><b>x</b>{}</p></div>", "<div hidden><div></div>{}</div>", "<div hidden/>{}",
               '<div hidden="until-found">{}</div>', "<span><div hidden></span>{}</div>",
               '<div style="display:none">{}</div>', '<div style="color:red; DISPLAY : None !important">{}</div>',
               '<div style="visibility:hidden"><p>{}</p></div>', '<div style="opacity:0">{}</div>',
               '<div style="content-visibility:hidden">{}</div>', "<div inert>{}</div>", "<div popover>{}</div>", "<dialog>{}</dialog>",
               "<template>{}</template>", "<fieldset disabled>{}</fieldset>",
               "<fieldset disabled><legend>x</legend>{}</fieldset>", "<fieldset disabled><legend>x</legend><legend>{}</legend></fieldset>",
               "<fieldset disabled><div><legend>{}</legend></div></fieldset>",
               "<fieldset disabled><fieldset disabled><legend>{}</legend></fieldset></fieldset>",
               "<div hidden><details open>{}</details></div>", "<details><summary hidden>x</summary>{}</details>")
        # 欄だけを包む場合と、フォームごと包む場合の両方を調べる
        for wrap, want in [(w, True) for w in good] + [(w, False) for w in bad]:
            with self.subTest(wrap=wrap):
                self.assertEqual((editable(wrap.replace("{}", field)), editable(field, wrap)), (want, want))
        for attrs in ("disabled", "readonly", "hidden", 'type="hidden"', 'style="display:none"'):
            with self.subTest(attrs=attrs):
                self.assertFalse(editable(f'<input {attrs} name="minutes" value="5">'))

    def test_minutes_editable_like_browser(self):
        """style の宣言の優先と順、文字として扱う要素、暗黙の終了を、ブラウザと同じに読む（§9.21）。"""
        def editable(page):
            return g6_readings.minutes_editable("<!DOCTYPE html>" + page, "a") == ["prep"]

        head ='<form method="post" action="/ui/roster/a/reading"><input type="hidden" name="kind" value="prep">'
        field = '<input type="number" name="minutes" value="5">'
        cases = {
            "important の表記": ((), (
                '<div style="display:none !IMPORTANT">{}</div>', '<div style="display:none ! important">{}</div>',
                '<div style="visibility:hidden ! Important">{}</div>', '<div style="opacity:0 !/**/important">{}</div>')),
            "宣言の順と優先": ((
                '<div style="display:none;display:block">{}</div>', '<div style="visibility:hidden;visibility:visible">{}</div>',
                '<div style="opacity:0;opacity:1">{}</div>', '<div style="display:block!important;display:none">{}</div>'), (
                '<div style="display:block;display:none">{}</div>', '<div style="display:none!important;display:block">{}</div>',
                '<div style="display:none;display:bogus">{}</div>', '<div style="display:none;display:block !x">{}</div>',
                '<div style="visibility:hidden!important;visibility:visible">{}</div>', '<div style="opacity:1;opacity:0%">{}</div>',
                """<div style="display:none;background:url('x;display:block')">{}</div>""")),
            "文字として扱う要素": ((
                "<textarea><div hidden></textarea>{}", "<title></form></title>{}", "<template></form><div hidden></template>{}"), (
                "<textarea>{}</textarea>", "<textarea/>{}</textarea>", "<title>{}</title>", "<script>{}</script>", "<style>{}</style>",
                "<noscript>{}</noscript>", "<template>{}</template>", "<div hidden><template></div></template>{}</div>")),
            "暗黙の終了": ((
                "<div><p hidden>x</div>{}", "<p hidden>x<div>{}</div>", "<ul><li hidden>x<li>{}</ul>", "<ul><li hidden>x</ul>{}",
                "<dl><dt hidden>x<dd>{}</dl>", "<select><option hidden>x</select>{}", "<datalist><option hidden>x</datalist>{}",
                "<table><tr hidden><td>x<tr><td>{}</table>", "<table><tr><td hidden>x<td>{}</table>",
                "<table><thead hidden><tr><th>x<tbody><tr><td>{}</table>", "<table><tr><td hidden>x</table>{}"), (
                "<p hidden><span>{}</span>", "<span><p hidden></span>{}", "<b><p hidden></b>{}", "<p hidden><button><div>{}</div></button>",
                "<ul><li hidden>x<ul><li>{}</ul></ul>", "<table><tr><td hidden></div>{}</table>", "<p><b hidden>x<p>{}",
                "<table hidden><tr><td>x<tr><td>{}</table>", "<div hidden><table><tr><td></div>{}</table></div>")),
        }
        for name, (good, bad) in cases.items():
            for wrap, want in [(w, True) for w in good] + [(w, False) for w in bad]:
                with self.subTest(name, wrap=wrap):
                    self.assertEqual(editable(head + wrap.replace("{}", field) + "</form>"), want)
        # 指摘の反例のとおり、フォームの前で閉じ忘れた p
        self.assertTrue(editable("<div><p hidden>説明</div>" + head + field + "</form>"))
        # 文字として扱う要素と template の中のフォームは、記録のフォームに数えない
        for tag in ("textarea", "template"):
            self.assertEqual(g6_readings.reading_forms(f"<{tag}>{head}{field}</form></{tag}>", "a"), {})
        # Python の版によっては、標準の HTMLParser が textarea の中のタグも通知する。その版でも数えない
        with unittest.mock.patch.object(g6_readings.HTMLParser, "RCDATA_CONTENT_ELEMENTS", (), create=True):
            self.assertFalse(editable(f"{head}<textarea>{field}</textarea></form>"))

    def test_minutes_editable_when_unsure(self):
        """無効・判断できない宣言と、互換モードかもしれない文書では、編集できると数えすぎない（§9.22）。"""
        head = '<form method="post" action="/ui/roster/a/reading"><input type="hidden" name="kind" value="prep">'
        field = '<input type="number" name="minutes" value="5">'

        def editable(wrap, doctype="<!DOCTYPE html>"):
            page = doctype + head + wrap.replace("{}", field) + "</form>"
            return g6_readings.minutes_editable(page, "a") == ["prep"]

        def style(css):
            return f'<div style="{css}">{{}}</div>'

        shown = ("display:var(--x);display:block", "display:block!important;display:var(--x)", "display:block flow",
                 "display:flow-root", "display:none;display:block", "opacity:var(--x);opacity:1",
                 "visibility:var(--v);visibility:visible")
        hidden = ("display:none;display:block inline", "display:none;display:flex grid", "display:none;display:block flow",
                  "display:none;display:block none", "display:none;display:run-in", "display:var(--x)",
                  "display:block;display:var(--x)", "display:var(--x)!important;display:block", r"display:n\6f ne",
                  r"d\69splay:none", r"d\69splay:none;display:block", "visibility:var(--v)",
                  "visibility:visible;visibility:var(--v)", "opacity:var(--o)", "opacity:calc(0)",
                  "content-visibility:var(--c)")
        for css, want in [(x, True) for x in shown] + [(x, False) for x in hidden]:
            with self.subTest(css=css):
                self.assertEqual(editable(style(css)), want)

        wrap = "<p hidden><table><tr><td>{}</table>"
        standard = ("<!DOCTYPE html>", "<!doctype HTML>", " \n<!DocType \n html >", "\ufeff<!DOCTYPE html>")
        unsure = ("", "<p></p><!DOCTYPE html>", "<!-- <!DOCTYPE html> -->", "<!DOCTYPE htm>",
                  '<!DOCTYPE html PUBLIC "-//W3C//DTD HTML 4.01 Transitional//EN">',
                  '<!DOCTYPE HTML PUBLIC "-//W3C//DTD XHTML 1.0 Strict//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-strict.dtd">')
        for doctype, want in [(d, True) for d in standard] + [(d, False) for d in unsure]:
            with self.subTest(doctype=doctype):
                self.assertEqual(editable(wrap, doctype), want)
        # 言い切れない文書では、どんな構造でも1つも数えない（§9.23）。フォームの値は読める
        for doctype in ("", "<!--x--><!DOCTYPE html>"):
            for wrap in ("{}", "<p hidden>x<div>{}</div>",
                         '<div style="visibility:hidden"><p style="visibility:visible"><table><tr><td>{}</table></div>'):
                with self.subTest(doctype=doctype, wrap=wrap):
                    self.assertFalse(editable(wrap, doctype))
        self.assertEqual(g6_readings.reading_forms(head + field + "</form>", "a"), {"prep": {"kind": "prep", "minutes": "5"}})

    def test_changed_names_the_removed_file_even_if_a_similar_one_was_added(self):
        """消した教材と似たファイルが足されていても、改名とみなさず、消したほうの名前を返す。"""
        body = "".join(f"line {i}\n" for i in range(30))
        with tempfile.TemporaryDirectory(prefix="n1-l7-changed-") as d:
            repo = Path(d)
            who = ("-c", "user.name=n1-l7", "-c", "user.email=l7@invalid", "-c", "commit.gpgsign=false")
            c.git(repo, "init", "-q")
            (repo / "materials").mkdir()
            (repo / "materials/old.json").write_text(body)
            c.git(repo, "add", "-A")
            c.git(repo, *who, "commit", "-q", "--no-verify", "-m", "base")
            base = c.git(repo, "rev-parse", "HEAD").strip()
            (repo / "materials/old.json").unlink()
            (repo / "materials/new.json").write_text(body + "one more\n")
            c.git(repo, "add", "-A")
            c.git(repo, *who, "commit", "-q", "--no-verify", "-m", "next")
            demo = types.SimpleNamespace(DEFAULT_MATERIALS_COMMIT=base)  # 製品は import しない
            with unittest.mock.patch.dict(sys.modules, {"n1": types.ModuleType("n1"), "n1.api": types.ModuleType("n1.api"), "n1.api.demo": demo}):
                self.assertEqual(g6_class.changed(repo, "HEAD"), ["materials/old.json"])

    def test_rejected_log(self):
        """改変した教材の拒否は、検証の失敗のログだけを証拠にする。"""
        log = "x\nデモの教材の検証に失敗（1 件）: sha_mismatch:rules/ruleset.json\n"
        self.assertEqual(g6_class.rejected(log), [("sha_mismatch", "rules/ruleset.json")])
        self.assertIsNone(g6_class.rejected("Address already in use"))
        self.assertIsNone(g6_class.rejected(log.replace("1 件", "2 件")))

    def test_median(self):
        self.assertIsNone(g6.median([]))
        self.assertEqual([g6.median([g6.F(x) for x in v]) for v in ([5], [9, 1, 5], [4, 1], [1, 9, 2, 4])],
                         [5, 5, g6.F(5, 2), 3])

    def test_amended_points(self):
        """別解 A1 を足すと、選んだ人は上がり、選ばなかった人は下がり、一致が0の人は変わらない（5·|S∩K|/|S∪K|）。"""
        old, new = g6.C2_KEYS["change"], g6.C2_KEYS["change"] + ["A1"]
        base = {**g6.PLAN["base"], "over": []}

        def predict(plan, keys=None):
            return g6.expected_points(plan, keys)["slots"]["P2-PREDICT"]
        n = len(old)
        self.assertEqual((predict(base), predict(base, new)), (10, 5 + g6.F(5 * n, n + 1)))
        over = {**base, "over": ["A1"]}
        self.assertEqual((predict(over), predict(over, new)), (5 + g6.F(5 * n, n + 1), 10))
        none = {**base, "picked": ["A4"]}
        self.assertEqual((predict(none), predict(none, new)), (5, 5))

    def test_class_plan(self):
        """授業の計画に、両方の source、要確認、抽選外が必ず入ること。"""
        plans = g6_class.CLASS
        kinds = {n: g6.expected_category(p) for n, p in plans.items()}
        self.assertEqual({n for n, k in kinds.items() if k == "flag"}, {"m7"})
        for source in ("student_revision", "reference"):
            self.assertGreaterEqual(sum(p["source"] == source for p in plans.values()), 3)
        self.assertGreater(sum(k == "sample_pool" for n, k in kinds.items() if n != "late"), 2)

    def test_class_failure_reaches_every_row(self):
        """授業が途中で止まったら、そこで照合するはずだった行をどれも PASS にしない。"""
        b = g6.Book()
        b.facts, b.logs, b.servers = {}, [], []
        rows = ("G6-T1", "G6-T2", "G6-T5", "G6-T6")
        for r in rows:
            b.c[r].true("ほかの照合", True)
        server = argparse.Namespace(stop=lambda: None, log=[])
        with unittest.mock.patch.object(g6_class, "Server", return_value=server), \
                unittest.mock.patch.object(g6_class, "run_class", side_effect=g6.Stop("途中で止まった")):
            g6.section(b, "G6-T2", "複数人の授業", g6_class.classroom, b, argparse.Namespace(src=SRC), Path("/tmp"), None, "x", {})
        self.assertEqual({b.c[r].status() for r in rows}, {c.FAIL})

    def test_shifted_clock(self):
        real = dt.datetime.now(dt.timezone.utc)
        kind = serve_shifted.shifted(72)
        self.assertAlmostEqual((kind.now(dt.timezone.utc) - real).total_seconds(), 72 * 3600, delta=5)
        self.assertIsInstance(real, kind)

    def test_status_of_rows(self):
        b = g6.Book()
        self.assertEqual(set(self.rows(b)[0].values()), {c.NOT_RUN})
        for r in g6.ROWS:
            b.c[r].true("照合", True)
        self.assertEqual(self.rows(b)[1], c.PASS)
        b.open["G6-T8"].append("人の確認が要る")
        self.assertEqual((self.rows(b)[0]["G6-T8"], self.rows(b)[1]), (c.UNEVALUATED, c.FAIL))
        b.c["G6-T8"].true("外れ", False)
        self.assertEqual(self.rows(b)[0]["G6-T8"], c.FAIL, "外れは未評価で隠れない")

    def test_exception_and_accepted_request_fail(self):
        b = g6.Book()
        g6.section(b, "G6-T1", "例外", lambda: 1 / 0)
        self.assertEqual(b.c["G6-T1"].status(), c.FAIL)
        b.denied("G6-T5", "拒否", 200, (403,))
        self.assertEqual(b.c["G6-T5"].status(), c.FAIL)

    def test_human_rows(self):
        args = argparse.Namespace(human=None, candidate="a" * 40)
        b = g6.Book()
        g6.human(b, args)
        self.assertTrue(b.open["G6-T8"] and b.open["G6-RECORDING"])
        good = {"by": "検収担当", "at_jst": "2026-12-26T10:00:00+09:00", "candidate_sha": "a" * 40, "evidence": "x", "ok": True}
        for change, want in (({}, c.PASS), ({"candidate_sha": "b" * 40}, c.FAIL), ({"ok": False}, c.FAIL), ({"by": ""}, c.FAIL)):
            with tempfile.NamedTemporaryFile("w", suffix=".json", dir="/tmp", encoding="utf-8") as f:
                json.dump({"G6-T8": {**good, **change}}, f)
                f.flush()
                args.human = Path(f.name)
                b = g6.Book()
                g6.human(b, args)
            self.assertEqual((b.c["G6-T8"].status(), bool(b.open["G6-RECORDING"])), (want, True))

    def test_slots_never_empty(self):
        """枠の絞り込みが0件なら止まる（空どうしを比べて合格にしない）。"""
        d = g6.Drive.__new__(g6.Drive)
        d.name = "合成"
        d.grade = lambda: {"current": {"slots": [{"slot_id": "P1-TRACE", "part": "p1", "value": {"num": 5, "den": 1}}]}}
        self.assertEqual(d.slots("p1"), {"P1-TRACE": 5})
        with self.assertRaises(g6.Stop):
            d.slots("P1")

    def test_shared_rewrites_need_one_place(self):
        with self.assertRaises(ValueError):
            g6.no_shared_match("x = 1\n")

    def test_m8_page(self):
        """M8 の表の外にある [reference] や理由を数えないこと。参考集計は行ごとに読むこと。"""
        page = ('<p>[reference] ast_unmatched</p><table class="m8-table"><tr><th>Part change</th><td><strong>0</strong></td></tr>'
                '<tr><th>Why</th><td>x ast_unmatched</td></tr></table>')
        self.assertEqual(g6.m8_rows(page), {"Part change": "<strong>0</strong>", "Why": "x ast_unmatched"})
        self.assertEqual(g6.m8_rows("<p>[reference]</p>"), {})
        row = '<tr class="m8-row" data-source="reference" data-metric="delta" data-n="1" data-median="-45"><td>x</td></tr>'
        self.assertEqual(g6.m8_summary_rows(row), {("reference", "delta"): ("1", "-45")})
        with self.assertRaises(g6.Stop):
            g6.m8_summary_rows(row * 2)

    def test_recalc_rules(self):
        """再計算の再送・再試行・古い版を区別すること。壊した製品はどれも FAIL になること。"""
        class Fake:
            """§8 の決まりどおりの再計算 API。bug で1か所だけ壊す。"""

            def __init__(self, bug):
                self.bug, self.seen, self.rows, self.count, self.etag = bug, {}, 5, 0, None

            def get(self, path):
                self.etag = None if self.bug == "no_etag" else str(self.count)
                return 200, {}

            def post(self, path, body=None, *, rev=None, rid=None):
                if rev is None and self.bug != "no_if_match" or rid == " " and self.bug != "no_request_id":
                    return 422, {}
                rid = rid or f"new-{len(self.seen)}-{self.count}"
                if rid in self.seen and self.bug != "no_replay":
                    self.rows += self.bug == "replay_adds"
                    return 200, {"complete": True} if self.bug == "replay_differs" else self.seen[rid]
                if rev != self.count and self.bug != "no_version":
                    self.rows += self.bug == "conflict_adds"
                    return 409, {}
                self.rows += not self.count or self.bug == "retry_adds"
                self.count += not (self.bug == "stuck" and self.count)
                self.seen[rid] = {"complete": self.bug != "retry_incomplete" or self.count == 1, "failed": [], "results": [self.count]}
                return 200, self.seen[rid]

        def run(bug):
            k, api = c.Checks(), Fake(bug)
            st, rec, rid = g6.recalc_first(k, api, "amd", lambda: api.rows)
            g6.recalc_again(k, api, "amd", lambda: api.rows, rec, rid)
            return k

        good = run(None)
        self.assertEqual(good.status(), c.PASS, good.failed)
        for bug in ("no_etag", "no_if_match", "no_request_id", "no_replay", "replay_adds", "replay_differs", "no_version",
                    "conflict_adds", "retry_adds", "retry_incomplete", "stuck"):
            self.assertEqual(run(bug).status(), c.FAIL, bug)

    def test_finalize_view(self):
        """M9 の前に確定できる製品と、can_finalize を返さない製品を PASS にしない。"""
        def run(review, post=409, state="READY", finals=0):
            k = c.Checks()
            prof = argparse.Namespace(get=lambda p: (200, review), post=lambda p, **kw: (post, {}))
            g6.before_m9(k, argparse.Namespace(name="合成", prof=prof, a=lambda t: t, rev=1, state=state, att="a",
                                               s=argparse.Namespace(n=lambda *a: finals)))
            return k.status()

        good = {"can_finalize": False, "finalize_blockers": ["m9_unclassified"]}
        self.assertEqual(run(good), c.PASS)
        for review in ({}, {**good, "can_finalize": True}, {**good, "finalize_blockers": []}, {**good, "finalize_blockers": ["not_ready"]}):
            self.assertEqual(run(review), c.FAIL, review)
        for kw in ({"post": 200}, {"state": "FINAL"}, {"finals": 1}):
            self.assertEqual(run(good, **kw), c.FAIL, kw)
        for review, want in (({"can_finalize": True, "finalize_blockers": []}, c.PASS), (good, c.FAIL), ({}, c.FAIL)):
            k = c.Checks()
            prof = argparse.Namespace(get=lambda p, r=review: (200, r))
            g6.finalize_view(k, argparse.Namespace(name="合成", prof=prof, a=lambda t: t), [])
            self.assertEqual(k.status(), want, review)

    def test_m8_shape(self):
        """source 別の集計に、答案の総数（attempts）などが残っていれば FAIL。"""
        def entry():
            return {m: {"n": 0, "median": None} for m in ("format_gap", "delta")}

        extra, inner, lack = entry(), entry(), entry()
        extra["attempts"], inner["delta"]["attempts"] = 3, 3
        del lack["delta"]
        for reference, want in ((entry(), c.PASS), (extra, c.FAIL), (inner, c.FAIL), (lack, c.FAIL)):
            k = c.Checks()
            g6.m8_shape(k, "合成", {"sources": {"student_revision": entry(), "reference": reference}})
            self.assertEqual(k.status(), want, reference)

    def test_first_timeouts(self):
        """再実行で直った時間切れも、監督記録から数えること。読めない記録を0件にしないこと。"""
        tmp = Path(tempfile.mkdtemp(prefix="n1-l7-selftest-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, tmp)
        first = {"a": "case_timeout", "b": "case_timeout", "c": "case_timeout"}
        ran = {"enabled": True, "first_outcomes": first, "second_status": "ok",
               "second_outcomes": {"a": "completed", "b": "case_timeout", "c": "case_memory"}}
        cases = {  # 名前: (監督記録の retry、DB に残った時間切れの件数、初回、直った件数)
            "none": (None, 0, 0, 0), "not-retried": (None, 2, 2, 0), "retried": (ran, 1, 3, 1),
            "off": ({"enabled": False, "first_outcomes": first}, 3, 3, 0),
            "second-infra": ({**ran, "second_status": "infra_error"}, 3, 3, 0),
            "mismatch": (ran, 0, None, None), "broken-retry": ({"enabled": True}, 0, None, None),
            "other-run": (None, 0, None, None), "no-key": (None, 0, None, None), "not-json": (None, 0, None, None),
            "missing": (None, 0, None, None)}
        rows = []
        for name, (retry, final, _, _) in cases.items():
            rows.append({"run_id": name, "attempt_id": "a", "purpose": "f2p", "phase": "P2", "status": "ok", "result_json": "{}",
                         "cases": 30, "case_timeout": final})
            doc = {"run_id": "x" if name == "other-run" else name, **({} if name == "no-key" else {"retry": retry})}
            if name != "missing":
                d = tmp / "runner/runs" / name
                d.mkdir(parents=True)
                (d / "supervisor.json").write_text("{" if name == "not-json" else json.dumps(doc), "utf-8")
        got = g6.run_troubles([argparse.Namespace(data=tmp, q=lambda sql: rows)], {"base": argparse.Namespace(att="a")})
        self.assertEqual({r["run_id"]: (r["first_timeout"], r["recovered"]) for r in got}, {n: v[2:] for n, v in cases.items()})
        self.assertEqual(g6.retry_counts(got), {"first_timeout": 11, "recovered": 1, "unread_runs": 6})
        text = "\n".join(g6.trouble_table(got))
        self.assertIn("| ふつうの Run | 11 | 4 | 9 | 0 | 11 | 1 | 6 |", text)
        self.assertIn("| missing | 読めない（FileNotFoundError） | 読めない（FileNotFoundError） |", text)
        self.assertIn("| retried | 3 | 1 |", text)
        self.assertNotIn("| none |", text)

    def test_run_troubles(self):
        """わざと起こした分を、ふつうの Run の件数に混ぜないこと。"""
        def row(att, purpose, status, n, phase="P2"):
            return {"run_id": "r", "attempt_id": att, "purpose": purpose, "phase": phase, "status": status, "result_json": "{}",
                    "cases": 30, "case_timeout": n}

        def server(name, rows):
            return argparse.Namespace(data=Path("/tmp") / name, q=lambda sql: rows)

        got = g6.run_troubles([server("main", [row("a", "p2p", "ok", 1), row("b", "p1_contract", "ok", 2), row("b", "f2p", "ok", 9)]),
                               server("no-podman", [row("c", "p1_contract", "infra_error", 0)])],
                              {"base": argparse.Namespace(att="a"), "probe": argparse.Namespace(att="b")})
        self.assertEqual([r["deliberate"] for r in got], [False, False, True, True])
        text = "\n".join(g6.trouble_table(got))
        self.assertIn("| ふつうの Run | 2 | 2 | 3 | 0 |", text)
        self.assertIn("| わざと起こした Run | 2 | 1 | 9 | 1 |", text)
        # 無限ループの答案でも、P1 側の Run の時間切れと失敗はふつうの Run に数える。凍結版のない mutation は、わざとの分に残す
        got = g6.run_troubles([server("main", [row("b", "p2_contract", "ok", 4, "P1"), row("b", "p2_contract", "infra_error", 0, "P1"),
                                               row("b", "p2_contract", "ok", 5), row("b", "mutation", "ok", 6, None)])],
                              {"probe": argparse.Namespace(att="b")})
        self.assertEqual([r["deliberate"] for r in got], [False, False, True, True])
        text = "\n".join(g6.trouble_table(got))
        self.assertIn("| ふつうの Run | 2 | 1 | 4 | 1 |", text)
        self.assertIn("| main | probe | p2_contract | P1 | ok | 30 | 4 |", text)

    def test_points(self):
        """附表の数値例を配点から計算し直せること、点の違いと未判定が FAIL になること。"""
        def num(v):
            return {"num": g6.F(v).numerator, "den": g6.F(v).denominator}

        for name, p1, p2 in (("nega", 36, 27), ("negb", 32, 48)):
            plan = g6.PLAN[name]
            e = g6.expected_points(plan)
            self.assertEqual((e["p1"], e["p2"], e["total"]), (p1, p2, p1 + p2))
            good = {"slots": [{"slot_id": s, "value": num(v)} for s, v in e["slots"].items()],
                    **{k: num(e[k]) for k in ("p1", "p2", "total")}}
            for change, want in ((None, c.PASS), (num(g6.F(1, 7)), c.FAIL), ({"pending": True, "reason": "x"}, c.FAIL)):
                doc = json.loads(json.dumps(good))
                if change:
                    doc["slots"][0]["value"] = change
                k = c.Checks()
                g6.check_points(k, argparse.Namespace(name=name), plan, doc)
                self.assertEqual(k.status(), want, (name, change))


class Preflight(unittest.TestCase):
    """検収の前の CPU の確認（§9.23）の判定。podman は使わない。"""

    def judge(self, cpu, timeouts=0, infra=0):
        return preflight.judge(cpu, timeouts, infra, runs=5, max_median=15)

    def test_judge(self):
        s = [v * 1_000_000 for v in (7, 8, 9, 29, 6)]
        self.assertEqual(self.judge(s), ({"min": 6.0, "median": 8.0, "max": 29.0}, []))
        self.assertEqual(self.judge([15_000_000] * 5)[1], [])  # ちょうどは超えていない
        for cpu, timeouts, infra in (([15_000_001] * 5, 0, 0), (s, 1, 0), (s, 0, 1), (s[:4], 0, 0), (s[:4] + [None], 0, 0),
                                     ([None] * 5, 0, 0), ([], 0, 0)):
            with self.subTest(cpu=cpu, timeouts=timeouts, infra=infra):
                self.assertTrue(self.judge(cpu, timeouts, infra)[1])

    def test_cpu_usec(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "supervisor.json"
            self.assertIsNone(preflight.cpu_usec(path, "r1"))
            for doc, want in (({"run_id": "r1", "cgroup_cpu_usage_usec": 7}, 7), ({"run_id": "r2", "cgroup_cpu_usage_usec": 7}, None),
                              ({"run_id": "r1", "cgroup_cpu_usage_usec": None}, None), ({"run_id": "r1"}, None), ([], None)):
                with self.subTest(doc=doc):
                    path.write_text(json.dumps(doc), "utf-8")
                    self.assertEqual(preflight.cpu_usec(path, "r1"), want)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--candidate", required=True)
    ap.add_argument("--src", type=Path, default=SRC, help="候補をチェックアウトした作業ツリー（教材と製品をここから読む）")
    ap.add_argument("--image-digest", default="", help="渡すと、壊した G4 を隔離 worker でも動かす（podman を使う）")
    ns, rest = ap.parse_known_args()
    CANDIDATE, IMAGE, SRC = c.full_sha(ns.candidate), ns.image_digest, ns.src.resolve()
    unittest.main(argv=[sys.argv[0], *rest])
