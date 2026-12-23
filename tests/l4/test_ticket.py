"""変更票（interfaces §9.10）：入口、検証（422）、状態（409）、本人だけ（403）、冪等、decisions(P2) の同一取引。"""

import copy
import json

from n1.api.app import Config, make_app
from n1.api.deps import COOKIE_NAME, sign_session
from n1.api.testing import Client
from n1.change import ticket as ticket_mod
from n1.contracts import Forbidden, IdempotencyConflict, InvalidRequest, StateConflict
from n1.core import attempts

from l4_helpers import GOOD_PREDICTION, GOOD_TICKET, TempDirTest, add_attempt, seed_course, state_of

SECRET = b"k" * 32


class TicketBase(TempDirTest):
    def setUp(self):
        super().setUp()
        self.app = make_app(Config(data_dir=self.tmp / "data", secret=SECRET))
        self.conn = self.app.ctx.connect()
        self.addCleanup(self.conn.close)
        seed_course(self.conn)
        add_attempt(self.conn, "a1", "s1")
        add_attempt(self.conn, "a2", "s2")

    def client(self, user_id):
        c = Client(self.app)
        c.cookies[COOKIE_NAME] = sign_session(SECRET, user_id)
        return c

    def to_revising(self, aid="a1", user="s1"):
        r = self.client("p1").post("/exam_versions/ev1/change_release", json_body={},
                                   headers={"X-Request-Id": "rel", "If-Match": "0"})
        self.assertEqual(r.status, 201, r.text)
        r = self.client(user).post(f"/attempts/{aid}/prediction", json_body=GOOD_PREDICTION,
                                   headers={"X-Request-Id": f"pred-{aid}", "If-Match": "3"})
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual(state_of(self.conn, aid), ("REVISING", 4))

    def post(self, body=None, *, user="s1", aid="a1", req="tk-1", rev="4"):
        return self.client(user).post(f"/attempts/{aid}/change-ticket", json_body=GOOD_TICKET if body is None else body,
                                      headers={"X-Request-Id": req, "If-Match": rev})

    def count(self, table, aid="a1"):
        if table == "decisions":  # 土台の fixture が P1 の判断を1件入れているので、P2 だけ数える
            return self.conn.execute(
                "SELECT COUNT(*) FROM decisions WHERE attempt_id=? AND phase='P2'", (aid,)).fetchone()[0]
        return self.conn.execute(f"SELECT COUNT(*) FROM {table} WHERE attempt_id=?", (aid,)).fetchone()[0]

    def changed(self, **kw):
        body = copy.deepcopy(GOOD_TICKET)
        body.update(kw)
        return body


class TicketHttpTest(TicketBase):
    def test_submit_creates_ticket_and_p2_decision_in_one_transaction(self):
        self.to_revising()
        r = self.post()
        self.assertEqual(r.status, 201, r.text)
        out = r.json()
        self.assertEqual(out["variant"], GOOD_TICKET["variant"])
        self.assertEqual(out["affected"], ["R3", "A2"])
        self.assertEqual(len(out["options"]), 3)
        self.assertEqual(out["recommendation"], 1)
        self.assertEqual(out["revision"], 4)  # 状態は動かさない
        self.assertEqual(state_of(self.conn, "a1"), ("REVISING", 4))
        t = self.conn.execute("SELECT * FROM change_tickets WHERE attempt_id='a1'").fetchone()
        self.assertTrue(t["parent_p1_sha"])
        self.assertEqual(t["change_release_id"], self.conn.execute("SELECT change_release_id FROM change_releases").fetchone()[0])
        self.assertEqual(t["student_decision"], GOOD_TICKET["reason"])
        d = self.conn.execute("SELECT * FROM decisions WHERE attempt_id='a1' AND phase='P2'").fetchall()
        self.assertEqual(len(d), 1)
        self.assertEqual(d[0]["reason"], GOOD_TICKET["reason"])
        self.assertIn("R3", json.loads(d[0]["requirement_refs"]))
        self.assertEqual(d[0]["rejected_alternative"], "期間を定数で直す／会員種別ごとに期間を持つ")
        self.assertEqual(d[0]["cost"], GOOD_TICKET["cost"])
        self.assertEqual(out["decision_id"], d[0]["decision_id"])
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM audit_events WHERE action='change.ticket'").fetchone()[0], 1)

    def test_get_for_owner_and_professor_only(self):
        self.to_revising()
        self.assertEqual(self.client("s1").get("/attempts/a1/change-ticket").status, 404)
        self.assertEqual(self.post().status, 201)
        for user in ("s1", "p1"):
            g = self.client(user).get("/attempts/a1/change-ticket")
            self.assertEqual(g.status, 200, g.text)
            self.assertEqual(g.json()["reason"], GOOD_TICKET["reason"])
        self.assertEqual(self.client("s2").get("/attempts/a1/change-ticket").status, 403)
        self.assertEqual(Client(self.app).get("/attempts/a1/change-ticket").status, 401)

    def test_post_requires_login_owner_and_headers(self):
        self.to_revising()
        self.assertEqual(Client(self.app).post("/attempts/a1/change-ticket", json_body=GOOD_TICKET,
                                               headers={"X-Request-Id": "x", "If-Match": "4"}).status, 401)
        self.assertEqual(self.post(user="s2").status, 403)  # 他の学生
        self.assertEqual(self.post(user="p1").status, 403)  # 教授も出せない
        self.assertEqual(self.client("s1").post("/attempts/a1/change-ticket", json_body=GOOD_TICKET).status, 422)
        self.assertEqual(self.count("change_tickets"), 0)
        self.assertEqual(self.count("decisions"), 0)

    def test_wrong_state_is_409(self):
        # 変更カードの公開前（FROZEN）
        self.assertEqual(self.post(rev="2").status, 409)
        # 公開後で、影響予測の前（CHANGE_OPEN）
        self.client("p1").post("/exam_versions/ev1/change_release", json_body={},
                               headers={"X-Request-Id": "rel", "If-Match": "0"})
        self.assertEqual(self.post(rev="3").status, 409)
        self.assertEqual(self.count("change_tickets"), 0)

    def test_stale_revision_is_409(self):
        self.to_revising()
        self.assertEqual(self.post(rev="3").status, 409)
        self.assertEqual(self.count("change_tickets"), 0)

    def test_after_p2_snapshot_is_409(self):
        self.to_revising()
        self.conn.execute("INSERT INTO snapshots(snapshot_id, attempt_id, phase, git_ref) VALUES ('p2x','a1','P2','c')")
        self.assertEqual(self.post().status, 409)
        self.assertEqual(self.count("change_tickets"), 0)

    def test_replay_same_request_returns_same_ticket(self):
        self.to_revising()
        first = self.post()
        again = self.post()
        self.assertEqual(first.status, 201)
        self.assertEqual(again.status, 200, again.text)
        self.assertEqual(again.header("Idempotent-Replay"), "true")
        self.assertEqual(again.json()["ticket_id"], first.json()["ticket_id"])
        self.assertEqual(self.count("change_tickets"), 1)
        self.assertEqual(self.count("decisions"), 1)

    def test_crlf_text_resend_with_new_request_id_is_idempotent_and_has_decision_id(self):
        self.to_revising()
        body = self.changed(cost="管理\r\n負担")
        first = self.post(body, req="tk-1")
        self.assertEqual(first.status, 201, first.text)
        again = self.post(body, req="tk-2")
        self.assertEqual(again.status, 200, again.text)
        self.assertEqual(again.json()["ticket_id"], first.json()["ticket_id"])
        self.assertEqual(again.json()["cost"], "管理\n負担")
        self.assertTrue(first.json()["decision_id"])
        self.assertEqual(again.json()["decision_id"], first.json()["decision_id"])

    def test_resend_returns_own_decision_id_when_another_p2_decision_came_first(self):
        # 変更票より先に別の P2 判断が登録されていても、再送は初回と同じ decision_id を返す。
        self.to_revising()
        self.conn.execute(
            "INSERT INTO decisions(decision_id, attempt_id, phase, reason, requirement_refs, rejected_alternative,"
            " cost, server_time_utc) VALUES ('d_0000early','a1','P2','先行 R3','[\"R3\"]','x','c','2000-01-01T00:00:00Z')")
        first = self.post(req="tk-1")
        self.assertEqual(first.status, 201, first.text)
        self.assertNotEqual(first.json()["decision_id"], "d_0000early")
        again = self.post(req="tk-2")
        self.assertEqual(again.status, 200, again.text)
        self.assertEqual(again.json()["decision_id"], first.json()["decision_id"])

    def test_same_content_with_new_request_id_is_idempotent(self):
        self.to_revising()
        first = self.post(req="tk-1")
        again = self.post(req="tk-2")
        self.assertEqual(again.status, 200, again.text)
        self.assertEqual(again.json()["ticket_id"], first.json()["ticket_id"])
        self.assertEqual(self.count("change_tickets"), 1)
        self.assertEqual(self.count("decisions"), 1)

    def test_different_content_after_confirmation_is_409(self):
        self.to_revising()
        self.assertEqual(self.post().status, 201)
        r = self.post(self.changed(cost="別の代償"), req="tk-2")
        self.assertEqual(r.status, 409, r.text)
        self.assertEqual(self.count("change_tickets"), 1)
        row = self.conn.execute("SELECT cost FROM change_tickets WHERE attempt_id='a1'").fetchone()
        self.assertEqual(row["cost"], GOOD_TICKET["cost"])
        self.assertEqual(self.count("decisions"), 1)

    def test_same_request_id_with_different_body_is_409(self):
        self.to_revising()
        self.assertEqual(self.post().status, 201)
        self.assertEqual(self.post(self.changed(cost="別の代償")).status, 409)

    def test_other_student_cannot_replay_request_id(self):
        self.to_revising()
        self.assertEqual(self.post().status, 201)
        self.assertEqual(self.post(user="s2", aid="a1").status, 403)


class TicketValidationTest(TicketBase):
    def setUp(self):
        super().setUp()
        self.to_revising()

    def reject(self, body, why):
        r = self.post(body, req=f"bad-{why}")
        self.assertEqual(r.status, 422, (why, r.text))
        self.assertEqual(self.count("change_tickets"), 0, why)
        self.assertEqual(self.count("decisions"), 0, why)

    def test_empty_and_none_values(self):
        for key in ("variant", "invariant", "cost", "reason"):
            for value in ("", "   ", "なし", "ナシ", "特になし"):
                self.reject(self.changed(**{key: value}), f"{key}-{value!r}")

    def test_missing_and_unknown_keys(self):
        for key in GOOD_TICKET:
            body = copy.deepcopy(GOOD_TICKET)
            del body[key]
            self.reject(body, f"missing-{key}")
        self.reject(self.changed(extra="x"), "unknown-key")
        self.reject([GOOD_TICKET], "not-an-object")

    def test_affected_must_be_known_unique_nonempty_ids(self):
        self.reject(self.changed(affected=[]), "affected-empty")
        self.reject(self.changed(affected=["R3", "R99"]), "affected-unknown")
        self.reject(self.changed(affected=["R3", "R3"]), "affected-duplicate")
        self.reject(self.changed(affected="R3"), "affected-not-list")
        self.reject(self.changed(affected=[3]), "affected-not-string")

    def test_options_must_be_three_distinct_with_cost(self):
        opts = copy.deepcopy(GOOD_TICKET["options"])
        self.reject(self.changed(options=opts[:2]), "options-two")
        self.reject(self.changed(options=opts + [{"title": "案4", "cost": "c"}]), "options-four")
        self.reject(self.changed(options=[opts[0], opts[0], opts[2]]), "options-duplicate")
        self.reject(self.changed(options=[opts[0], opts[1], {"title": "案3", "cost": ""}]), "option-empty-cost")
        self.reject(self.changed(options=[opts[0], opts[1], {"title": "", "cost": "c"}]), "option-empty-title")
        self.reject(self.changed(options=[opts[0], opts[1], {"title": "案3", "cost": "c", "x": 1}]), "option-extra-key")
        self.reject(self.changed(options="x"), "options-not-list")

    def test_recommendation_is_one_to_three(self):
        for value in (0, 4, -1, "1", None, 1.5, True):
            self.reject(self.changed(recommendation=value), f"rec-{value!r}")

    def test_reason_needs_a_requirement_id(self):
        self.reject(self.changed(reason="期間を設定値にする"), "reason-no-rid")

    def test_reason_with_requirement_id_not_in_ledger_is_422(self):
        self.reject(self.changed(affected=["R3"], reason="R99 のため期間を変更する"), "reason-unknown-r")
        self.reject(self.changed(reason="R3 と R99 のため期間を変更する"), "reason-partly-unknown-r")

    def test_overlong_value(self):
        self.reject(self.changed(variant="あ" * 4001), "too-long")

    def test_good_body_still_passes_after_rejections(self):
        self.reject(self.changed(recommendation=9), "rec-9")
        self.assertEqual(self.post(req="ok").status, 201)


class TicketModuleTest(TicketBase):
    def test_owner_check_is_before_anything_else(self):
        self.to_revising()
        with self.assertRaises(Forbidden):
            ticket_mod.submit_ticket(self.conn, "a1", "s2", GOOD_TICKET, request_id="r", expected_revision=4)

    def test_invalid_request_and_state_conflict_types(self):
        with self.assertRaises(StateConflict):  # まだ REVISING ではない
            ticket_mod.submit_ticket(self.conn, "a1", "s1", GOOD_TICKET, request_id="r0")
        self.to_revising()
        with self.assertRaises(InvalidRequest):
            ticket_mod.submit_ticket(self.conn, "a1", "s1", {**GOOD_TICKET, "variant": ""}, request_id="r1")

    def test_replay_flag_and_operation_conflict(self):
        self.to_revising()
        _, replayed = ticket_mod.submit_ticket(self.conn, "a1", "s1", GOOD_TICKET, request_id="r1")
        self.assertFalse(replayed)
        _, replayed = ticket_mod.submit_ticket(self.conn, "a1", "s1", GOOD_TICKET, request_id="r1")
        self.assertTrue(replayed)
        with self.assertRaises(IdempotencyConflict):
            ticket_mod.submit_ticket(self.conn, "a1", "s1", self.changed(cost="別"), request_id="r1")

    def test_ticket_rows_are_append_only(self):
        self.to_revising()
        ticket_mod.submit_ticket(self.conn, "a1", "s1", GOOD_TICKET, request_id="r1")
        import sqlite3
        with self.assertRaises(sqlite3.DatabaseError):
            self.conn.execute("UPDATE change_tickets SET cost='x' WHERE attempt_id='a1'")

    def test_ticket_is_the_evidence_for_predicting(self):
        """証拠の要件は変更票の有無だけを見る（L1 の EVIDENCE_REQUIREMENTS）。"""
        self.to_revising()
        names = [name for name, _ in attempts.EVIDENCE_REQUIREMENTS[attempts.AttemptState.PREDICTING]]
        self.assertIn("変更票", names)
        self.assertFalse(ticket_mod.has_ticket(self.conn, "a1"))
        ticket_mod.submit_ticket(self.conn, "a1", "s1", GOOD_TICKET, request_id="r1")
        self.assertTrue(ticket_mod.has_ticket(self.conn, "a1"))
        self.assertEqual(ticket_mod.get_ticket(self.conn, "a1")["variant"], GOOD_TICKET["variant"])

    def test_legacy_attempt_with_p2_snapshot_and_no_ticket_needs_no_ticket(self):
        """導入前に P2 を凍結した Attempt（P2 の snapshot があり変更票がない）は、変更票を求められない。"""
        self.to_revising()
        target = attempts.AttemptState.PREDICTING
        self.assertIn("変更票", attempts.missing_evidence(self.conn, "a1", target))
        self.conn.execute("INSERT INTO snapshots(snapshot_id, attempt_id, phase, git_ref) VALUES ('p2x','a1','P2','c')")
        self.assertNotIn("変更票", attempts.missing_evidence(self.conn, "a1", target))

    def test_new_attempt_without_ticket_and_snapshot_still_needs_ticket(self):
        self.to_revising()
        self.assertIn("変更票", attempts.missing_evidence(self.conn, "a2", attempts.AttemptState.PREDICTING))

    def test_decisions_public_validation_names(self):
        from n1.specgate import decisions
        self.assertTrue(decisions.is_empty_value("なし"))
        self.assertEqual(decisions.unknown_requirement_refs("R3 と R99", {"R3"}), ["R99"])
        self.assertEqual(decisions.normalize_text(" ＡＢ "), "ab")
