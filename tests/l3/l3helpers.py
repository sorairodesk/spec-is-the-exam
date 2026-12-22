"""L3 のテスト補助。"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MATERIALS = ROOT / "materials"
HERE = Path(__file__).resolve().parent
REPLAY_DIR = HERE / "replay"


def load_json(path: Path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def dev_spec(n: int) -> dict:
    return load_json(MATERIALS / "fixtures" / "dev" / f"spec-{n}.json")


class TempDirTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="n1-l3-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
