"""スライドの PDF の提出（interfaces §9.9）: 形の検査・状態・本人・冪等・置き換え・読み出し。"""

from __future__ import annotations

import hashlib
import unittest

from n1.core import evidence
from n1.specgate import service, slides, slides_info
from test_freeze_p2 import FakeQuizRunner, P2Flow

PDF_A = b"%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF\n"
PDF_B = b"%PDF-1.7\n2 0 obj<<>>endobj\n%%EOF\n"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class SlidesBase(P2Flow):
    def post(self, data, *, req="sl1", rev=3, client=None, field="slides", filename="deck.pdf"):
        return (client or self.student).post(
            f"/attempts/{self.aid}/slides", multipart=[(field, filename, "application/pdf", data)],
            headers=self.h(req, rev))

    def get(self, client=None):
        return (client or self.student).get(f"/attempts/{self.aid}/slides")


class ShapeTest(SlidesBase):
    def test_bad_shapes_are_422(self):
        self.revising()
        self.assertEqual(self.post(b"").status, 422)
        self.assertEqual(self.post(b"hello, not a pdf", req="sl2").status, 422)
        self.assertEqual(self.post(b"%PDF", req="sl3").status, 422)  # 先頭が5バイトそろわない
        self.assertEqual(self.post(PDF_A + b"0" * (10 * 1024 * 1024), req="sl4").status, 422)
        self.assertEqual(self.post(PDF_A, req="sl5", field="other").status, 422)
        self.assertEqual(self.rows("SELECT * FROM audit_events WHERE action='slides.upload'"), [])

    def test_exactly_ten_mib_is_accepted(self):
        self.revising()
        data = PDF_A + b"0" * (10 * 1024 * 1024 - len(PDF_A))
        self.assertEqual(len(data), 10 * 1024 * 1024)
        r = self.post(data, rev=3)
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual(r.json()["size"], len(data))

    def test_missing_headers_are_422(self):
        self.revising()
        r = self.student.post(f"/attempts/{self.aid}/slides", multipart=[("slides", "d.pdf", None, PDF_A)])
        self.assertEqual(r.status, 422)

    def test_not_multipart_is_422(self):
        self.revising()
        r = self.student.post(f"/attempts/{self.aid}/slides", json_body={"slides": "x"}, headers=self.h("j", 3))
        self.assertEqual(r.status, 422)


class StateTest(SlidesBase):
    def test_before_p1_freeze_is_409(self):
        self.assertEqual(self.post(PDF_A, rev=0).status, 409)  # DRAFT
        self.draft()
        self.assertEqual(self.post(PDF_A, req="sl2", rev=1).status, 409)  # AUTHORING

    def test_accepted_from_change_open_and_revising(self):
        self.revising()  # CHANGE_OPEN, revision 3
        self.assertEqual(self.post(PDF_A, rev=3).status, 200)
        self.predict()  # REVISING, revision 4
        self.assertEqual(self.post(PDF_B, req="sl2", rev=4).status, 200)

    def test_after_p2_freeze_is_409(self):
        self.revising()
        self.predict()
        self.assertEqual(self.post(PDF_A, rev=4).status, 200)
        self.freeze2(quiz_runner=FakeQuizRunner(self.original_sha()))
        self.assertEqual(self.state()[0], "PREDICTING")
        r = self.post(PDF_B, req="sl2", rev=5)
        self.assertEqual(r.status, 409, r.text)
        # 読み出しはできる
        self.assertEqual(sha(self.get().body), sha(PDF_A))

    def test_pending_quiz_after_p2_snapshot_is_409(self):
        self.revising()
        self.predict()
        self.freeze2(quiz_runner=FakeQuizRunner(self.original_sha(), status="infra_error"))
        self.assertEqual(self.state(), ("REVISING", 4))
        self.assertTrue(service.p2_snapshot_exists(self.conn, self.aid))
        self.assertEqual(self.post(PDF_A, rev=4).status, 409)

    def test_revision_mismatch_is_409(self):
        self.revising()
        self.assertEqual(self.post(PDF_A, rev=1).status, 409)


class OwnerTest(SlidesBase):
    def test_other_student_and_professor_cannot_post(self):
        self.revising()
        self.assertEqual(self.post(PDF_A, client=self.stranger()).status, 403)
        self.assertEqual(self.post(PDF_A, req="sl2", client=self.professor()).status, 403)
        self.assertEqual(Client_unauth(self).status, 401)

    def test_read_access(self):
        self.revising()
        self.assertEqual(self.get().status, 404)  # まだない
        self.assertEqual(self.post(PDF_A).status, 200)
        self.assertEqual(self.get(self.professor()).status, 200)
        self.assertEqual(self.get(self.stranger()).status, 403)


def Client_unauth(test):
    from n1.api.testing import Client

    return Client(test.app).post(f"/attempts/{test.aid}/slides", multipart=[("slides", "d.pdf", None, PDF_A)],
                                 headers=test.h("x", 3))


class StoreTest(SlidesBase):
    def test_response_get_headers_and_ref(self):
        self.revising()
        r = self.post(PDF_A)
        self.assertEqual(r.status, 200, r.text)
        body = r.json()
        self.assertEqual((body["sha256"], body["size"]), (sha(PDF_A), len(PDF_A)))
        self.assertTrue(body["uploaded_at"])
        g = self.get(self.professor())
        self.assertEqual(g.status, 200)
        self.assertEqual(g.body, PDF_A)
        self.assertEqual(g.header("Content-Type"), "application/pdf")
        self.assertTrue(g.header("Content-Disposition").startswith("attachment"))
        self.assertEqual(g.header("X-Content-Type-Options"), "nosniff")
        store = self.app.ctx.evidence
        commit = store.resolve(f"refs/attempts/{self.aid}/SLIDES-1")
        self.assertIsNotNone(commit)
        self.assertEqual(store.read(commit, "slides.pdf"), PDF_A)

    def test_resend_same_request_is_replayed(self):
        self.revising()
        first = self.post(PDF_A).json()
        again = self.post(PDF_A)
        self.assertEqual((again.status, again.header("Idempotent-Replay")), (200, "true"))
        self.assertEqual(again.json(), first)
        self.assertEqual(self.post(PDF_B).status, 409)  # 同じ要求 ID で内容が違う

    def test_same_content_new_request_is_idempotent(self):
        self.revising()
        first = self.post(PDF_A).json()
        second = self.post(PDF_A, req="sl2")
        self.assertEqual(second.status, 200)
        self.assertEqual(second.json(), first)
        self.assertEqual(len(self.rows("SELECT * FROM audit_events WHERE action='slides.upload'")), 1)

    def test_replacement_keeps_history(self):
        self.revising()
        first = self.post(PDF_A).json()
        second = self.post(PDF_B, req="sl2").json()
        self.assertNotEqual(first["sha256"], second["sha256"])
        self.assertEqual(self.get().body, PDF_B)
        store = self.app.ctx.evidence
        old = store.resolve(f"refs/attempts/{self.aid}/SLIDES-1")
        new = store.resolve(f"refs/attempts/{self.aid}/SLIDES-2")
        self.assertEqual(store.read(old, "slides.pdf"), PDF_A)  # 前の版の ref は動かない
        parents = store._git("rev-list", "--parents", "-n", "1", new).decode().split()[1:]
        self.assertEqual(len(parents), 1)
        self.assertEqual(store.read(parents[0], "slides.pdf"), PDF_A)  # 前の版が残る
        # A に戻すのは置き換え
        third = self.post(PDF_A, req="sl3").json()
        self.assertEqual(third["sha256"], sha(PDF_A))
        self.assertEqual(self.get().body, PDF_A)

    def test_slides_info(self):
        self.revising()
        self.assertIsNone(slides_info(self.conn, self.aid))
        self.post(PDF_A)
        info = slides_info(self.conn, self.aid)
        self.assertEqual(set(info), {"sha256", "size", "uploaded_at"})
        self.assertEqual(info["sha256"], sha(PDF_A))
        self.post(PDF_B, req="sl2")
        self.assertEqual(slides_info(self.conn, self.aid, store=self.app.ctx.evidence)["sha256"], sha(PDF_B))

    def test_missing_ref_is_restored_on_read(self):
        self.revising()
        self.post(PDF_A)
        store = self.app.ctx.evidence
        ref = f"refs/attempts/{self.aid}/SLIDES-1"
        store._git("update-ref", "-d", ref)
        self.assertIsNone(store.resolve(ref))
        self.assertEqual(self.get().body, PDF_A)
        self.assertIsNotNone(store.resolve(ref))

    def test_older_version_ref_published_after_stopped_upload(self):
        """§9.15：A が DB の確定直後に止まり、その間に B が確定しても、SLIDES-1 が欠けない。"""
        from unittest import mock

        self.revising()
        with mock.patch.object(slides, "_publish_quietly", lambda *a, **k: None):  # ref を張る前に止まる
            self.assertEqual(self.post(PDF_A).status, 200)
        store = self.app.ctx.evidence
        self.assertIsNone(store.resolve(f"refs/attempts/{self.aid}/SLIDES-1"))
        self.assertEqual(self.post(PDF_B, req="sl2").status, 200)
        one = store.resolve(f"refs/attempts/{self.aid}/SLIDES-1")
        two = store.resolve(f"refs/attempts/{self.aid}/SLIDES-2")
        self.assertIsNotNone(one)
        self.assertIsNotNone(two)
        self.assertEqual(store.read(one, "slides.pdf"), PDF_A)

    def test_older_missing_ref_is_restored_on_read(self):
        self.revising()
        self.post(PDF_A)
        self.post(PDF_B, req="sl2")
        store = self.app.ctx.evidence
        old = f"refs/attempts/{self.aid}/SLIDES-1"
        store._git("update-ref", "-d", old)
        self.get()
        self.assertIsNotNone(store.resolve(old))
        store._git("update-ref", "-d", old)
        slides_info(self.conn, self.aid, store=store)
        self.assertIsNotNone(store.resolve(old))

    def test_does_not_touch_other_refs(self):
        self.revising()
        before = self.rows("SELECT state, revision FROM attempts WHERE attempt_id=?", self.aid)
        self.post(PDF_A)
        self.assertEqual(self.rows("SELECT state, revision FROM attempts WHERE attempt_id=?", self.aid), before)
        self.assertTrue(evidence.ref_name(self.aid, "SLIDES-1").endswith("/SLIDES-1"))
        self.assertEqual(slides.PHASE, "SLIDES")


if __name__ == "__main__":
    unittest.main()
