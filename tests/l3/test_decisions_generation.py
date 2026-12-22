"""M1 判断ログの検証と、生成の提供者・ガードの単体テスト。"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

from l3helpers import REPLAY_DIR, dev_spec
from n1.contracts import Attempt, AttemptState, Forbidden, InvalidRequest, StateConflict
from n1.core import canonical
from n1.generation import (
    ALLOWED_STATES,
    GenerationUnavailable,
    ReplayProvider,
    check_allowed,
    phase_for_state,
)
from n1.specgate import decisions as m1

GOOD = {"reason": "R3 の期間を一箇所で変えたい", "rejected_alternative": "画面にも14日を直書きする案", "cost": "専用の方針クラスが1つ増える"}


def attempt(state, student="s1"):
    return Attempt("a1", "c1", "ev1", student, AttemptState(state), 1, None)


class DecisionTest(unittest.TestCase):
    def test_complete_decision_validates(self):
        values = m1.validate(GOOD)
        self.assertEqual(values["requirement_refs"], ["R3"])

    def test_missing_fields_are_reported(self):
        self.assertEqual(m1.missing_fields({"reason": "R1 で"}), ["rejected_alternative", "cost"])
        with self.assertRaises(InvalidRequest):
            m1.validate({"reason": "R1", "rejected_alternative": "案", "cost": " "})

    def test_reason_needs_requirement_reference(self):
        with self.assertRaises(InvalidRequest):
            m1.validate({**GOOD, "reason": "期間を一箇所で変えたい"})
        self.assertEqual(m1.requirement_refs("R1 と R12、R1、AR3"), ["R1", "R12"])
        # 全角の R も NFKC で拾う
        self.assertEqual(m1.requirement_refs("Ｒ３ を変える"), ["R3"])

    def test_known_requirements_are_checked_when_given(self):
        self.assertTrue(m1.problems({**GOOD, "reason": "R9 のため"}, known_requirements={"R1", "R3"}))
        self.assertEqual(m1.problems(GOOD, known_requirements={"R3"}), [])

    def test_none_is_not_a_rejected_alternative(self):
        for value in ("なし", "特になし", "None", "N/A", "ー", "な し", "無し"):
            with self.subTest(value=value):
                with self.assertRaises(InvalidRequest):
                    m1.validate({**GOOD, "rejected_alternative": value})

    def test_client_server_time_is_ignored(self):
        values = m1.validate({**GOOD, "server_time_utc": "1999-01-01T00:00:00Z"})
        self.assertNotIn("server_time_utc", values)


class GuardTest(unittest.TestCase):
    def test_allowed_only_in_authoring_and_revising(self):
        for state in AttemptState:
            with self.subTest(state=state):
                if state in ALLOWED_STATES:
                    check_allowed(attempt(state), "s1")
                else:
                    with self.assertRaises(StateConflict):
                        check_allowed(attempt(state), "s1")

    def test_non_owner_is_forbidden_before_state(self):
        with self.assertRaises(Forbidden):
            check_allowed(attempt("AUTHORING"), "s2")
        with self.assertRaises(Forbidden):
            check_allowed(attempt("FROZEN"), "s2")

    def test_phase_for_state(self):
        self.assertEqual(phase_for_state(AttemptState.AUTHORING), "P1")
        self.assertEqual(phase_for_state(AttemptState.REVISING), "P2")
        with self.assertRaises(StateConflict):
            phase_for_state(AttemptState.FROZEN)


class ReplayProviderTest(unittest.TestCase):
    def test_exact_match_then_default(self):
        p = ReplayProvider(REPLAY_DIR)
        exact = p.generate(dev_spec(1), attempt_id="a1", phase="P1", request_id="r1")
        self.assertTrue(exact.is_replay)
        self.assertEqual((exact.replay_id, exact.match), ("test-replay-dev1", "spec_sha"))
        other = p.generate(dev_spec(2), attempt_id="a1", phase="P1", request_id="r2")
        self.assertEqual((other.replay_id, other.match, other.is_replay), ("test-replay-default", "default", True))
        self.assertEqual(other.artifact_sha, canonical.sha256({"files": other.files}))

    def test_no_data_is_unavailable(self):
        p = ReplayProvider(Path(REPLAY_DIR) / "does-not-exist")
        with self.assertRaises(GenerationUnavailable):
            p.generate(dev_spec(1), attempt_id="a1", phase="P1", request_id="r1")

    def test_generation_code_does_not_call_external_services(self):
        # 生成の実装が外部への通信・プロセス起動・動的実行を import していないこと（静的に確かめる）
        src = Path(__file__).resolve().parents[2] / "src" / "n1" / "generation"
        banned = {"urllib", "http", "socket", "subprocess", "requests", "anthropic", "importlib", "ssl"}
        for path in src.glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module]
                for n in names:
                    with self.subTest(file=path.name, module=n):
                        self.assertNotIn(n.split(".")[0], banned)
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, {"exec", "eval", "compile", "__import__"})


if __name__ == "__main__":
    unittest.main()
