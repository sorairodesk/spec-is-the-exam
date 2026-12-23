"""L0 の実際の契約ケースを隔離 worker で走らせる（podman と supervisor.IMAGE のイメージが必要）。

参照実装（materials/reference/<版>/library_submission.py）を学生コードとして worker に入れる。
ホストでは参照実装を import も exec もしない（バイト列を読んで run_cases に渡すだけ）。
期待値は監督側（n1.runner.suite）だけが読み、worker には台本だけを渡す。

確かめること：
- P1 の参照実装が p1_contract の30本（採点22件・前提検証8件）の期待値とすべて一致する。
- カードごとに、P1 の参照実装（元版）とカード後の参照実装（変更版）を別の Run で動かし、
  F2P は achieved（元版で fail、変更版で pass）、P2P は kept（両方で pass）になる。
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "src"))

from n1.runner import RunMeta, supervisor, suite  # noqa: E402

LID = "L-2026.12.22-2"
# 実行ごとに一意。同じ秒に別のプロセスが走らせても、コンテナ名が重ならない
STAMP = "%s-%s" % (time.strftime("%Y%m%dT%H%M%S"), uuid.uuid4().hex[:6])
# このテストの実行が作るコンテナ名の接頭辞（run_id はすべて ref-<STAMP>- で始める）
MINE = "n1-run-ref-%s-" % STAMP
REF = supervisor.REPO_ROOT / "materials" / "reference"
EXPECT_CLASS = {"F2P": "achieved", "P2P": "kept"}


def have_image():
    try:
        return subprocess.run(["podman", "image", "exists", supervisor.IMAGE]).returncode == 0
    except OSError:
        return False


def submission(version):
    # 学生コードとして扱うのでバイト列で読むだけ。契約は run_cases が公式のもので置き換える
    return {"library_submission.py": (REF / version / "library_submission.py").read_bytes()}


@unittest.skipUnless(have_image(), "worker image not built")
class ReferenceCasesTest(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        # 監督記録は常用のデータディレクトリに書かない（N1_DATA_DIR があればそちらを使う）
        tmp = tempfile.TemporaryDirectory(prefix="n1l2ref-")
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"N1_DATA_DIR": os.environ.get("N1_DATA_DIR") or tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def tearDown(self):
        # このテストの実行が作ったコンテナだけを見る（ほかのテスト・層の podman と並行しても誤検知しない）
        out = subprocess.run(["podman", "ps", "-a", "--filter", "name=" + MINE, "--format", "{{.Names}}"],
                             capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual([n for n in out if n.startswith(MINE)], [], "container left behind")

    def test_p1_contract_on_p1_reference(self):
        cases = suite.load_suite("p1_contract")
        idx = suite.load_index()
        self.assertEqual(len(cases), 30)
        res, verdicts = suite.run_suite(code_files=submission("p1"), cases=cases, limits_id=LID,
                                        run_meta=RunMeta("ref-%s-p1-contract" % STAMP), retry_timeouts=False)
        self.assertEqual(res.status, "ok", res.infra_reason)
        scored = idx["p1_contract_scored_ids"]
        pre = idx["p1_precondition_ids"]
        n_scored = sum(1 for c in scored if verdicts[c].verdict == "pass")
        n_pre = sum(1 for c in pre if verdicts[c].verdict == "pass")
        bad = {c: (v.verdict, v.diff) for c, v in verdicts.items() if v.verdict != "pass"}
        print("\nREF p1_contract on p1: scored %d/%d, precondition %d/%d, mismatches=%s" % (
            n_scored, len(scored), n_pre, len(pre), json.dumps(bad, ensure_ascii=False)))
        for c, v in verdicts.items():
            with self.subTest(case=c):
                self.assertEqual(v.verdict, "pass", v.diff)

    def _card(self, suite_name, version):
        cases = suite.load_suite(suite_name)
        pr = suite.run_pair(before_files=submission("p1"), after_files=submission(version), cases=cases,
                            limits_id=LID, run_id_prefix="ref-%s-%s" % (STAMP, suite_name), retry_timeouts=False)
        self.assertTrue(pr.comparable, pr.problems)
        self.assertEqual(pr.before.image_digest, pr.after.image_digest)
        ok = {c.case_id: pr.classes[c.case_id] == EXPECT_CLASS[c.purpose] for c in cases}
        by_purpose = {}
        for c in cases:
            n, d = by_purpose.get(c.purpose, (0, 0))
            by_purpose[c.purpose] = (n + ok[c.case_id], d + 1)
        bad = {c.case_id: {"class": pr.classes[c.case_id], "before": pr.before_verdicts[c.case_id].diff,
                           "after": pr.after_verdicts[c.case_id].diff} for c in cases if not ok[c.case_id]}
        print("\nREF %s p1->%s: %s, mismatches=%s" % (
            suite_name, version, ", ".join("%s %d/%d" % (p, n, d) for p, (n, d) in sorted(by_purpose.items())),
            json.dumps(bad, ensure_ascii=False)))
        for c in cases:
            with self.subTest(case=c.case_id):
                self.assertEqual(pr.classes[c.case_id], EXPECT_CLASS[c.purpose],
                                 (pr.before_verdicts[c.case_id], pr.after_verdicts[c.case_id]))

    def test_card_c2(self):
        self._card("c2", "c2")

    def test_card_c1(self):
        self._card("c1", "c1")

    def test_card_c6(self):
        self._card("c6", "c6")


if __name__ == "__main__":
    unittest.main()
