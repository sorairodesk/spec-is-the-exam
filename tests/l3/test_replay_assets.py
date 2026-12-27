"""L0 の再生データ（materials/generation/replay/、n1.replay/v1）を読む。

段階（x_phase）ごとに default を持ち、P2 で仕様が一致しなくても P1 のコードを返さないことと、
学生テスト（x_test_files）が凍結の student_test_sha の元になることを確かめる。
再生データの本文は文字列として読むだけで、import・exec はしない。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from l3helpers import MATERIALS, dev_spec, load_json
from n1.core import canonical
from n1.generation import GenerationUnavailable, ReplayProvider, default_provider
from n1.generation.provider import DEFAULT_REPLAY_DIR, artifact_sha
from n1.specgate import service
from test_freeze_contract import RecordingContract
from test_service import ServiceTestBase

ASSET_DIR = MATERIALS / "generation" / "replay"
DEMO_P2_SPEC = MATERIALS / "fixtures" / "demo" / "spec-c2-p2.json"


def _gen(provider, spec, phase):
    return provider.generate(spec, attempt_id="a_x", phase=phase, request_id="r1")


class AssetReplayTest(unittest.TestCase):
    def setUp(self):
        self.provider = ReplayProvider(ASSET_DIR)

    def test_default_dir_is_l0_asset(self):
        self.assertEqual(DEFAULT_REPLAY_DIR.resolve(), ASSET_DIR.resolve())
        self.assertTrue(default_provider(ASSET_DIR).available)

    def test_dev1_spec_matches_p1_entry_with_tests(self):
        art = _gen(self.provider, dev_spec(1), "P1")
        entry = load_json(ASSET_DIR / "dev1-p1.json")
        self.assertEqual((art.replay_id, art.match), (entry["replay_id"], "spec_sha"))
        self.assertEqual(list(art.files), ["library_submission.py"])
        self.assertEqual(list(art.test_files), ["test_library_submission.py"])
        self.assertEqual(art.artifact_sha, artifact_sha(art.files, art.test_files))
        self.assertEqual(art.to_dict()["test_files"], art.test_files)

    def test_unknown_spec_in_p1_falls_back_to_p1_default(self):
        art = _gen(self.provider, dev_spec(2), "P1")
        self.assertEqual(art.match, "default")
        entry = load_json(ASSET_DIR / "default.json")
        self.assertEqual((art.replay_id, entry["x_phase"]), (entry["replay_id"], "P1"))

    def test_demo_p2_spec_matches_p2_entry(self):
        spec = load_json(DEMO_P2_SPEC)
        art = _gen(self.provider, spec, "P2")
        entry = load_json(ASSET_DIR / "demo-c2-p2.json")
        self.assertEqual(canonical.sha256(spec), entry["match"]["spec_sha"])
        self.assertEqual((art.replay_id, art.match), (entry["replay_id"], "spec_sha"))
        self.assertEqual(art.test_files, entry["x_test_files"])

    def test_p2_never_returns_p1_code(self):
        """P2 の default がないので、一致しない仕様は 503。P1 の件（default も dev1 も）を返さない。"""
        for spec in (dev_spec(1), dev_spec(2)):
            with self.assertRaises(GenerationUnavailable):
                _gen(self.provider, spec, "P2")

    def test_p2_spec_in_p1_does_not_use_p2_entry(self):
        art = _gen(self.provider, load_json(DEMO_P2_SPEC), "P1")
        self.assertEqual(art.match, "default")
        self.assertNotEqual(art.replay_id, load_json(ASSET_DIR / "demo-c2-p2.json")["replay_id"])

    def test_unknown_phase_is_rejected(self):
        with self.assertRaises(Exception) as ctx:
            _gen(self.provider, dev_spec(1), "P3")
        self.assertEqual(getattr(ctx.exception, "status", None), 422)


class PhaseDefaultTest(unittest.TestCase):
    """段階ごとの default と、x_phase のない件の扱い。"""

    def write(self, d: Path, name: str, **entry):
        data = {"schema": "n1.replay/v1", "replay_id": name, "files": {"library_submission.py": name}, **entry}
        (d / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")

    def test_each_phase_has_own_default(self):
        with tempfile.TemporaryDirectory() as d:
            self.write(Path(d), "d1", match={"default": True}, x_phase="P1")
            self.write(Path(d), "d2", match={"default": True}, x_phase="P2")
            p = ReplayProvider(d)
            self.assertEqual(_gen(p, dev_spec(1), "P1").replay_id, "d1")
            self.assertEqual(_gen(p, dev_spec(1), "P2").replay_id, "d2")

    def test_entry_without_phase_serves_both(self):
        with tempfile.TemporaryDirectory() as d:
            self.write(Path(d), "any", match={"default": True})
            p = ReplayProvider(d)
            self.assertEqual(_gen(p, dev_spec(1), "P2").replay_id, "any")
            self.assertEqual(_gen(p, dev_spec(1), "P2").test_files, {})

    def test_two_defaults_in_same_phase_are_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            self.write(Path(d), "a", match={"default": True}, x_phase="P1")
            self.write(Path(d), "b", match={"default": True})
            with self.assertRaises(ValueError):
                ReplayProvider(d)

    def test_bad_phase_and_tests_are_rejected(self):
        for extra in ({"x_phase": "P9"}, {"x_test_files": {"t.py": 1}}):
            with tempfile.TemporaryDirectory() as d:
                self.write(Path(d), "a", match={"default": True}, **extra)
                with self.assertRaises(ValueError):
                    ReplayProvider(d)


class FreezeWithAssetTestsTest(ServiceTestBase):
    def test_freeze_uses_x_test_files_for_student_test_sha(self):
        self.draft()
        self.assertEqual(self.decide().status, 201)
        self.save(dev_spec(1))
        service.freeze(self.conn, self.aid, actor_id=self.uid, request_id="f1", expected_revision=1,
                       provider=ReplayProvider(ASSET_DIR), contract_run=RecordingContract(), use_stored_artifact=True)
        entry = load_json(ASSET_DIR / "dev1-p1.json")
        tests = {p: canonical.normalize(t).encode("utf-8") for p, t in entry["x_test_files"].items()}
        row = self.rows("SELECT student_test_sha FROM snapshots WHERE phase='P1'")[0]
        self.assertEqual(row["student_test_sha"], self.app.ctx.evidence.put_tree(tests))


if __name__ == "__main__":
    unittest.main()
