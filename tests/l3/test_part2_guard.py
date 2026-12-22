"""interfaces §9.4: REVISING（Part 2）の生成・改訂の前に L4 の予測確定を確かめる。

L4 の n1.change がこのブランチにない間は、予測が確定していないのと同じ 409 で受ける。
"""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from unittest import mock

from l3helpers import dev_spec
from n1.contracts import AttemptState, StateConflict
from n1.core import db
from n1.generation import guard
from test_routes_spec import RoutesTestBase

L4_HOOK = "n1.generation.guard._l4_require_prediction_fixed"


def _att(state: AttemptState, attempt_id: str = "a1"):
    return types.SimpleNamespace(state=state, attempt_id=attempt_id, student_id="s1")


class GuardUnitTest(unittest.TestCase):
    def test_authoring_does_not_ask_l4(self):
        hook = mock.Mock(side_effect=AssertionError("AUTHORING で L4 を呼んだ"))
        with mock.patch(L4_HOOK, return_value=hook) as finder:
            guard.require_part2_open(object(), _att(AttemptState.AUTHORING))
        finder.assert_not_called()
        hook.assert_not_called()

    def test_revising_without_l4_is_409(self):
        with mock.patch(L4_HOOK, return_value=None):
            with self.assertRaises(StateConflict) as cm:
                guard.require_part2_open(object(), _att(AttemptState.REVISING))
        self.assertIn(guard.PREDICTION_NOT_FIXED, str(cm.exception))

    def test_revising_calls_l4_with_conn_and_attempt_id(self):
        conn = object()
        hook = mock.Mock(return_value=None)
        with mock.patch(L4_HOOK, return_value=hook):
            guard.require_part2_open(conn, _att(AttemptState.REVISING, "att-9"))
        hook.assert_called_once_with(conn, "att-9")

    def test_l4_refusal_propagates(self):
        hook = mock.Mock(side_effect=StateConflict("影響予測が確定するまで Part 2 は開けない"))
        with mock.patch(L4_HOOK, return_value=hook):
            with self.assertRaises(StateConflict):
                guard.check_allowed_in(object(), _att(AttemptState.REVISING), "s1")

    def test_finder_uses_n1_change_when_present(self):
        fake = types.ModuleType("n1.change")
        fake.require_prediction_fixed = lambda conn, attempt_id: None
        with mock.patch.dict(sys.modules, {"n1.change": fake}):
            self.assertIs(guard._l4_require_prediction_fixed(), fake.require_prediction_fixed)

    def test_finder_is_none_without_n1_change(self):
        if importlib.util.find_spec("n1.change") is not None:
            self.skipTest("n1.change がある（L4 が統合済み）")
        self.assertIsNone(guard._l4_require_prediction_fixed())


class Part2RoutesTest(RoutesTestBase):
    """DRAFT の後に DB で状態を REVISING にして、HTTP の経路を確かめる。"""

    def setUp(self):
        super().setUp()
        self.draft()
        conn = db.connect(self.app.ctx.db_path)
        try:
            conn.execute("UPDATE attempts SET state='REVISING' WHERE attempt_id=?", (self.aid,))
            conn.commit()
        finally:
            conn.close()

    def save(self, req="s1", rev=1):
        return self.student.post(f"/attempts/{self.aid}/spec", json_body={"spec": dev_spec(1)}, headers=self.h(req, rev))

    def test_without_l4_generation_decision_and_save_are_409(self):
        with mock.patch(L4_HOOK, return_value=None):
            for r in (self.generate(), self.decide(), self.save()):
                self.assertEqual(r.status, 409, r.text)
        self.assertEqual(self.spy.calls, [])
        self.assertEqual(self.rows("SELECT * FROM generation_artifacts"), [])
        self.assertEqual(self.rows("SELECT * FROM decisions"), [])

    def test_with_l4_fixed_generation_decision_and_save_pass(self):
        hook = mock.Mock(return_value=None)
        with mock.patch(L4_HOOK, return_value=hook):
            g = self.generate()
            self.assertEqual(g.status, 201, g.text)
            self.assertEqual(self.spy.calls[-1]["phase"], "P2")
            d = self.decide(rev=g.json().get("revision", 1))
            self.assertEqual(d.status, 201, d.text)
            s = self.save(rev=d.json().get("revision", 1))
            self.assertEqual(s.status, 201, s.text)
        self.assertTrue(hook.call_count >= 3)
        for call in hook.call_args_list:
            self.assertEqual(call.args[1], self.aid)

    def test_l4_refusal_is_409(self):
        hook = mock.Mock(side_effect=StateConflict("影響予測が確定するまで Part 2 は開けない"))
        with mock.patch(L4_HOOK, return_value=hook):
            self.assertEqual(self.generate().status, 409)
        self.assertEqual(self.spy.calls, [])


if __name__ == "__main__":
    unittest.main()
