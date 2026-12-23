"""検収の実行器が、誤りをちゃんと FAIL にするかを調べる。合成データだけを使い、封印した集合は使わない。

  python3 acceptance/selftest.py --candidate <40桁> [--image-digest sha256:<64桁>]

podman は、--image-digest を渡したときだけ使う。
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as c  # noqa: E402
import g1  # noqa: E402
import g4  # noqa: E402
import g6  # noqa: E402
import g6_class  # noqa: E402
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
        self.assertTrue(self.allowed(HERE.parent / "docs/reports/acceptance-zz.json"))
        for bad in (SRC / "materials/expected/g4/g4.json", HERE.parent / "docs/reports/other.json", "/tmp/a.json", "/tmp/n1-l7-a.json",
                    self.dir / "../x/a.json", self.dir / "a.txt", Path.home() / "a.json"):
            self.assertFalse(self.allowed(bad), bad)
        self.assertFalse(self.allowed(self.dir / "a.json", self.dir / "a.json"))
        self.assertFalse(self.allowed(self.dir / "set/a.json", sealed=self.dir / "set"))
        self.assertFalse(self.allowed(self.dir / "src/a.json", src=self.dir / "src"))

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


class G1Synthetic(unittest.TestCase):
    """開発用 fixture と G2 の固定した期待値から、小さな合成の「封印」を作る。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="n1-l7-g1-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.dir)
        self.set = self.dir / "set"
        self.set.mkdir()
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
        self.seal()

    def seal(self):
        files = {p.name: c.file_sha(p) for p in sorted(self.set.iterdir()) if p.name != "SHA256SUMS"}
        sums = "".join(f"{s}  {n}\n" for n, s in sorted(files.items()))
        (self.set / "SHA256SUMS").write_text(sums, "utf-8")
        (self.dir / "ledger.md").write_text("\n".join([
            f"- まとめのハッシュ: `{hashlib.sha256(sums.encode()).hexdigest()}`",
            *[f"| `{s}` | `{n}` |" for n, s in files.items()],
            *[f"| {r} | {a} | {b} | {n} |" for r, (a, b, n) in self.counts.items()]]) + "\n", "utf-8")

    def run_g1(self, *extra, mode="trial", ledger=True, sealed=None):
        args = [sys.executable, "-B", str(HERE / "g1.py"), "--src", str(SRC), "--candidate", CANDIDATE, "--mode", mode,
                "--sealed", str(sealed or self.set), "--ruleset", self.versions[0], "--dictionary", self.versions[1],
                "--out", str(self.dir / "out.json"), "--report", str(self.dir / "out.md"),
                "--data", str(self.dir / "data"), *extra]
        if ledger:
            args += ["--ledger-file", str(self.dir / "ledger.md")]
        p = subprocess.run(args, capture_output=True, text=True)
        out = self.dir / "out.json"
        return p, json.loads(out.read_text("utf-8")) if out.exists() else None

    def test_agreement(self):
        p, doc = self.run_g1()
        self.assertIsNotNone(doc, p.stderr)
        self.assertEqual(doc["total"]["judged"], 42)
        self.assertEqual((doc["total"]["FP"], doc["total"]["FN"], doc["misjudgements"]), (0, 0, []))
        self.assertTrue(doc["nonoverlap"]["overlaps"], "同じ fixture なので重複が見つかるはず")
        lacking = {r for r, (a, b, _) in self.counts.items() if not a or not b}
        status = {r["id"]: r["status"] for r in doc["rows"]}
        self.assertEqual(status.pop(g1.NONOVERLAP), c.UNEVALUATED, "一致があれば人が決める")
        self.assertEqual({r for r, s in status.items() if s != c.PASS}, lacking)
        self.assertNotIn(str(self.set), (self.dir / "out.json").read_text("utf-8") + (self.dir / "out.md").read_text("utf-8"))

    def test_wrong_annotation_is_reported(self):
        f = self.set / "annotation-01.json"
        d = json.loads(f.read_text("utf-8"))
        old = d["rules"][0]["status"]
        d["rules"][0]["status"] = "flag" if old == "pass" else "pass"
        f.write_text(json.dumps(d), "utf-8")
        self.seal()
        _, doc = self.run_g1()
        self.assertEqual([(j["spec"], j["rule"]) for j in doc["misjudgements"]], [("spec-01.json", "F01")])
        self.assertEqual(doc["total"]["FN"] + doc["total"]["FP"], 1)
        self.assertEqual({r["id"]: r["status"] for r in doc["rows"]}["F01"], c.FAIL, "台帳の件数と違う")

    def test_tampering_stops(self):
        with (self.set / "spec-02.json").open("a") as f:
            f.write("\n")
        p, doc = self.run_g1()
        self.assertEqual((p.returncode, doc["verdict"], doc["counts"][c.NOT_RUN]), (1, c.FAIL, 15))
        self.assertNotIn("judgements", doc)

    def test_extra_file_stops(self):
        (self.set / "extra.txt").write_text("x")
        self.assertIn("stopped", self.run_g1()[1])

    def test_unknown_annotation_shape(self):
        (self.set / "annotation-03.json").write_text(json.dumps({"labels": []}), "utf-8")
        self.seal()
        _, doc = self.run_g1()
        self.assertEqual((doc["verdict"], doc["total"]["judged"]), (c.FAIL, 28))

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
        g1.evaluate(res, self.set, ledger, {}, "r", "d", keys, {}, gate)
        self.assertEqual(len(res.extra["judgements"]), 0)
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
        subprocess.run(["git", "clone", "-q", "--shared", "--no-checkout", str(SRC), str(self.src)], check=True)
        self.git("checkout", "-q", "--detach", CANDIDATE)

    def git(self, *a):
        return subprocess.run(["git", "-C", str(self.src), "-c", "user.name=selftest", "-c", "user.email=selftest@invalid", *a],
                              check=True, capture_output=True, text=True).stdout.strip()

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

    def test_troubles(self):
        rows = [{"runs": [{"case_timeout": 2, "status": "ok"}, {"case_timeout": 0, "status": "infra_error"}]}, {}]
        self.assertEqual(g4.troubles(rows), {"runs": 2, "case_timeout": 2, "infra_error": 1})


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
        """イメージや harness の起動の失敗を、無限ループを止めた証拠に数えない。"""
        def run(reason):
            return {"infra_reason": reason}
        self.assertTrue(g6.over_limit([run(None)], [{"outcome": "case_timeout", "n": 3}]))
        self.assertTrue(g6.over_limit([run("worker terminated: cause=cpu(cgroup); exit=137")], []))
        for runs, cases in (([], []), ([run("supervisor: no such image")], []), ([run("worker terminated: cause=infra; exit=125")], []),
                            ([run(None)], [{"outcome": "return", "n": 3}]), ([run(None)], [{"outcome": "case_timeout", "n": 0}]),
                            ([run("worker terminated: cause=cpu(cgroup)"), run("supervisor: x")], [])):
            self.assertFalse(g6.over_limit(runs, cases), (runs, cases))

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

    def test_run_troubles(self):
        """わざと起こした分を、ふつうの Run の件数に混ぜないこと。"""
        def row(att, purpose, status, n):
            return {"run_id": "r", "attempt_id": att, "purpose": purpose, "status": status, "result_json": "{}",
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


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--candidate", required=True)
    ap.add_argument("--src", type=Path, default=SRC, help="候補をチェックアウトした作業ツリー（教材と製品をここから読む）")
    ap.add_argument("--image-digest", default="", help="渡すと、壊した G4 を隔離 worker でも動かす（podman を使う）")
    ns, rest = ap.parse_known_args()
    CANDIDATE, IMAGE, SRC = c.full_sha(ns.candidate), ns.image_digest, ns.src.resolve()
    unittest.main(argv=[sys.argv[0], *rest])
