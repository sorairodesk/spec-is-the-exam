"""L3 の service 関数（L6 の UI が呼ぶ形）: save_spec・latest_spec・freeze・default_provider。"""

from __future__ import annotations

import inspect
import unittest

from l3helpers import REPLAY_DIR, dev_spec
from n1 import generation, specgate
from n1.contracts import AttemptState, N1Error
from n1.core import canonical, db
from n1.core.evidence import EvidenceStore
from n1.generation import GenerationUnavailable, ReplayProvider
from n1.specgate import service
from test_routes_spec import DECISION, RoutesTestBase

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"  # Git の空の tree


class ServiceTestBase(RoutesTestBase):
    def setUp(self):
        super().setUp()
        self.uid = self.info["user_id"]
        self.conn = db.connect(self.app.ctx.db_path)
        self.addCleanup(self.conn.close)

    def status_of(self, fn, *args, **kwargs) -> int:
        try:
            fn(*args, **kwargs)
        except N1Error as exc:
            return exc.status
        return 200

    def save(self, spec, req="s1", rev=1, actor=None):
        return specgate.save_spec(self.conn, self.aid, spec, actor_id=actor or self.uid,
                                  request_id=req, expected_revision=rev)


class SignatureTest(unittest.TestCase):
    """L6（PR #5 の n1.web.services）が呼ぶ名前と引数の形。"""

    def names(self, fn):
        return [(p.name, p.kind) for p in inspect.signature(fn).parameters.values()]

    def test_specgate_functions(self):
        kw = inspect.Parameter.KEYWORD_ONLY
        pos = inspect.Parameter.POSITIONAL_OR_KEYWORD
        self.assertEqual(self.names(specgate.save_spec), [
            ("conn", pos), ("attempt_id", pos), ("spec_json", pos),
            ("actor_id", kw), ("request_id", kw), ("expected_revision", kw)])
        self.assertEqual(self.names(specgate.freeze)[:5], [
            ("conn", pos), ("attempt_id", pos), ("actor_id", kw), ("request_id", kw), ("expected_revision", kw)])
        self.assertEqual(self.names(specgate.latest_spec), [("conn", pos), ("attempt_id", pos)])
        for name in ("parse", "run_gate", "save_spec", "freeze", "latest_spec"):
            self.assertTrue(callable(getattr(specgate, name)), name)

    def test_default_provider(self):
        provider = generation.default_provider()
        self.assertTrue(callable(provider.generate))
        art = generation.default_provider(REPLAY_DIR).generate(dev_spec(1), attempt_id="a", phase="P1", request_id="r")
        self.assertTrue(art.is_replay)


class SaveSpecTest(ServiceTestBase):
    def test_save_and_latest(self):
        self.assertIsNone(specgate.latest_spec(self.conn, self.aid))
        self.draft()
        out = self.save(dev_spec(1))
        self.assertFalse(out["replayed"])
        self.assertEqual(out["spec_sha"], canonical.sha256(dev_spec(1)))
        self.assertEqual(out["revision"], 1)  # 状態と revision は変えない
        self.assertEqual(specgate.latest_spec(self.conn, self.aid), dev_spec(1))
        self.save(dev_spec(2), req="s2")
        self.assertEqual(specgate.latest_spec(self.conn, self.aid), dev_spec(2))
        att = self.student.get(f"/attempts/{self.aid}").json()["attempt"]
        self.assertEqual((att["state"], att["revision"]), ("AUTHORING", 1))

    def test_resend_is_replayed_once(self):
        self.draft()
        first = self.save(dev_spec(1))
        again = self.save(dev_spec(1))
        self.assertTrue(again["replayed"])
        self.assertEqual(again["saved_at_utc"], first["saved_at_utc"])
        self.assertEqual(len(self.rows("SELECT * FROM audit_events WHERE action='spec.save'")), 1)
        self.assertEqual(self.status_of(self.save, dev_spec(2)), 409)  # 同じ要求 ID で本文が違う

    def test_guards(self):
        self.assertEqual(self.status_of(self.save, dev_spec(1), rev=0), 409)  # DRAFT
        self.draft()
        self.assertEqual(self.status_of(self.save, dev_spec(1), actor="u_nobody"), 403)
        self.assertEqual(self.status_of(self.save, [], req="bad"), 422)
        self.assertEqual(self.status_of(self.save, dev_spec(1), req="old", rev=0), 409)  # revision
        self.assertEqual(self.rows("SELECT * FROM audit_events WHERE action='spec.save'"), [])

    def test_http_routes(self):
        self.draft()
        r = self.student.post(f"/attempts/{self.aid}/spec", json_body={"spec": dev_spec(1)}, headers=self.h("s1", 1))
        self.assertEqual(r.status, 201, r.text)
        again = self.student.post(f"/attempts/{self.aid}/spec", json_body={"spec": dev_spec(1)}, headers=self.h("s1", 1))
        self.assertEqual((again.status, again.header("Idempotent-Replay")), (200, "true"))
        got = self.professor().get(f"/attempts/{self.aid}/spec").json()
        self.assertEqual(got["spec"], dev_spec(1))
        self.assertEqual(self.stranger().get(f"/attempts/{self.aid}/spec").status, 403)


class FreezeServiceTest(ServiceTestBase):
    def ready(self, spec=None):
        self.draft()
        self.assertEqual(self.decide().status, 201)
        self.save(spec or dev_spec(1))

    def do_freeze(self, req="f1", rev=1, **kwargs):
        kwargs.setdefault("provider", ReplayProvider(REPLAY_DIR))
        if "code_files" not in kwargs and "test_files" not in kwargs:
            kwargs.setdefault("use_stored_artifact", True)  # 本文を渡さないテストは保存済みの生成物を使う
        return specgate.freeze(self.conn, self.aid, actor_id=self.uid, request_id=req, expected_revision=rev, **kwargs)

    def test_freeze_from_saved_spec_and_replayed_code(self):
        self.ready()
        att = self.do_freeze()
        self.assertEqual((att.state, att.revision), (AttemptState.FROZEN, 2))
        snap = self.rows("SELECT * FROM snapshots WHERE attempt_id=? AND phase='P1'", self.aid)[0]
        store = self.app.ctx.evidence
        self.assertEqual(store.resolve(snap["git_ref"]), snap["git_ref"])  # 実在する commit
        self.assertEqual(store.resolve(f"refs/attempts/{self.aid}/P1"), snap["git_ref"])
        self.assertEqual(store.read(snap["git_ref"], "spec.json"), canonical.dumps(dev_spec(1)))
        self.assertEqual(snap["spec_sha"], canonical.sha256(dev_spec(1)))
        replay = ReplayProvider(REPLAY_DIR).generate(dev_spec(1), attempt_id=self.aid, phase="P1", request_id="x")
        name = next(iter(replay.files))
        self.assertEqual(store.read(snap["git_ref"], f"code/{name}").decode("utf-8"), replay.files[name])
        self.assertEqual(snap["student_test_sha"], EMPTY_TREE)  # 生成物にテストがない
        self.assertEqual(len(self.rows("SELECT * FROM gate_runs WHERE snapshot_id=?", snap["snapshot_id"])), 1)

    def test_resend_returns_same_attempt_without_new_rows(self):
        self.ready()
        self.do_freeze()
        att = self.do_freeze()
        self.assertEqual(att.state, AttemptState.FROZEN)
        self.assertEqual(len(self.rows("SELECT * FROM snapshots WHERE phase='P1'")), 1)
        self.assertEqual(len(self.rows("SELECT * FROM gate_runs")), 1)

    def test_explicit_files_and_store(self):
        self.ready()
        store = EvidenceStore(self.app.ctx.config.data_dir / "evidence.git")
        att = self.do_freeze(code_files={"a.py": "x = 1\n"}, test_files={"test_a.py": "def test(): pass\n"},
                             store=store, provider=None)
        self.assertEqual(att.state, AttemptState.FROZEN)
        snap = self.rows("SELECT * FROM snapshots WHERE phase='P1'")[0]
        self.assertNotEqual(snap["student_test_sha"], EMPTY_TREE)

    def assert_rejected_without_record(self, **kwargs):
        tables = ("snapshots", "gate_runs", "runs", "audit_events", "idempotency")
        before = {t: len(self.rows(f"SELECT * FROM {t}")) for t in tables}
        self.assertEqual(self.status_of(specgate.freeze, self.conn, self.aid, actor_id=self.uid, request_id="f1",
                                        expected_revision=1, provider=ReplayProvider(REPLAY_DIR), **kwargs), 422)
        self.assertEqual({t: len(self.rows(f"SELECT * FROM {t}")) for t in tables}, before)
        row = self.rows("SELECT state, revision FROM attempts WHERE attempt_id=?", self.aid)[0]
        self.assertEqual((row["state"], row["revision"]), ("AUTHORING", 1))

    def test_empty_submission_is_rejected_without_record(self):
        self.ready()
        for kwargs in ({}, {"code_files": {"a.py": "x = 1\n"}}, {"test_files": {"test_a.py": "pass\n"}},
                       {"source": {"kind": "zip"}}, {"use_stored_artifact": False}):
            with self.subTest(kwargs=sorted(kwargs)):
                self.assert_rejected_without_record(**kwargs)

    def test_stored_artifact_cannot_be_mixed_with_a_submission(self):
        self.ready()
        for kwargs in ({"code_files": {"a.py": "x = 1\n"}}, {"test_files": {"test_a.py": "pass\n"}},
                       {"test_files": {}}, {"source": {"kind": "zip"}}):
            with self.subTest(kwargs=sorted(kwargs)):
                self.assert_rejected_without_record(use_stored_artifact=True, **kwargs)

    def test_stored_artifact_is_used_only_when_asked(self):
        self.ready()
        att = self.do_freeze(use_stored_artifact=True)
        self.assertEqual((att.state, att.revision), (AttemptState.FROZEN, 2))

    def test_needs_saved_spec_decision_and_owner(self):
        self.draft()
        self.assertEqual(self.status_of(self.do_freeze), 409)  # 一時保存なし
        self.save(dev_spec(1))
        self.assertEqual(self.status_of(self.do_freeze), 409)  # 判断ログなし（L1 の証拠検査）
        self.assertEqual(self.rows("SELECT * FROM snapshots WHERE phase='P1'"), [])
        self.assertEqual(self.status_of(specgate.freeze, self.conn, self.aid, actor_id="u_nobody",
                                        request_id="f9", expected_revision=1), 403)

    def test_default_provider_without_data_is_503(self):
        self.ready()
        if generation.default_provider().available:
            self.skipTest("本番の再生データがある")
        with self.assertRaises(GenerationUnavailable):
            self.do_freeze(provider=None)
        self.assertEqual(self.rows("SELECT * FROM snapshots WHERE phase='P1'"), [])

    def test_duplicate_ids_block_freeze(self):
        spec = dev_spec(1)
        spec["requirements"] = list(spec["requirements"]) + [dict(spec["requirements"][0])]
        self.ready(spec)
        self.assertEqual(self.status_of(self.do_freeze), 422)


class SplitTest(unittest.TestCase):
    def test_split_generated(self):
        code, tests = service.split_generated(
            {"library_submission.py": "a", "tests/test_x.py": "b", "pkg/test_y.py": "c", "helper.py": "d"})
        self.assertEqual(code, {"library_submission.py": "a", "helper.py": "d"})
        self.assertEqual(tests, {"test_x.py": "b", "pkg/test_y.py": "c"})


if __name__ == "__main__":
    unittest.main()
