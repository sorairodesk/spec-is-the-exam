"""教授の画面の AI 主張の確かめ（保存済みの結果の再生）。偽の結果と偽の service だけを使い、AI は呼ばない。"""

from __future__ import annotations

import copy
import re
from types import SimpleNamespace

from n1.grading import review as review_mod
from n1.web import services as svc
from n1.web.pages import prof_review as page

from l6_helpers import hidden_value
from prof.test_prof_screens import L5, V2Base

SHA = "c" * 64
EVIL = '<script>alert("x")</script><img src=x onerror=1>&"\''


def _claim(verdict, **extra):
    base = {"claim": "Uses SQLite for storage", "answer_quote": "we use SQLite", "verdict": verdict, "model_verdict": verdict,
            "downgrade_reasons": [], "reason": "The code opens a sqlite3 connection.",
            "evidence": [{"file": "code/library_submission.py", "line": 12, "quote": "    conn = sqlite3.connect(path)"}],
            "dropped_evidence": 0}
    base.update(extra)
    return base


def make_check(claims=None, **extra):
    check = {"schema": "n1.claim-check/v1", "attempt_id": "a1", "item_id": "stack_rationale", "outcome": "ok", "reason": None,
             "mode": "replay", "model": "claude-test-1", "generated_at_utc": "2026-12-25T04:00:00Z",
             "checked_at": "2026-12-25T05:00:00Z", "snapshot_id": "s", "code_sha": "d" * 64, "answer_sha256": "e" * 64,
             "input_sha256": "f" * 64,
             "claims": claims if claims is not None else [
                 _claim("supported"),
                 _claim("contradicted", claim="Uses Postgres", reason="No Postgres import exists."),
                 _claim("unverifiable", claim="Scales to a million users", evidence=[], reason="Nothing to check."),
                 _claim("unverifiable", claim="Handles errors", model_verdict="supported", downgrade_reasons=["evidence_not_found"],
                        reason="MODEL REASON MUST NOT SHOW", evidence=[], dropped_evidence=1)],
             "result_sha256": SHA}
    check.update(extra)
    return check


class FakeClaims:
    def __init__(self):
        self.calls = []

    def run_check(self, conn, attempt_id, item_id, body, **kw):
        self.calls.append((attempt_id, item_id, body, kw))
        return {}, False


class ClaimsViewBase(V2Base):
    check = None
    mode = "replay"

    def setUp(self):
        super().setUp()
        real = review_mod.review_view
        outer = self

        def fake_view(conn, attempt_id, **kw):
            view = real(conn, attempt_id, **kw)
            view = copy.deepcopy(view)
            if outer.mode is None:
                view.pop("claim_check_mode", None)  # 古い review_view の形（キーなし）を作る
            else:
                view["claim_check_mode"] = outer.mode
            for item in view["items"]:
                if outer.check is not None and item["item_id"] == "stack_rationale":
                    item["claim_check"] = outer.check
            return view

        self.fake = FakeClaims()
        self.decisions = []
        services = svc.Services.detect()
        services.review.review_view = fake_view
        services.claims = svc.ClaimsSlot(run_check=self.fake.run_check)
        real_decide = services.written.record_decision

        def decide(conn, attempt_id, item_id, body, **kw):
            self.decisions.append(dict(body))
            return real_decide(conn, attempt_id, item_id, {"choice": body["choice"]}, **kw)

        services.written.record_decision = decide
        svc.install(self.app.ctx, services)

    def item_html(self, item="stack_rationale"):
        text = self.get("p1", "/ui/roster/a1").text
        start = text.index(f'class="claim-check" data-item="{item}"')
        return text[start:text.index("prof-decide", start)]


class ClaimsRenderTest(ClaimsViewBase):
    check = make_check()

    def test_each_claim_shows_text_verdict_reason_and_evidence(self):
        html = self.item_html()
        self.assertEqual(len(re.findall(r'class="claim claim-', html)), 4)
        for cls in ("claim-supported", "claim-contradicted", "claim-unverifiable"):
            self.assertIn(cls, html)
        for text in ("Supported", "Contradicted", "Unverifiable", "claim-text", "claim-reason", "claim-evidence",
                     "code/library_submission.py:12", "sqlite3.connect(path)", "Uses Postgres",
                     "Student wrote: <q>we use SQLite</q>"):
            self.assertIn(text, html)
        self.assertIn("claude-test-1", html)
        self.assertIn("2026-12-25T04:00:00Z", html)

    def test_replay_is_stated_honestly(self):
        html = self.item_html()
        self.assertIn("claim-replayed", html)
        self.assertIn("Saved result, replayed. The AI is not running now.", html)
        self.assertNotIn("claim-live", html)
        self.assertIn("The AI does not score. You decide.", html)

    def test_downgraded_claim_hides_model_reason(self):
        html = self.item_html()
        self.assertIn("claim-downgraded", html)
        self.assertIn("The cited evidence could not be confirmed, so this is shown as Unverifiable.", html)
        self.assertNotIn("MODEL REASON MUST NOT SHOW", html)

    def test_blank_quote_shows_no_quote_line(self):
        self.assertNotIn("claim-quote", page._claim_html(_claim("unverifiable", answer_quote="")))

    def test_decision_buttons_do_not_start_chosen_and_carry_check_sha(self):
        text = self.get("p1", "/ui/roster/a1").text
        item = text[text.index('data-item="stack_rationale"'):]
        item = item[:item.index("Design intent")]
        self.assertNotIn("is-chosen", item)
        self.assertNotIn("✓", item)
        self.assertEqual(item.count(f'name="claim_check_sha256" value="{SHA}"'), 3)

    def test_run_button_posts_with_form_and_calls_run_check(self):
        text = self.get("p1", "/ui/roster/a1").text
        self.assertIn('action="/ui/roster/a1/claim-check/stack_rationale"', text)
        self.assertIn("claim-check-run", text)
        self.assertIn("Check claims against the code", text)
        r = self.post("/ui/roster/a1/claim-check/stack_rationale", {})
        self.assertEqual(r.status, 303, r.text)
        attempt_id, item_id, body, kw = self.fake.calls[0]
        self.assertEqual((attempt_id, item_id, body), ("a1", "stack_rationale", {}))
        self.assertEqual(kw["actor_id"], "p1")
        self.assertEqual(kw["mode"], "replay")  # Config.claim_checks の既定値
        self.assertIsNone(kw["checker"])

    def test_decide_passes_sha_only_when_present(self):
        self.assertEqual(self.post("/ui/roster/a1/decision/stack_rationale", {"choice": "right", "claim_check_sha256": SHA}).status, 303)
        self.assertEqual(self.post("/ui/roster/a1/decision/stack_rationale", {"choice": "partly"}).status, 303)
        self.assertEqual(self.decisions, [{"choice": "right", "claim_check_sha256": SHA}, {"choice": "partly"}])

    def test_student_cannot_run_check(self):
        self.assertEqual(self.post("/ui/roster/a1/claim-check/stack_rationale", {}, user_id="s1").status, 403)
        self.assertEqual(self.fake.calls, [])


class ClaimsEscapeTest(ClaimsViewBase):
    check = make_check([_claim("supported", claim=EVIL, reason=EVIL, answer_quote=EVIL,
                               evidence=[{"file": EVIL, "line": EVIL, "quote": EVIL}])],
                       model=EVIL, generated_at_utc=EVIL)

    def test_untrusted_strings_are_escaped(self):
        html = self.item_html()
        self.assertNotIn("<script", html)
        self.assertNotIn("<img", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn('onerror=1>', html)

    def test_unknown_verdict_does_not_become_a_class(self):
        out = page._claim_html({"claim": "x", "verdict": 'supported" onclick="x', "evidence": "bad"})
        self.assertIn("claim-unverifiable", out)
        self.assertNotIn("onclick", out)


class ClaimsStatesTest(ClaimsViewBase):
    def render(self, check, mode="replay"):
        type(self).check, type(self).mode = check, mode
        try:
            return self.item_html()
        finally:
            type(self).check, type(self).mode = None, "replay"

    def test_not_checked_yet(self):
        html = self.render(None)
        self.assertIn("claim-none", html)
        self.assertIn("Not checked yet.", html)
        self.assertIn("claim-check-run", html)
        self.assertNotIn("claim-replayed", html)

    def test_unavailable_still_lets_professor_grade_without_sha(self):
        html = self.render(make_check([], outcome="unavailable", reason="no_saved_result", model=None, generated_at_utc=None))
        self.assertIn("No AI check available. You can still grade this answer.", html)
        self.assertNotIn("claim_check_sha256", html)
        self.assertIn("Right", self.get("p1", "/ui/roster/a1").text)
        self.assertEqual(self.post("/ui/roster/a1/decision/stack_rationale", {"choice": "wrong"}).status, 303)

    def test_ok_without_claims(self):
        self.assertIn("No checkable claims were found.", self.render(make_check([])))

    def test_mode_off_has_no_run_button(self):
        self.assertNotIn("claim-check-run", self.render(None, mode="off"))

    def test_review_without_claim_keys_does_not_fail(self):
        html = self.render(None, mode=None)
        self.assertNotIn("claim-check-run", html)
        self.assertIn("claim-none", html)

    def test_live_result_is_labeled_live(self):
        html = self.render(make_check(mode="live"))
        self.assertIn("claim-live", html)
        self.assertNotIn("claim-replayed", html)

    def test_run_button_disabled_outside_decide_states(self):
        att = SimpleNamespace(attempt_id="a1", revision=3, state=SimpleNamespace(value="AUTHORING"))
        html = page.claim_check_block(att, "stack_rationale", None, "r1", mode="replay", has_answer=True)
        self.assertRegex(html, r'claim-check-run"\s+disabled')

    def test_no_run_button_without_answer(self):
        att = SimpleNamespace(attempt_id="a1", revision=3, state=SimpleNamespace(value="FROZEN"))
        html = page.claim_check_block(att, "design_intent", None, "r1", mode="replay", has_answer=False)
        self.assertNotIn("claim-check-run", html)
