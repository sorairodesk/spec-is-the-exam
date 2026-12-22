"""n1.runner.remote：web と実行器を Unix ソケットで分ける受け渡し。podman は使わない（run を差し替える）。"""
import os
import stat
import tempfile
import threading
import unittest
from unittest import mock

from n1.contracts import CaseResult, RunResult, StepObservation
from n1.runner import remote, supervisor

IMG = "a" * 64


def _result(run_id: str) -> RunResult:
    steps = (StepObservation(0, "state", None, None), StepObservation(1, "return", {"k": [1, "x", None]}, None),
             StepObservation(2, "raise", None, "KeyError"))
    cases = (CaseResult("c1", "n1", "completed", steps, "/x/c1.stdout", "/x/c1.stderr", 12),
             CaseResult("c2", "n2", "missing", (), None, None, 0))
    return RunResult(run_id, "n1.run/v1", "ok", None, "sha256:" + IMG, "L-1", cases,
                     "2026-12-22T00:00:00.000Z", "2026-12-22T00:00:01.000Z", "/x/supervisor.json")


class RemoteTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="n1rem")
        self.path = os.path.join(self.dir, "runner.sock")
        self.calls = []
        self.stop = threading.Event()
        ready = threading.Event()

        def fake_run(**kw):
            self.calls.append(kw)
            if kw["run_meta"].run_id == "bad":
                raise ValueError("unsafe run_id")
            if kw["run_meta"].run_id == "boom":
                raise RuntimeError("podman is gone")
            return _result(kw["run_meta"].run_id)

        self.t = threading.Thread(target=remote.serve, args=(self.path,),
                                  kwargs={"run": fake_run, "ready": ready, "stop": self.stop}, daemon=True)
        self.t.start()
        self.assertTrue(ready.wait(5))
        self.lim = mock.patch.object(remote.limits_mod, "get", return_value=mock.Mock(run_wall_s=5))
        self.lim.start()

    def tearDown(self):
        self.lim.stop()
        self.stop.set()
        self.t.join(5)

    def call(self, run_id="run_1", image=IMG):
        return remote.run_cases(self.path, code_files={"library.py": b"\x00\xffdef f(): pass\n"},
                                case_scripts=[{"case_id": "c1"}, {"case_id": "c2"}], limits_id="L-1",
                                run_meta=supervisor.RunMeta(run_id, "ev", "att", "snap"),
                                contract=b"CONTRACT", image=image)

    def test_round_trip_keeps_result_and_arguments(self):
        res = self.call()
        self.assertEqual(res, _result("run_1"))
        kw = self.calls[0]
        self.assertEqual(kw["code_files"], {"library.py": b"\x00\xffdef f(): pass\n"})
        self.assertEqual(kw["contract"], b"CONTRACT")
        self.assertEqual(kw["image"], IMG)
        self.assertEqual(kw["run_meta"], supervisor.RunMeta("run_1", "ev", "att", "snap"))

    def test_socket_is_owner_only(self):
        mode = stat.S_IMODE(os.stat(self.path).st_mode)
        self.assertEqual(mode & 0o077, 0)

    def test_value_error_is_raised_on_client(self):
        with self.assertRaises(ValueError):
            self.call("bad")

    def test_runner_failure_is_infra_error(self):
        res = self.call("boom")
        self.assertEqual(res.status, "infra_error")
        self.assertIn("podman is gone", res.infra_reason)

    def test_image_must_be_image_id(self):
        with self.assertRaises(ValueError):
            self.call(image="docker.io/library/python:latest")
        self.assertEqual(self.calls, [])

    def test_unreachable_socket_is_infra_error(self):
        res = remote.run_cases(os.path.join(self.dir, "nope.sock"), code_files={}, case_scripts=[],
                               limits_id="L-1", run_meta=supervisor.RunMeta("run_2"), contract=b"",
                               image=IMG)
        self.assertEqual(res.status, "infra_error")
        self.assertIn("runner socket", res.infra_reason)
        self.assertEqual(res.run_id, "run_2")


class HandleRequestTest(unittest.TestCase):
    def test_rejects_wrong_protocol_without_running(self):
        ran = []
        out = remote.handle_request({"protocol": "other"}, run=lambda **kw: ran.append(kw))
        self.assertEqual(out["error"], "ValueError")
        self.assertEqual(ran, [])


class PodmanRunnerSwitchTest(unittest.TestCase):
    def test_uses_socket_when_env_is_set(self):
        from n1.runner import service
        with mock.patch.dict(os.environ, {remote.ENV_SOCKET: "/nonexistent/runner.sock"}), \
                mock.patch.object(service.remote, "run_cases", return_value=_result("r")) as rc, \
                mock.patch.object(service.supervisor, "run_cases") as local, \
                mock.patch.object(service, "score", return_value={}):
            service.PodmanRunner().run(code_files={}, cases=[], limits_id="L-1",
                                       run_meta=supervisor.RunMeta("r"), contract=b"", image_digest="sha256:" + IMG)
        rc.assert_called_once()
        self.assertEqual(rc.call_args.args[0], "/nonexistent/runner.sock")
        local.assert_not_called()

    def test_runs_locally_without_env(self):
        from n1.runner import service
        env = {k: v for k, v in os.environ.items() if k != remote.ENV_SOCKET}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(service.remote, "run_cases") as rc, \
                mock.patch.object(service.supervisor, "run_cases", return_value=_result("r")) as local, \
                mock.patch.object(service, "score", return_value={}):
            service.PodmanRunner().run(code_files={}, cases=[], limits_id="L-1",
                                       run_meta=supervisor.RunMeta("r"), contract=b"", image_digest="sha256:" + IMG)
        local.assert_called_once()
        rc.assert_not_called()


if __name__ == "__main__":
    unittest.main()
