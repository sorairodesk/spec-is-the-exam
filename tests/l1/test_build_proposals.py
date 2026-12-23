"""materials/tools/build_proposals.py の書き出し：排他的作成で、上書きと symlink を拒否する。"""

import contextlib
import importlib.util
import io
import os
from pathlib import Path
from unittest import mock

from helpers import REPO, TempDirTest


def _load():
    spec = importlib.util.spec_from_file_location("build_proposals_under_test", REPO / "materials" / "tools" / "build_proposals.py")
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
