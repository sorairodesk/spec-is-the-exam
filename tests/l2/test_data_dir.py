"""監督記録の置き場所：serve --data（Config.data_dir）の下に置き、N1_DATA_DIR があればそちらを優先する。

podman は使わない（supervisor.run_cases を差し替える）。
"""
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "src"))

from n1.runner import remote, service, supervisor  # noqa: E402
from test_remote import IMG, _result  # noqa: E402
from test_service import ServiceTestBase  # noqa: E402


def _env_without(*names):
    return {k: v for k, v in os.environ.items() if k not in names}


class ResolveDataDirTest(unittest.TestCase):
    def test_env_wins_then_preferred_then_default(self):
        with mock.patch.dict(os.environ, {"N1_DATA_DIR": "/env/data"}):
            self.assertEqual(supervisor.resolve_data_dir("/app/data"), "/env/data")
            self.assertEqual(supervisor.data_dir(), "/env/data")
        with mock.patch.dict(os.environ, _env_without("N1_DATA_DIR"), clear=True):
            self.assertEqual(supervisor.resolve_data_dir("/app/data"), "/app/data")
            self.assertEqual(supervisor.resolve_data_dir(Path("~/x")), os.path.expanduser("~/x"))
            self.assertEqual(supervisor.resolve_data_dir(None), os.path.expanduser("~/n1-data"))
            self.assertEqual(supervisor.data_dir(), os.path.expanduser("~/n1-data"))

    def test_run_cases_puts_records_under_given_data_dir(self):
        """run_container の手前まで：監督記録のディレクトリが data_dir/runs/<run_id> になる。"""
        seen = {}

        def fake_container(**kw):
            seen["record_dir"] = kw["record_dir"]
            rec = supervisor.ContainerRecord(kw["run_id"], "n", "img", "", "L", {}, [], "t", "t")
            rec.error = "stub"
            return rec, b"", b"", b""

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, _env_without("N1_DATA_DIR"), clear=True), \
                mock.patch.object(supervisor, "run_container", side_effect=fake_container):
            res = supervisor.run_cases(code_files={}, case_scripts=[], limits_id=supervisor.limits_mod.CURRENT,
                                       run_meta=supervisor.RunMeta("run_dd"), contract=b"", data_dir=tmp)
            self.assertEqual(seen["record_dir"], str(Path(tmp, "runs", "run_dd").resolve()))
            self.assertTrue(res.supervisor_log_ref.startswith(str(Path(tmp).resolve())))
            self.assertEqual(res.status, "infra_error")


class PodmanRunnerDataDirTest(unittest.TestCase):
    def run_local(self, runner):
        with mock.patch.dict(os.environ, _env_without(remote.ENV_SOCKET), clear=True), \
                mock.patch.object(service.supervisor, "run_cases", return_value=_result("r")) as local, \
                mock.patch.object(service, "score", return_value={}):
            runner.run(code_files={}, cases=[], limits_id="L-1", run_meta=supervisor.RunMeta("r"), contract=b"",
                       image_digest="sha256:" + IMG)
        return local.call_args.kwargs

    def test_passes_data_dir_to_supervisor(self):
        self.assertEqual(self.run_local(service.PodmanRunner("/app/data"))["data_dir"], "/app/data")
        self.assertIsNone(self.run_local(service.PodmanRunner())["data_dir"])
        self.assertEqual(service.make_runner("podman", data_dir="/d").data_dir, "/d")

    def test_socket_mode_does_not_send_data_dir(self):
        with mock.patch.dict(os.environ, {remote.ENV_SOCKET: "/nonexistent/runner.sock"}), \
                mock.patch.object(service.remote, "run_cases", return_value=_result("r")) as rc, \
                mock.patch.object(service, "score", return_value={}):
            service.PodmanRunner("/app/data").run(code_files={}, cases=[], limits_id="L-1",
                                                  run_meta=supervisor.RunMeta("r"), contract=b"",
                                                  image_digest="sha256:" + IMG)
        self.assertNotIn("data_dir", rc.call_args.kwargs)


class ContractRunDataDirTest(ServiceTestBase):
    def test_podman_contract_run_uses_db_directory(self):
        """アプリは serve --data の直下に DB を置くので、contract_run はその DB のディレクトリを渡す。"""
        a, s = self.setup_p1()
        seen = {}
        real = service.PodmanRunner.run

        def spy(runner_self, **kw):
            seen["data_dir"] = runner_self.data_dir
            return real(runner_self, **kw)

        with mock.patch.dict(os.environ, _env_without(remote.ENV_SOCKET), clear=True), \
                mock.patch.object(service.PodmanRunner, "run", spy), \
                mock.patch.object(service.supervisor, "run_cases",
                                  side_effect=lambda **kw: _result(kw["run_meta"].run_id)) as local:
            service.contract_run(self.conn, attempt_id=a, snapshot_id=s, purpose="p1_contract", runner="podman",
                                 store=self.store)
        db_dir = str(Path(self._tmp.name))
        self.assertEqual(seen["data_dir"], db_dir)
        self.assertEqual(local.call_args.kwargs["data_dir"], db_dir)


class RemoteServeDataDirTest(unittest.TestCase):
    def test_serve_passes_its_data_dir_to_run_cases(self):
        tmp = tempfile.mkdtemp(prefix="n1dd")
        path = os.path.join(tmp, "runner.sock")
        stop, ready = threading.Event(), threading.Event()
        calls = []

        def fake_run_cases(**kw):
            calls.append(kw)
            return _result(kw["run_meta"].run_id)

        with mock.patch.object(remote.supervisor, "run_cases", side_effect=fake_run_cases), \
                mock.patch.object(remote.limits_mod, "get", return_value=mock.Mock(run_wall_s=5)):
            t = threading.Thread(target=remote.serve, args=(path,),
                                 kwargs={"ready": ready, "stop": stop, "data_dir": "/runner/data"}, daemon=True)
            t.start()
            try:
                self.assertTrue(ready.wait(5))
                res = remote.run_cases(path, code_files={}, case_scripts=[], limits_id="L-1",
                                       run_meta=supervisor.RunMeta("run_r"), contract=b"", image=IMG)
            finally:
                stop.set()
                t.join(5)
        self.assertEqual(res.status, "ok")
        self.assertEqual(calls[0]["data_dir"], "/runner/data")

    def test_main_accepts_data_option(self):
        with mock.patch.object(remote, "serve") as srv:
            remote.main(["--socket", "/tmp/x.sock", "--data", "/runner/data"])
        self.assertEqual(srv.call_args.kwargs["data_dir"], "/runner/data")


if __name__ == "__main__":
    unittest.main()
