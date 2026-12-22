"""M3 行列・traceability.md・根拠の本文を返す HTTP（凍結した版から）と、再生データの置き場所の設定。"""

from __future__ import annotations

import unittest

from l3helpers import dev_spec
from test_matrix import CODE_OK, TESTS_OK
from test_routes_spec import RoutesTestBase

from n1.generation import ReplayProvider


class MatrixRoutesTest(RoutesTestBase):
    def frozen(self, code=CODE_OK):
        self.draft()
        self.assertEqual(self.decide().status, 201)
        body = {"spec": dev_spec(1), "code_files": {"library_submission.py": code},
                "test_files": {"test_lib.py": TESTS_OK}}
        r = self.student.post(f"/attempts/{self.aid}/freeze", json_body=body, headers=self.h("f1", 1))
        self.assertEqual(r.status, 200, r.text)
        return r.json()

    def test_before_freeze_is_404_and_bad_phase_is_422(self):
        self.draft()
        self.assertEqual(self.student.get(f"/attempts/{self.aid}/matrix").status, 404)
        self.assertEqual(self.student.get(f"/attempts/{self.aid}/traceability.md").status, 404)
        self.assertEqual(self.student.get(f"/attempts/{self.aid}/matrix?phase=DRAFT0").status, 422)

    def test_matrix_from_frozen_p1(self):
        frozen = self.frozen(CODE_OK + "\n\ndef renew(state, loan_id):\n    return loan_id\n")
        r = self.student.get(f"/attempts/{self.aid}/matrix")
        self.assertEqual(r.status, 200, r.text)
        body = r.json()
        self.assertEqual(body["snapshot"], {
            "attempt_id": self.aid, "phase": "P1", "snapshot_id": frozen["snapshot_id"],
            "spec_sha": frozen["spec_sha"], "git_commit": frozen["git_commit"],
        })
        self.assertEqual(body["schema"], "n1.matrix/v1")
        self.assertEqual(body["summary"], {"linked": 6, "partial": 0, "missing_requirement": 0,
                                           "unspecified_implementation": 1, "unknown": 0})
        red = [c for c in body["cells"] if c["status"] == "unspecified_implementation"][0]
        self.assertEqual((red["label"], red["icon"], red["symbol"]),
                         ("Unspecified implementation", "+", "library_submission.renew"))
        code_ev = red["evidence"][0]
        self.assertEqual(code_ev["file"], "code/library_submission.py")
        # 根拠のクリック：同じ凍結版の本文を開ける
        src = self.student.get(f"/attempts/{self.aid}/matrix/source?path={code_ev['file']}&phase=P1")
        self.assertEqual(src.status, 200, src.text)
        sbody = src.json()
        self.assertEqual(sbody["snapshot"]["git_commit"], frozen["git_commit"])
        lines = sbody["text"].splitlines()
        self.assertEqual(lines[code_ev["start_line"] - 1], "def renew(state, loan_id):")
        spec_src = self.student.get(f"/attempts/{self.aid}/matrix/source?path=spec.json").json()
        self.assertIn('"trace"', spec_src["text"])
        self.assertEqual(self.student.get(f"/attempts/{self.aid}/matrix?phase=P2").status, 404)

    def test_source_path_is_limited(self):
        self.frozen()
        for path in ("../spec.json", "code/../spec.json", "other.txt", "", "-p"):
            r = self.student.get(f"/attempts/{self.aid}/matrix/source?path={path}")
            self.assertEqual(r.status, 422, path)
        self.assertEqual(self.student.get(f"/attempts/{self.aid}/matrix/source?path=code/none.py").status, 404)

    def test_readers_only(self):
        self.frozen()
        prof = self.professor()
        self.assertEqual(prof.get(f"/attempts/{self.aid}/matrix").status, 200)
        self.assertEqual(prof.get(f"/attempts/{self.aid}/traceability.md").status, 200)
        other = self.stranger()
        for path in ("matrix", "traceability.md", "matrix/source?path=spec.json"):
            self.assertEqual(other.get(f"/attempts/{self.aid}/{path}").status, 403, path)

    def test_traceability_is_regenerated_with_same_bytes(self):
        frozen = self.frozen()
        first = self.student.get(f"/attempts/{self.aid}/traceability.md")
        again = self.student.get(f"/attempts/{self.aid}/traceability.md")
        self.assertEqual(first.status, 200, first.text)
        self.assertEqual(first.header("Content-Type"), "text/markdown; charset=utf-8")
        self.assertEqual(first.header("X-Snapshot-Commit"), frozen["git_commit"])
        self.assertEqual(first.body, again.body)
        text = first.text
        self.assertIn(f"- commit: `{frozen['git_commit']}`", text)
        decision_id = self.rows("SELECT decision_id FROM decisions WHERE attempt_id=?", self.aid)[0]["decision_id"]
        row = next(l for l in text.splitlines() if "| R3 | A2 |" in l)
        self.assertIn(decision_id, row)  # 判断の requirement_refs に R3 がある
        self.assertIn("### " + decision_id, text)


class ReplayDirRouteTest(RoutesTestBase):
    def test_ctx_replay_dir_is_used_and_empty_dir_is_503(self):
        self.app.ctx.generation_provider = None
        self.app.ctx.replay_dir = self.tmp / "empty"
        self.draft()
        r = self.generate()
        self.assertEqual(r.status, 503, r.text)
        self.assertIsInstance(self.app.ctx.generation_provider, ReplayProvider)
        self.assertEqual(self.app.ctx.generation_provider.replay_dir, self.tmp / "empty")
        self.assertEqual(self.rows("SELECT * FROM generation_artifacts"), [])


if __name__ == "__main__":
    unittest.main()
