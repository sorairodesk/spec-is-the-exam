"""materials/tools/build_proposals.py の書き出し：排他的作成で、上書きと symlink を拒否する。"""

import contextlib
import importlib.util
import io
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

from helpers import REPO, TempDirTest

SCRIPT = REPO / "materials" / "tools" / "build_proposals.py"

# 別プロセスで main を動かす。読み込みが終わらない場合に備え、メモリの上限を付ける。
CHILD = """
import importlib.util, resource, sys
from pathlib import Path
resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024,) * 2)
spec = importlib.util.spec_from_file_location("bp", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod.OUT = Path(sys.argv[2])
sys.exit(mod.main())
"""


def _load():
    spec = importlib.util.spec_from_file_location("build_proposals_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class BuildProposalsWriteTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.mod = _load()
        self.out = self.tmp / "proposals"

    def run_main(self):
        err = io.StringIO()
        with mock.patch.object(self.mod, "OUT", self.out), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(err):
            rc = self.mod.main()
        return rc, err.getvalue()

    def test_fresh_run_then_rerun_leaves_files_unchanged(self):
        self.assertEqual(self.run_main()[0], 0)
        files = sorted(self.out.iterdir())
        self.assertEqual(len(files), len(self.mod.PROPOSALS))
        before = {f.name: f.read_bytes() for f in files}
        self.assertEqual(self.run_main()[0], 0)
        self.assertEqual({f.name: f.read_bytes() for f in self.out.iterdir()}, before)

    def test_dangling_symlink_target_is_refused_and_nothing_is_created_through_it(self):
        self.out.mkdir()
        outside = self.tmp / "outside.json"
        (self.out / self.mod.PROPOSALS[0]["file"]).symlink_to(outside)
        rc, err = self.run_main()
        self.assertEqual(rc, 1, err)
        self.assertFalse(outside.exists())

    def test_symlink_to_identical_content_is_refused(self):
        self.assertEqual(self.run_main()[0], 0)
        name = self.mod.PROPOSALS[0]["file"]
        real = self.out / name
        copy = self.tmp / "copy.json"
        copy.write_bytes(real.read_bytes())
        real.unlink()
        os.symlink(copy, real)
        rc, _ = self.run_main()
        self.assertEqual(rc, 1)
        self.assertTrue(Path(real).is_symlink())

    def test_fresh_output_matches_committed_proposals(self):
        self.assertEqual(self.run_main()[0], 0)
        committed = REPO / "materials" / "grading" / "proposals"
        self.assertEqual(
            {f.name: f.read_bytes() for f in self.out.iterdir()},
            {f.name: f.read_bytes() for f in committed.glob("*.json")},
        )

    def test_symlinked_output_directory_is_refused(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        self.out.symlink_to(outside, target_is_directory=True)
        rc, err = self.run_main()
        self.assertEqual(rc, 1, err)
        self.assertEqual(list(outside.iterdir()), [])

    def test_symlinked_parent_of_output_directory_is_refused(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (self.tmp / "link").symlink_to(outside, target_is_directory=True)
        self.out = self.tmp / "link" / "proposals"
        rc, err = self.run_main()
        self.assertEqual(rc, 1, err)
        self.assertEqual(list(outside.iterdir()), [])

    def assert_refused_in_child(self):
        done = subprocess.run(
            [sys.executable, "-c", CHILD, str(SCRIPT), str(self.out)],
            capture_output=True, encoding="utf-8", timeout=20,
        )
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn("拒否", done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        self.assertEqual(len(list(self.out.iterdir())), 1)

    def test_symlink_to_endless_device_is_refused_without_reading_it(self):
        self.out.mkdir()
        (self.out / self.mod.PROPOSALS[0]["file"]).symlink_to("/dev/zero")
        self.assert_refused_in_child()

    def test_fifo_target_is_refused_without_blocking(self):
        self.out.mkdir()
        os.mkfifo(self.out / self.mod.PROPOSALS[0]["file"])
        self.assert_refused_in_child()

    def test_directory_target_is_refused_and_no_descriptor_leaks(self):
        self.out.mkdir()
        target = self.out / self.mod.PROPOSALS[0]["file"]
        target.mkdir()
        before = len(os.listdir("/proc/self/fd"))
        rc, err = self.run_main()
        self.assertEqual(rc, 1, err)
        self.assertIn("拒否", err)
        self.assertEqual(len(os.listdir("/proc/self/fd")), before)
        self.assertEqual(list(self.out.iterdir()), [target])
        self.assertEqual(list(target.iterdir()), [])
