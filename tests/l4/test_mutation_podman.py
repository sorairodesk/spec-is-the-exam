"""参照実装を学生の P2 として隔離 worker で動かし、6 テンプレートのペアが学生版で採用されることと、
G4 の 5 行の Q2 の値が実測でも期待どおりになることを確かめる（podman と worker イメージが必要）。

参照実装はバイト列として run_cases に渡すだけで、ホストでは import も exec もしない。
"""

import subprocess
import time
import unittest

from n1.mutation import QuizPair, build_quiz_pair, project
from n1.runner import run_cases, supervisor

from l4_helpers import MATERIALS
from mutation_helpers import TEMPLATE_IDS, reference_files, template

STAMP = time.strftime("%Y%m%dT%H%M%S")
PREFIX = "l4mut-%s" % STAMP


def have_image():
    try:
        return subprocess.run(["podman", "image", "exists", supervisor.IMAGE]).returncode == 0
    except OSError:
        return False


def as_steps(case_result):
    out = []
    for s in case_result.steps:
        d = {"kind": s.kind}
        if s.kind == "return":
            d["value"] = s.value
        if s.kind == "raise":
            d["exception"] = s.exception
        out.append(d)
    return out


@unittest.skipUnless(have_image(), "worker image not built")
class ReferencePairsOnWorkerTest(unittest.TestCase):
    def tearDown(self):
        out = subprocess.run(["podman", "ps", "-a", "--filter", "name=n1-run-%s" % PREFIX, "--format", "{{.Names}}"],
                             capture_output=True, text=True).stdout.strip()
        self.assertEqual(out, "", "container left behind")

    def test_reference_pairs_and_g4(self):
        import json
        g4 = {r["template_id"]: r for r in json.loads((MATERIALS / "expected/g4/g4.json").read_text("utf-8"))["rows"]}
        seen = {}

        def runner(**kw):
            res = run_cases(**kw)
            seen[kw["run_meta"].run_id] = res
            return res

        report = []
        for tid in TEMPLATE_IDS:
            with self.subTest(template=tid):
                t = template(tid)
                base = t.reference_pair["base_reference"].split("/")[1]
                pair = build_quiz_pair(reference_files(base), t, runner=runner, run_prefix="%s-%s" % (PREFIX, base))
                self.assertIsInstance(pair, QuizPair, pair)
                self.assertEqual(pair.source, "student_revision")
                self.assertEqual(pair.mutant_sha256, t.reference_pair["mutant_sha256"])
                row = g4.get(tid)
                if row is None:
                    continue
                cid = t.cases["yes"].case_id
                orig = next(c for c in seen[pair.original_run_id].cases if c.case_id == cid)
                mut = next(c for c in seen[pair.mutant_run_id].cases if c.case_id == cid)
                got_o = project(as_steps(orig), row["q2_projection"])
                got_m = project(as_steps(mut), row["q2_projection"])
                self.assertEqual(got_o, row["q2_original"])
                self.assertEqual(got_m, row["q2_mutant"])
                report.append((row["g4_id"], tid, got_o, got_m, seen[pair.original_run_id].image_digest[:19]))
        print("\nG4 実測（隔離 worker）:", report)


if __name__ == "__main__":
    unittest.main()
