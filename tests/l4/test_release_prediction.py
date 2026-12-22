"""変更の公開（FROZEN→CHANGE_OPEN）と影響予測（CHANGE_OPEN→REVISING）・M5 の採点。"""

import json
import unittest
from fractions import Fraction

from n1.change import prediction
from n1.change import publication as release
from n1.change.materials import MaterialsResolver
from n1.contracts import Forbidden, InvalidRequest, RevisionConflict, StateConflict
from n1.core import db

from l4_helpers import GOOD_PREDICTION, TempDirTest, add_attempt, seed_course, state_of

OPTIONS = ["R1", "R2", "R3", "R4", "R5", "A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8", "A9"]


class ScoreTest(unittest.TestCase):
    def test_formula(self):
        F = Fraction
        self.assertEqual(prediction.score_prediction(["R3", "A2"], ["A8", "A9"], ["R3", "A2"], ["A8", "A9"]), (F(5), F(5)))
        # 正解 1 件＋誤選択 1 件、鍵がその 1 件なら 2.5 点（設計 §5）
        self.assertEqual(prediction.jaccard_points(["R3", "A1"], ["R3"]), F(5, 2))
        # 全部選ぶと余分が減点
        self.assertEqual(prediction.jaccard_points(OPTIONS, ["R3", "A2"]), F(5 * 2, 14))
        # 双方空は満点、片方だけ空は 0
        self.assertEqual(prediction.jaccard_points([], []), F(5))
        self.assertEqual(prediction.jaccard_points([], ["A8"]), F(0))
        self.assertEqual(prediction.jaccard_points(["A8"], []), F(0))
        self.assertEqual(prediction.jaccard_points(["A1"], ["A8"]), F(0))


class ValidateTest(unittest.TestCase):
    def check_422(self, body):
        with self.assertRaises(InvalidRequest):
            prediction.validate(body, OPTIONS)

    def test_valid_is_normalized_to_presented_order(self):
        out = prediction.validate({**GOOD_PREDICTION, "change_set": ["A2", "R3"]}, OPTIONS)
        self.assertEqual(out["change_set"], ["R3", "A2"])
        self.assertEqual(out["keep_set"], ["A8", "A9"])

    def test_explicit_none(self):
        out = prediction.validate({**GOOD_PREDICTION, "keep_set": [], "none_keep": True}, OPTIONS)
        self.assertEqual(out["keep_set"], [])

    def test_rejections(self):
        self.check_422({**GOOD_PREDICTION, "keep_set": []})  # 空なのに「なし」の明示がない
        self.check_422({**GOOD_PREDICTION, "none_keep": True})  # 「なし」と ID の併記
        self.check_422({**GOOD_PREDICTION, "none_keep": "yes"})
        self.check_422({**GOOD_PREDICTION, "change_set": ["R3", "X9"]})  # 未知の ID
        self.check_422({**GOOD_PREDICTION, "change_set": ["R3", "R3"]})  # 重複
        self.check_422({**GOOD_PREDICTION, "keep_set": ["A2", "A8"]})  # 両方の集合
        self.check_422({**GOOD_PREDICTION, "change_set": "R3"})
        self.check_422({**GOOD_PREDICTION, "change_set": [3]})
        self.check_422({**GOOD_PREDICTION, "reasons": {}})  # 理由なし
        self.check_422({**GOOD_PREDICTION, "reasons": "x"})
        self.check_422({**GOOD_PREDICTION, "reasons": {"change": "x", "keep": "  "}})
        self.check_422({**GOOD_PREDICTION, "reasons": {"X9": "x"}})  # 未知のキー
        self.check_422({**GOOD_PREDICTION, "reasons": {"R3": 1}})
        self.check_422({**GOOD_PREDICTION, "reasons": {"R3": "あ" * 4001}})

    def test_reason_keys(self):
        """理由は枠全体（change・keep）でも、選択肢の ID ごと（L6 の画面）でもよい。"""
        for reasons in ({"change": "x"}, {"A2": "R3 の期間が変わる"}, {"R1": "選ばなかった理由", "keep": "y"}):
            with self.subTest(reasons=reasons):
                out = prediction.validate({**GOOD_PREDICTION, "reasons": reasons}, OPTIONS)
                self.assertEqual(out["reasons"], reasons)
        self.check_422({**GOOD_PREDICTION, "extra": 1})
        self.check_422([])


class ReleaseTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.conn = db.connect(self.tmp / "t.db")
        self.addCleanup(self.conn.close)
        seed_course(self.conn)
        add_attempt(self.conn, "a1", "s1")
        add_attempt(self.conn, "a2", "s2")

    def test_release_binds_each_frozen_attempt_once(self):
        rel = release.release(self.conn, "ev1", "p1")
        self.assertTrue(rel.created)
        self.assertEqual(rel.card, "C2")
        self.assertEqual(rel.bound_attempt_ids, ("a1", "a2"))
        self.assertEqual(state_of(self.conn, "a1"), ("CHANGE_OPEN", 3))
        b = release.binding(self.conn, "a1")
        self.assertEqual(b["change_release_id"], rel.change_release_id)
        self.assertEqual(b["p1_snapshot_id"], "snap-a1-p1")
        self.assertIsNotNone(b["p1_spec_sha"])
        # 再び呼んでも新しい公開を作らず（再配布しない）、時刻も束縛も変わらない
        again = release.release(self.conn, "ev1", "p1")
        self.assertFalse(again.created)
        self.assertEqual((again.change_release_id, again.released_at_utc), (rel.change_release_id, rel.released_at_utc))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM change_releases").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM audit_events WHERE action='change.bind'").fetchone()[0], 2)
        self.assertEqual(state_of(self.conn, "a1"), ("CHANGE_OPEN", 3))

    def test_late_frozen_attempt_is_bound_on_next_call(self):
        add_attempt(self.conn, "a3", "s1", state="AUTHORING")
        rel = release.release(self.conn, "ev1", "p1")
        self.assertEqual(rel.bound_attempt_ids, ("a1", "a2"))
        self.assertEqual(state_of(self.conn, "a3"), ("AUTHORING", 1))

    def test_only_course_professor_can_release(self):
        for actor in ("s1", "p9"):
            with self.subTest(actor=actor), self.assertRaises(Forbidden):
                release.release(self.conn, "ev1", actor)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM change_releases").fetchone()[0], 0)

    def test_expected_count_is_checked(self):
        with self.assertRaises(RevisionConflict):
            release.release(self.conn, "ev1", "p1", expected_release_count=1)
        release.release(self.conn, "ev1", "p1", expected_release_count=0)
        with self.assertRaises(RevisionConflict):
            release.release(self.conn, "ev1", "p1", expected_release_count=0)

    def test_tampered_card_blocks_release(self):
        base = MaterialsResolver()

        def tampered_json(ref):
            data = base(ref)
            if ref.endswith("cards/C2.json"):
                doc = json.loads(data)
                doc["keep_acs"] = []
                return json.dumps(doc).encode()
            return data

        with self.assertRaises(StateConflict):
            release.release(self.conn, "ev1", "p1", resolver=tampered_json)
        self.assertEqual(state_of(self.conn, "a1"), ("FROZEN", 2))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM change_releases").fetchone()[0], 0)

    def test_record_view_is_first_only(self):
        with self.assertRaises(StateConflict):
            release.record_view(self.conn, "a1")  # 未公開
        release.release(self.conn, "ev1", "p1")
        first = release.record_view(self.conn, "a1")
        self.assertEqual(release.record_view(self.conn, "a1"), first)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM change_views").fetchone()[0], 1)

    def test_student_card_hides_keys(self):
        card = {"card_id": "C2", "title": "t", "variant": "v", "invariant": "i", "examples": [],
                "affected_acs": ["A2"], "keep_acs": ["A8"], "options": [{"id": "O1"}], "eligibility": {}}
        out = release.student_card(card, prediction_fixed=False)
        self.assertEqual(set(out), {"card_id", "title", "variant", "invariant", "examples"})
        self.assertIn("options", release.student_card(card, prediction_fixed=True))
        self.assertNotIn("affected_acs", release.student_card(card, prediction_fixed=True))


class UnapprovedReleaseTest(TempDirTest):
    def test_unapproved_exam_version_cannot_release(self):
        conn = db.connect(self.tmp / "t.db")
        self.addCleanup(conn.close)
        seed_course(conn, approve=False)
        add_attempt(conn, "a1", "s1")
        with self.assertRaises(StateConflict):
            release.release(conn, "ev1", "p1")


class PredictionTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.conn = db.connect(self.tmp / "t.db")
        self.addCleanup(self.conn.close)
        seed_course(self.conn)
        add_attempt(self.conn, "a1", "s1")
        add_attempt(self.conn, "a2", "s2")

    def submit(self, body=GOOD_PREDICTION, *, actor="s1", req="r1", rev=3, aid="a1"):
        return prediction.submit_prediction_body(self.conn, aid, body,actor_id=actor, request_id=req, expected_revision=rev)

    def test_not_before_release(self):
        with self.assertRaises(StateConflict):
            self.submit(rev=2)

    def test_submit_fixes_prediction_and_moves_to_revising(self):
        release.release(self.conn, "ev1", "p1")
        self.assertFalse(prediction.is_prediction_fixed(self.conn, "a1"))
        with self.assertRaises(StateConflict):
            prediction.require_prediction_fixed(self.conn, "a1")
        body, replayed = self.submit()
        self.assertFalse(replayed)
        self.assertEqual((body["state"], body["revision"]), ("REVISING", 4))
        self.assertEqual(state_of(self.conn, "a1"), ("REVISING", 4))
        prediction.require_prediction_fixed(self.conn, "a1")
        stored = prediction.get_prediction(self.conn, "a1")
        self.assertEqual(stored["change_set"], ["R3", "A2"])
        self.assertEqual(stored["answer_key_version"], "K-2026.12.22-1")
        self.assertNotIn("m5", body)
        # 再送は同じ応答で、行を増やさない
        again, replayed = self.submit()
        self.assertTrue(replayed)
        self.assertEqual(again, body)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM predictions").fetchone()[0], 1)
        # 本文が違う再送は 409、新しい要求は状態違反 409
        from n1.contracts import IdempotencyConflict

        with self.assertRaises(IdempotencyConflict):
            self.submit({**GOOD_PREDICTION, "keep_set": ["A9"]})
        with self.assertRaises(StateConflict):
            self.submit(req="r2", rev=4)
        score = prediction.score_attempt(self.conn, "a1")
        self.assertEqual(score["total"], {"num": 10, "den": 1})

    def test_invalid_body_does_not_transition(self):
        release.release(self.conn, "ev1", "p1")
        with self.assertRaises(InvalidRequest):
            self.submit({**GOOD_PREDICTION, "keep_set": ["A2"]})
        self.assertEqual(state_of(self.conn, "a1"), ("CHANGE_OPEN", 3))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM predictions").fetchone()[0], 0)

    def test_only_owner(self):
        release.release(self.conn, "ev1", "p1")
        for actor in ("s2", "p1"):
            with self.subTest(actor=actor), self.assertRaises(Forbidden):
                self.submit(actor=actor)

    def test_revision_conflict(self):
        release.release(self.conn, "ev1", "p1")
        with self.assertRaises(RevisionConflict):
            self.submit(rev=2)

    def test_partial_score(self):
        release.release(self.conn, "ev1", "p1")
        self.submit({**GOOD_PREDICTION, "change_set": ["R3", "A1"], "keep_set": [], "none_keep": True})
        score = prediction.score_attempt(self.conn, "a1")
        self.assertEqual(score["change"], {"num": 5, "den": 3})  # |{R3}| / |{R3,A1,A2}|
        self.assertEqual(score["keep"], {"num": 0, "den": 1})


if __name__ == "__main__":
    unittest.main()
