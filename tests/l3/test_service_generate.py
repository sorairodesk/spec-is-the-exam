"""n1.specgate.generate（UI と HTTP の生成を1か所にする service 関数）。"""

from __future__ import annotations

import importlib.util
import inspect
import unittest
from unittest import mock

from l3helpers import REPLAY_DIR, dev_spec
from n1 import specgate
from n1.contracts import StateConflict
from n1.core import canonical, db
from n1.generation import GenerationArtifact, ReplayProvider, guard
from test_service import ServiceTestBase

L4_HOOK = "n1.generation.guard._l4_require_prediction_fixed"


class GenerateSignatureTest(unittest.TestCase):
    def test_shape(self):
        kw = inspect.Parameter.KEYWORD_ONLY
        pos = inspect.Parameter.POSITIONAL_OR_KEYWORD
        params = inspect.signature(specgate.generate).parameters
        self.assertEqual([(p.name, p.kind) for p in params.values()], [
            ("conn", pos), ("attempt_id", pos), ("actor_id", kw), ("request_id", kw),
            ("spec_json", kw), ("expected_revision", kw), ("provider", kw)])
        for name in ("spec_json", "expected_revision", "provider"):
            self.assertIsNone(params[name].default, name)


class GenerateServiceTest(ServiceTestBase):
    def gen(self, req="g1", **kw):
        kw.setdefault("actor_id", self.uid)
        kw.setdefault("provider", self.spy)
        return specgate.generate(self.conn, self.aid, request_id=req, **kw)

    def test_records_artifact_and_returns_meta(self):
        self.draft()
        art = self.gen(spec_json=dev_spec(1), expected_revision=1)
        self.assertIsInstance(art, GenerationArtifact)
        self.assertTrue(art.is_replay)
        self.assertEqual(art.meta["phase"], "P1")
        self.assertEqual(art.meta["spec_sha"], canonical.sha256(dev_spec(1)))
        self.assertFalse(art.meta["replayed"])
        rows = self.rows("SELECT * FROM generation_artifacts WHERE attempt_id=?", self.aid)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["artifact_id"], rows[0]["artifact_sha"], rows[0]["request_id"]),
                         (art.meta["artifact_id"], art.artifact_sha, "g1"))
        self.assertEqual(self.spy.calls[-1]["spec_json"], dev_spec(1))

    def test_resend_returns_same_artifact_without_new_row(self):
        self.draft()
        first = self.gen(spec_json=dev_spec(1))
        again = self.gen(spec_json=dev_spec(1))
        self.assertTrue(again.meta["replayed"])
        self.assertEqual(again.meta["artifact_id"], first.meta["artifact_id"])
        self.assertEqual(again.files, first.files)
        self.assertEqual(len(self.rows("SELECT * FROM generation_artifacts")), 1)
        self.assertEqual(self.status_of(self.gen, spec_json=dev_spec(2)), 409)  # 同じ要求 ID で仕様が違う

    def test_uses_saved_spec_when_not_given(self):
        self.draft()
        self.assertEqual(self.status_of(self.gen), 409)  # 保存した仕様がない
        self.save(dev_spec(2))
        art = self.gen()
        self.assertEqual(art.meta["spec_sha"], canonical.sha256(dev_spec(2)))

    def test_guards_and_revision(self):
        self.assertEqual(self.status_of(self.gen, spec_json=dev_spec(1)), 409)  # DRAFT
        self.draft()
        self.assertEqual(self.status_of(self.gen, spec_json=dev_spec(1), actor_id="u_nobody"), 403)
        self.assertEqual(self.status_of(self.gen, spec_json=dev_spec(1), expected_revision=0), 409)
        self.assertEqual(self.status_of(self.gen, spec_json=[], req="bad"), 422)
        self.assertEqual(self.rows("SELECT * FROM generation_artifacts"), [])
        self.assertEqual(self.spy.calls, [])

    def test_default_provider_without_data_is_503_and_not_recorded(self):
        self.draft()
        with mock.patch("n1.specgate.service.default_provider", lambda: ReplayProvider(self.tmp / "none")):
            self.assertEqual(self.status_of(self.gen, spec_json=dev_spec(1), provider=None), 503)
        self.assertEqual(self.rows("SELECT * FROM generation_artifacts"), [])
        with mock.patch("n1.specgate.service.default_provider", lambda: ReplayProvider(REPLAY_DIR)):
            self.assertTrue(self.gen(req="g2", spec_json=dev_spec(1), provider=None).is_replay)

    def test_revising_needs_l4_prediction(self):
        self.draft()
        self.conn.execute("UPDATE attempts SET state='REVISING' WHERE attempt_id=?", (self.aid,))
        self.conn.commit()
        with mock.patch(L4_HOOK, return_value=None):
            self.assertEqual(self.status_of(self.gen, spec_json=dev_spec(1)), 409)
        refuse = mock.Mock(side_effect=StateConflict("影響予測が確定するまで Part 2 は開けない"))
        with mock.patch(L4_HOOK, return_value=refuse):
            self.assertEqual(self.status_of(self.gen, spec_json=dev_spec(1)), 409)
        self.assertEqual(self.rows("SELECT * FROM generation_artifacts"), [])
        with mock.patch(L4_HOOK, return_value=mock.Mock(return_value=None)):
            art = self.gen(spec_json=dev_spec(1))
        self.assertEqual(art.meta["phase"], "P2")

    def test_revising_with_real_l4_and_no_prediction_is_409(self):
        if importlib.util.find_spec("n1.change") is None:
            self.skipTest("n1.change がない（L4 が未統合）")
        self.draft()
        self.conn.execute("UPDATE attempts SET state='REVISING' WHERE attempt_id=?", (self.aid,))
        self.conn.commit()
        self.assertIsNotNone(guard._l4_require_prediction_fixed())
        self.assertEqual(self.status_of(self.gen, spec_json=dev_spec(1)), 409)
        self.assertEqual(self.rows("SELECT * FROM generation_artifacts"), [])

    def test_http_route_goes_through_service(self):
        self.draft()
        with mock.patch("n1.specgate.service.generate", wraps=specgate.service.generate) as spy:
            r = self.generate()
        self.assertEqual(r.status, 201, r.text)
        spy.assert_called_once()
        self.assertEqual(r.json()["artifact_id"], self.rows("SELECT artifact_id FROM generation_artifacts")[0]["artifact_id"])


if __name__ == "__main__":
    unittest.main()
