"""検収の実行器が、誤りをちゃんと FAIL にするかを調べる。合成データだけを使い、封印した集合は使わない。

  python3 acceptance/selftest.py --candidate <40桁> [--image-digest sha256:<64桁>]

podman は、--image-digest を渡したときだけ使う。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as c  # noqa: E402
import g1  # noqa: E402
import g4  # noqa: E402
import g6  # noqa: E402

HERE = Path(__file__).resolve().parent
SRC = HERE.parent
CANDIDATE = ""
IMAGE = ""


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
        return r.finish()["verdict"]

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
            self.assertEqual(r.finish()["verdict"], want)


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


class G6Rules(unittest.TestCase):
    """サーバーを使わずに、G6 の行の決め方と点の計算を調べる。"""

    def rows(self, book):
        r = c.Result("G6", "trial", {}, list(g6.ROWS))
        r.pre.true("前提", True)
        book.finish(r)
        return {k: v["status"] for k, v in r.rows.items()}, r.finish()["verdict"]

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
