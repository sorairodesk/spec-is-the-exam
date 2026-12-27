"""L6 の UI が呼ぶ n1.change の公開の名前と形（services.py の自動検出で拾われる属性）。"""

import inspect

import n1.change as change
from n1.contracts import Attempt, Forbidden, InvalidRequest
from n1.core import db

from l4_helpers import GOOD_TICKET, TempDirTest, add_attempt, seed_course, state_of

STUDENT_KEYS = {"card_id", "title", "variant", "invariant", "examples", "choice_ids", "choice_labels",
                "prediction_fixed"}


class PublicApiTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.conn = db.connect(self.tmp / "t.db")
        self.addCleanup(self.conn.close)
        seed_course(self.conn)
        add_attempt(self.conn, "a1", "s1")
        add_attempt(self.conn, "a2", "s2")

    def submit(self, aid="a1", actor="s1", req="r1", **kw):
        args = dict(change_set=["A2"], keep_set=["A8", "A9"], reasons={"A2": "R3 の期間が変わる"},
                    actor_id=actor, request_id=req, expected_revision=3)
        args.update(kw)
        return change.submit_prediction(self.conn, aid, **args)

    def test_names_are_functions_not_modules(self):
        for name in ("release", "record_view", "card_for_attempt", "submit_prediction"):
            with self.subTest(name=name):
                self.assertTrue(inspect.isfunction(getattr(change, name)))
        params = inspect.signature(change.submit_prediction).parameters
        for name in ("change_set", "keep_set", "reasons", "actor_id", "request_id", "expected_revision"):
            self.assertEqual(params[name].kind, inspect.Parameter.KEYWORD_ONLY)

    def test_card_for_attempt(self):
        self.assertIsNone(change.card_for_attempt(self.conn, "a1"))  # 未公開
        rel = change.release(self.conn, "ev1", "p1")
        self.assertEqual(rel.card, "C2")
        card = change.card_for_attempt(self.conn, "a1")
        self.assertEqual(set(card), STUDENT_KEYS)
        self.assertEqual(card["title"], "標準貸出期間の変更")
        self.assertEqual({k for ex in card["examples"] for k in ex}, {"input", "before", "after"})
        self.assertEqual(len(card["choice_ids"]), 14)
        self.assertEqual(card["choice_ids"][:2], ["R1", "R2"])
        self.assertFalse(card["prediction_fixed"])
        self.assertIsInstance(change.record_view(self.conn, "a1"), str)

    def test_submit_prediction_returns_attempt(self):
        change.release(self.conn, "ev1", "p1")
        att = self.submit()
        self.assertIsInstance(att, Attempt)
        self.assertEqual((att.state.value, att.revision), ("REVISING", 4))
        self.assertEqual(self.submit(), att)  # 再送は同じ Attempt
        card = change.card_for_attempt(self.conn, "a1")
        self.assertTrue(card["prediction_fixed"])
        self.assertNotIn("options", card)  # 対応案は変更票の確定後（interfaces §9.10）
        change.submit_ticket(self.conn, "a1", "s1", GOOD_TICKET, request_id="tk", expected_revision=4)
        self.assertIn("options", change.card_for_attempt(self.conn, "a1"))
        row = self.conn.execute("SELECT reasons_json FROM predictions WHERE attempt_id='a1'").fetchone()
        self.assertIn("R3 の期間", row[0])

    def test_none_must_be_explicit(self):
        change.release(self.conn, "ev1", "p1")
        with self.assertRaises(InvalidRequest):
            self.submit(keep_set=[])
        self.assertEqual(state_of(self.conn, "a1"), ("CHANGE_OPEN", 3))
        att = self.submit(keep_set=[], none_keep=True, req="r2")
        self.assertEqual(att.state.value, "REVISING")

    def test_only_owner(self):
        change.release(self.conn, "ev1", "p1")
        with self.assertRaises(Forbidden):
            self.submit(actor="s2")
