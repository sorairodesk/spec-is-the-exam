"""case_timeout のケースの再実行（supervisor.run_cases）。

偽の実行（run_container を差し替える）で分岐を確かめ、podman のテストで本物の container の後始末を確かめる。
"""
import base64
import dataclasses
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))

from n1.runner import RunMeta, limits, run_cases  # noqa: E402
from n1.runner import supervisor  # noqa: E402

LID = "L-2026.12.22-2"
CONTRACT = b"# contract\n"


def _fake_container(plan, calls):
    """plan は 1 回の呼び出しごとの挙動の列。"infra" か、case_id -> outcome（"omit" は結果を返さない）の dict。"""

    def fake(*, run_id, lim, stdin_bytes, image=None, record_dir=None, note="", summary_parser=None, **_kw):
        payload = json.loads(stdin_bytes.decode())
        behaviour = plan[len(calls)]
        calls.append({"run_id": run_id, "record_dir": record_dir, "note": note, "limits_id": lim.limits_id,
                      "image": image, "case_ids": [c["script"]["case_id"] for c in payload["cases"]],
                      "run_nonce": payload["run_nonce"],
                      "nonces": {c["script"]["case_id"]: c["request_nonce"] for c in payload["cases"]},
                      "code_files": payload["code_files"], "limits": payload["limits"]})
        rec = supervisor.ContainerRecord(
            run_id=run_id, container_name="n1-run-%s-%s" % (run_id, uuid.uuid4().hex[:8]), image=image or "img",
            image_digest="sha256:" + "a" * 64, limits_id=lim.limits_id, limits={}, podman_args=[],
            started_utc="2026-12-22T00:00:00.000Z", started_jst="x", note=note)
        chan = b""
        if behaviour == "infra":
            rec.launched, rec.error = False, "podman: boom"
        else:
            rec.launched, rec.exit_code, rec.cause, rec.cause_basis, rec.reclaimed = True, 0, "none", "harness_summary", True
            lines = []
            for c in payload["cases"]:
                cid = c["script"]["case_id"]
                outcome = behaviour.get(cid, "completed")
                if outcome == "omit":
                    continue
                steps = [{"index": 0, "kind": "return", "value": 1, "exception": None}] if outcome == "completed" else []
                lines.append({"type": "case", "run_id": run_id, "case_id": cid, "request_nonce": c["request_nonce"],
                              "result": {"outcome": outcome, "steps": steps, "wall_ms": 5,
                                         "stdout_b64": "", "stderr_b64": ""}})
            lines.append({"type": "summary", "run_id": run_id, "run_nonce": payload["run_nonce"], "cases_run": len(lines),
                          "children_cpu_ms": 0, "self_cpu_ms": 0, "oom_kill": 0, "cgroup_cpu_usage_usec": None})
            chan = ("\n".join(json.dumps(x) for x in lines) + "\n").encode()
        rec.ended_utc = "2026-12-22T00:00:01.000Z"
        if summary_parser is not None and rec.launched:
            rec.harness_summary = summary_parser(chan)
        supervisor._write_record(record_dir, rec)
        return rec, b"", b"", chan
    return fake


def _scripts(*ids):
    return [{"schema": "n1.case/v1", "case_id": c, "purpose": "F2P", "card": None, "ac_ids": [], "steps": []}
            for c in ids]


def _full_disk_for(fragment):
    """fragment を含むパスへの書き込みだけを、容量不足で失敗させる open。"""
    def fake(path, mode="r", *args, **kwargs):
        if "w" in mode and fragment in str(path):
            raise OSError(28, "No space left on device")
        return open(path, mode, *args, **kwargs)
    return fake


class RetryFakeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="n1retry")
        self.addCleanup(shutil.rmtree, self.tmp)
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("N1_DATA_DIR", None)
        self.calls = []

    def go(self, plan, ids=("c1", "c2", "c3"), run_id="r1", **kw):
        with mock.patch.object(supervisor, "run_container", _fake_container(plan, self.calls)):
            return run_cases(code_files={"library_submission.py": b"x = 1\n"}, case_scripts=_scripts(*ids),
                             limits_id=LID, run_meta=RunMeta(run_id), contract=CONTRACT, image="img1",
                             data_dir=self.tmp, **kw)

    def record(self, res, sub=""):
        with open(os.path.join(os.path.dirname(res.supervisor_log_ref), sub, "supervisor.json")) as f:
            return json.load(f)

    def outcomes(self, res):
        return {c.case_id: c.outcome for c in res.cases}

    def test_no_timeout_does_not_start_second_run(self):
        res = self.go([{"c2": "case_memory"}])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(res.status, "ok")
        self.assertEqual(self.outcomes(res), {"c1": "completed", "c2": "case_memory", "c3": "completed"})
        self.assertIsNone(self.record(res)["retry"])

    def test_second_run_completes_and_replaces_only_that_case(self):
        res = self.go([{"c2": "case_timeout"}, {}])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(res.status, "ok")
        self.assertIsNone(res.infra_reason)
        self.assertEqual(self.outcomes(res), {"c1": "completed", "c2": "completed", "c3": "completed"})
        self.assertEqual([c.case_id for c in res.cases], ["c1", "c2", "c3"])
        first, second = self.calls
        self.assertEqual(second["case_ids"], ["c2"])
        # 上限・イメージ・コードは同じ。nonce は新しい。記録の置き場所は別
        self.assertEqual((second["limits_id"], second["code_files"], second["limits"]),
                         (first["limits_id"], first["code_files"], first["limits"]))
        # イメージは初回に使った Image ID に固定する（タグではなく ID）
        self.assertEqual(second["image"], "a" * 64)
        self.assertNotEqual(second["run_nonce"], first["run_nonce"])
        self.assertNotEqual(second["nonces"]["c2"], first["nonces"]["c2"])
        self.assertNotEqual(second["record_dir"], first["record_dir"])
        # 結果の nonce は採用した 2 回目のもの
        c2 = [c for c in res.cases if c.case_id == "c2"][0]
        self.assertEqual(c2.request_nonce, second["nonces"]["c2"])
        # 両方の監督記録から、再実行したケースと 1 回目の結果が読める
        rec = self.record(res)
        self.assertEqual(rec["retry"]["cases"], ["c2"])
        self.assertEqual(rec["retry"]["first_outcomes"], {"c2": "case_timeout"})
        self.assertEqual(rec["retry"]["second_outcomes"], {"c2": "completed"})
        rec2 = self.record(res, supervisor.RETRY_DIR)
        self.assertIn("retry of r1: c2", rec2["note"])
        self.assertTrue(os.path.exists(os.path.join(os.path.dirname(res.supervisor_log_ref), supervisor.RETRY_DIR,
                                                    "c2.stdout")))

    def test_retry_has_its_own_run_id_and_is_linked_to_first(self):
        res = self.go([{"c2": "case_timeout"}, {}])
        first, second = self.calls
        self.assertEqual(first["run_id"], "r1")
        self.assertEqual(second["run_id"], "r1-retry1")
        self.assertNotEqual(second["run_id"], first["run_id"])
        self.assertEqual(res.run_id, "r1")
        rec = self.record(res)
        self.assertEqual((rec["retry"]["first_run_id"], rec["retry"]["retry_run_id"]), ("r1", "r1-retry1"))
        self.assertEqual(self.record(res, supervisor.RETRY_DIR)["run_id"], "r1-retry1")

    def test_long_run_id_gets_distinct_retry_id_within_limit(self):
        # 初回と同じ ID になる、先頭 100 文字が共通で別の Run と衝突する、128 文字を超える、のどれもないこと
        a = "a" * 100 + "-retry1"
        b = "a" * 100 + "-retry2"
        ids = {}
        for rid in (a, b, "a" * 128):
            self.calls.clear()
            self.go([{"c2": "case_timeout"}, {}], run_id=rid)
            first, second = self.calls
            self.assertEqual(first["run_id"], rid)
            self.assertNotEqual(second["run_id"], rid)
            self.assertTrue(supervisor.is_safe_id(second["run_id"]), second["run_id"])
            self.assertLessEqual(len(second["run_id"]), 128)
            ids[rid] = second["run_id"]
        self.assertEqual(len(set(ids.values())), 3)

    def test_retry_record_save_failure_is_infra_error(self):
        orig = supervisor._write_record
        seen = []

        def flaky(record_dir, rec):
            # 偽の container が 1 回書いたあと、run_cases が確定させる 2 回目の保存で失敗させる
            if os.path.basename(record_dir.rstrip("/")) == supervisor.RETRY_DIR:
                seen.append(record_dir)
                if len(seen) >= 2:
                    raise OSError(28, "No space left on device")
            return orig(record_dir, rec)

        with mock.patch.object(supervisor, "_write_record", flaky):
            res = self.go([{"c2": "case_timeout"}, {}])
        self.assertEqual(res.status, "infra_error")
        self.assertIn("record", res.infra_reason)
        self.assertEqual(self.outcomes(res)["c2"], "case_timeout")

    def test_first_record_save_failure_after_retry_is_infra_error(self):
        orig = supervisor._write_record

        def flaky(record_dir, rec):
            if rec.retry and rec.retry.get("enabled"):
                raise OSError(28, "No space left on device")
            return orig(record_dir, rec)

        with mock.patch.object(supervisor, "_write_record", flaky):
            res = self.go([{"c2": "case_timeout"}, {}])
        self.assertEqual(res.status, "infra_error")

    def test_retry_output_save_failure_keeps_first_results(self):
        with mock.patch.object(supervisor, "open", _full_disk_for(os.sep + supervisor.RETRY_DIR + os.sep + "c2."),
                               create=True):
            res = self.go([{"c2": "case_timeout"}, {}])
        self.assertEqual(res.status, "infra_error")
        self.assertIn("could not be saved", res.infra_reason)
        self.assertEqual(res.run_id, "r1")
        self.assertEqual(self.outcomes(res), {"c1": "completed", "c2": "case_timeout", "c3": "completed"})
        self.assertEqual(self.record(res)["retry"]["second_status"], "infra_error")

    def test_first_run_output_save_failure_is_infra_error(self):
        with mock.patch.object(supervisor, "open", _full_disk_for("c2.stdout"), create=True):
            res = self.go([{"c2": "case_timeout"}])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(res.status, "infra_error")
        self.assertIn("could not be saved", res.infra_reason)
        self.assertEqual(self.outcomes(res), {"c1": "completed", "c2": "case_timeout", "c3": "completed"})
        self.assertEqual([c.stdout_ref for c in res.cases if c.case_id == "c2"], [None])

    def test_first_run_final_record_save_failure_is_infra_error(self):
        orig = supervisor._write_record

        def flaky(record_dir, rec):
            if rec.cases:  # 偽の container が書いたあと、ケースの記録を足して確定させる保存
                raise OSError(28, "No space left on device")
            return orig(record_dir, rec)

        with mock.patch.object(supervisor, "_write_record", flaky):
            res = self.go([{}])
        self.assertEqual(res.status, "infra_error")
        self.assertIn("record", res.infra_reason)
        self.assertEqual(len(res.cases), 3)

    def test_record_update_failure_with_retry_disabled_is_infra_error(self):
        orig = supervisor._write_record

        def flaky(record_dir, rec):
            if rec.retry:
                raise OSError(28, "No space left on device")
            return orig(record_dir, rec)

        with mock.patch.object(supervisor, "_write_record", flaky):
            res = self.go([{"c2": "case_timeout"}], retry_timeouts=False)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(res.status, "infra_error")
        self.assertIn("record", res.infra_reason)
        self.assertEqual(self.outcomes(res)["c2"], "case_timeout")

    def test_image_digest_mismatch_does_not_merge(self):
        orig = supervisor._run_once
        n = []

        def once(**kw):
            res, rec = orig(**kw)
            n.append(1)
            if len(n) == 2:
                res = dataclasses.replace(res, image_digest="sha256:" + "b" * 64)
            return res, rec

        with mock.patch.object(supervisor, "_run_once", once):
            res = self.go([{"c2": "case_timeout"}, {}])
        self.assertEqual(res.status, "infra_error")
        self.assertIn("digest", res.infra_reason)
        self.assertEqual(self.outcomes(res)["c2"], "case_timeout")

    def test_retry_can_be_disabled_and_first_timeout_is_recorded(self):
        res = self.go([{"c2": "case_timeout"}], retry_timeouts=False)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(res.status, "ok")
        self.assertEqual(self.outcomes(res)["c2"], "case_timeout")
        rec = self.record(res)["retry"]
        self.assertFalse(rec["enabled"])
        self.assertEqual(rec["first_outcomes"], {"c2": "case_timeout"})

    def test_several_timeouts_share_one_second_run(self):
        res = self.go([{"c1": "case_timeout", "c3": "case_timeout"}, {"c1": "completed", "c3": "case_timeout"}])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[1]["case_ids"], ["c1", "c3"])
        self.assertEqual(self.outcomes(res), {"c1": "completed", "c2": "completed", "c3": "case_timeout"})
        self.assertEqual(res.status, "ok")

    def test_timeout_twice_stays_case_timeout(self):
        res = self.go([{"c2": "case_timeout"}, {"c2": "case_timeout"}])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(res.status, "ok")
        self.assertEqual(self.outcomes(res)["c2"], "case_timeout")

    def test_other_outcome_on_second_run_is_used(self):
        res = self.go([{"c2": "case_timeout"}, {"c2": "case_memory"}])
        self.assertEqual(self.outcomes(res)["c2"], "case_memory")
        self.assertEqual(len(self.calls), 2)

    def test_second_run_missing_case_stays_missing(self):
        res = self.go([{"c2": "case_timeout"}, {"c2": "omit"}])
        self.assertEqual(res.status, "ok")
        self.assertEqual(self.outcomes(res)["c2"], "missing")
        self.assertEqual(len(self.calls), 2)

    def test_second_run_infra_error_makes_whole_run_infra_error(self):
        res = self.go([{"c2": "case_timeout"}, "infra"])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(res.status, "infra_error")
        self.assertIn("retry", res.infra_reason)
        self.assertIn("boom", res.infra_reason)
        self.assertEqual(self.record(res)["retry"]["second_status"], "infra_error")

    def test_first_run_infra_error_does_not_retry(self):
        res = self.go(["infra"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(res.status, "infra_error")

    def test_retry_happens_only_once(self):
        # 3 回目の呼び出しは計画にない（IndexError になる）。2 回で止まることを確かめる
        res = self.go([{"c2": "case_timeout"}, {"c2": "case_timeout"}])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(res.status, "ok")


class RetryRemoteTest(unittest.TestCase):
    def test_retry_flag_goes_through_the_request(self):
        from n1.runner import remote
        seen = {}

        def run(**kw):
            seen.update(kw)
            raise ValueError("stop")

        req = {"protocol": remote.PROTOCOL, "image": "a" * 64, "run_meta": {"run_id": "r"}, "case_scripts": [],
               "limits_id": LID, "contract": "", "code_files": {}}
        remote.handle_request(dict(req), run)
        self.assertNotIn("retry_timeouts", seen)
        remote.handle_request(dict(req, retry_timeouts=False), run)
        self.assertIs(seen.get("retry_timeouts"), False)
        self.assertEqual(remote.handle_request(dict(req, retry_timeouts="no"), run)["error"], "ValueError")

    def test_socket_wait_covers_two_runs(self):
        from n1.runner import remote
        lim = limits.get(LID)
        src = open(remote.__file__).read()
        self.assertIn("run_wall_s * 4 + 180", src)
        self.assertGreaterEqual(lim.run_wall_s * 4 + 180, 2 * (lim.run_wall_s + 60) + 180)


def have_image():
    try:
        return subprocess.run(["podman", "image", "exists", supervisor.IMAGE]).returncode == 0
    except OSError:
        return False


STAMP = "%s-%s" % (uuid.uuid4().hex[:6], os.getpid())
MINE = "n1-run-retry-%s-" % STAMP


def my_containers():
    out = subprocess.run(["podman", "ps", "-a", "--filter", "name=" + MINE, "--format", "{{.Names}}"],
                         capture_output=True, text=True, check=True).stdout.split()
    return [n for n in out if n.startswith(MINE)]


@unittest.skipUnless(have_image(), "worker image not built")
class RetryPodmanTest(unittest.TestCase):
    def make_data_dir(self):
        tmp = tempfile.TemporaryDirectory(prefix="n1retrypm")
        self.addCleanup(tmp.cleanup)
        return tmp.name

    def test_retry_output_save_failure_leaves_no_container(self):
        contract = open(os.path.join(HERE, "dummy", "library_contract.py"), "rb").read()
        code = b"def init_library(**k): return None\ndef spin(**k):\n    while True: pass\n"
        scripts = [{"schema": "n1.case/v1", "case_id": "K-spin", "purpose": "F2P", "card": None, "ac_ids": [],
                    "steps": [{"call": "spin", "args": {}}]}]
        tmp = self.make_data_dir()
        run_id = "retry-%s-full" % STAMP
        with mock.patch.dict(os.environ, {}), \
                mock.patch.object(supervisor, "open", _full_disk_for(os.sep + supervisor.RETRY_DIR + os.sep + "K-"),
                                  create=True):
            os.environ.pop("N1_DATA_DIR", None)
            res = run_cases(code_files={"library_contract.py": contract, "library_submission.py": code},
                            case_scripts=scripts, limits_id=LID, run_meta=RunMeta(run_id), data_dir=tmp)
        self.assertEqual(res.status, "infra_error", res.infra_reason)
        self.assertIn("could not be saved", res.infra_reason)
        self.assertEqual([(c.case_id, c.outcome) for c in res.cases], [("K-spin", "case_timeout")])
        self.assertEqual(my_containers(), [], "container left behind")

    def test_infinite_loop_times_out_twice_and_nothing_is_left(self):
        contract = open(os.path.join(HERE, "dummy", "library_contract.py"), "rb").read()
        code = ("def init_library(**k): return None\n"
                "def spin(**k):\n    while True: pass\n"
                "def fine(**k): return 1\n").encode()
        scripts = [{"schema": "n1.case/v1", "case_id": cid, "purpose": "F2P", "card": None, "ac_ids": [],
                    "steps": [{"call": call, "args": {}}]}
                   for cid, call in (("K-spin", "spin"), ("K-fine", "fine"))]
        tmp = self.make_data_dir()
        run_id = "retry-%s" % STAMP
        with mock.patch.dict(os.environ, {}):
            os.environ.pop("N1_DATA_DIR", None)
            res = run_cases(code_files={"library_contract.py": contract, "library_submission.py": code},
                            case_scripts=scripts, limits_id=LID, run_meta=RunMeta(run_id), data_dir=tmp)
        self.assertEqual(res.status, "ok", res.infra_reason)
        got = {c.case_id: c.outcome for c in res.cases}
        with open(res.supervisor_log_ref) as f:
            rec = json.load(f)
        # 無限ループは 2 回とも時間切れで、従来どおり不合格のまま
        self.assertEqual(got["K-spin"], "case_timeout")
        self.assertIn("K-spin", rec["retry"]["cases"])
        self.assertEqual(rec["retry"]["second_outcomes"]["K-spin"], "case_timeout")
        # 他のケースの結果は変わらない。PC が混んで K-fine も 1 回目で時間切れになったときだけ、再実行の対象に入る
        if "K-fine" in rec["retry"]["cases"]:
            self.assertIn(got["K-fine"], ("completed", "case_timeout"))
        else:
            self.assertEqual(got["K-fine"], "completed")
            self.assertEqual(rec["retry"]["cases"], ["K-spin"])
        with open(os.path.join(os.path.dirname(res.supervisor_log_ref), supervisor.RETRY_DIR, "supervisor.json")) as f:
            rec2 = json.load(f)
        self.assertTrue(rec["reclaimed"] and rec2["reclaimed"])
        self.assertNotEqual(rec["container_name"], rec2["container_name"])
        out = subprocess.run(["podman", "ps", "-a", "--filter", "name=n1-run-" + run_id, "--format", "{{.Names}}"],
                             capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual(out, [], "container left behind")


if __name__ == "__main__":
    unittest.main()
