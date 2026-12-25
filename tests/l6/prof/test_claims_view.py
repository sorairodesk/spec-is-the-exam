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
    base = {"claim": "Uses SQLite for storage", "answer_quote": "I chose Flask", "verdict": verdict, "model_verdict": verdict,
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
                     "Student wrote: <q>I chose Flask</q>"):
            self.assertIn(text, html)
        self.assertIn("claude-test-1", html)
        self.assertIn("2026-12-25 13:00 JST", html)

    def test_who_did_what_is_named(self):
        html = self.item_html()
        self.assertIn("AI verdict: Supported", html)
        self.assertNotIn("claim-found", html)   # コードを読めない形では、行の確認はしていないので出さない

    def test_replay_is_stated_honestly(self):
        html = self.item_html()
        self.assertIn("claim-replayed", html)
        self.assertIn("Saved result, replayed. The AI is not running now.", html)
        self.assertNotIn("claim-live", html)
        self.assertIn("AI gives each verdict. The program checks that the quoted lines exist in the code. You decide the points.", html)

    def test_downgraded_claim_hides_model_reason(self):
        html = self.item_html()
        self.assertIn("claim-downgraded", html)
        self.assertIn("Quoted lines not found in the code (checked by program), so the AI verdict is shown as Unverifiable.", html)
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
        # 第2回レビュー：押せないボタンは出さない（押せない「Check claims」を残さない）
        self.assertNotIn("claim-check-run", html)

    def test_no_run_button_without_answer(self):
        att = SimpleNamespace(attempt_id="a1", revision=3, state=SimpleNamespace(value="FROZEN"))
        html = page.claim_check_block(att, "design_intent", None, "r1", mode="replay", has_answer=False)
        self.assertNotIn("claim-check-run", html)


def _code(extra_lines=None):
    """12 行目に、偽の結果の根拠（conn = sqlite3.connect(path)）がある小さなコード。"""
    lines = [f"# line {n}" for n in range(1, 31)]
    lines[11] = "    conn = sqlite3.connect(path)"
    lines[19] = "    other = 1  # " + (extra_lines or "plain")
    return {"code/library_submission.py": "\n".join(lines) + "\n"}


class InlineReviewTest(ClaimsViewBase):
    """コードが読めるとき、根拠の行に印とコメントがつく。"""

    check = make_check()
    code = None

    def setUp(self):
        super().setUp()
        current = svc.for_ctx(self.app.ctx)
        current.claims = svc.ClaimsSlot(run_check=self.fake.run_check, read_code=lambda *a, **k: self.code)

    def page_html(self):
        return self.get("p1", "/ui/roster/a1").text

    def test_program_check_line_only_where_lines_were_found(self):
        self.code = _code()
        html = self.page_html()
        self.assertIn("Quoted lines found in the code (checked by program)", html)
        self.assertIn("AI verdict: Contradicted", html)
        self.assertEqual(html.count("claim-found"), html.count("Quoted lines found in the code (checked by program)"))

    def test_decision_bar_is_not_pinned_over_the_claims(self):
        """採点の欄を画面の下へ貼り付けない。貼ると、スクロールの途中で主張の文字に重なる。"""
        from pathlib import Path
        css = (Path(page.__file__).parents[1] / "static/parts/prof.css").read_text()
        rule = css[css.index(".prof-decide-bar.is-sticky {"):].split("}")[0]
        self.assertNotIn("sticky", rule.split("{", 1)[1])
        self.assertNotIn("bottom:", rule)
        self.assertIn("position: static", rule)

    def test_marks_and_comments_on_evidence_lines(self):
        self.code = _code()
        self.check = make_check(claims=[
            _claim("supported"),
            _claim("contradicted", claim="Uses Postgres", reason="No Postgres import exists.",
                   evidence=[{"file": "code/library_submission.py", "line": 20, "quote": "    other = 1  # plain"}]),
            _claim("unverifiable", claim="Scales to a million users", evidence=[], reason="Nothing to check."),
            _claim("unverifiable", claim="Handles errors", evidence=[], reason="Nothing to check.")])
        html = self.page_html()
        self.assertIn("code/library_submission.py", html)
        self.assertIn("mark-ok", html)
        self.assertIn("mark-bad", html)
        self.assertIn('class="review-comment', html)
        self.assertIn("Uses SQLite for storage", html)
        self.assertIn("Uses Postgres", html)
        self.assertIn("1 supported", html)
        self.assertIn("1 contradicted", html)
        self.assertIn("2 unverifiable", html)

    def test_a_line_with_different_verdicts_is_neutral_and_keeps_both(self):
        self.code = _code()
        html = self.page_html()  # 既定の偽の結果は、支持と反証が同じ 12 行目を指す
        self.assertIn("mark-mix", html)
        self.assertNotIn("mark-ok", html)  # 反証のある行を、支持だけの色で見せない
        self.assertIn("Contradicted", html)
        self.assertIn("Supported", html)

    def test_a_line_with_only_a_contradiction_is_red(self):
        self.code = _code()
        self.check = make_check(claims=[_claim("contradicted", evidence=[
            {"file": "code/library_submission.py", "line": 20, "quote": "    other = 1  # plain"}])])
        self.assertIn("mark-bad", self.page_html())

    def test_claim_without_evidence_goes_to_its_own_box(self):
        self.code = _code()
        html = self.page_html()
        self.assertIn("claim-no-evidence", html)
        self.assertIn("No evidence in the code", html)
        self.assertIn("Scales to a million users", html)

    def test_several_evidence_lines_link_to_each_other(self):
        self.code = _code()
        two = make_check(claims=[_claim("supported", evidence=[
            {"file": "code/library_submission.py", "line": 12, "quote": "    conn = sqlite3.connect(path)"},
            {"file": "code/library_submission.py", "line": 20, "quote": "    other = 1  # plain"}])])
        self.check = two
        html = self.page_html()
        self.assertIn("Also cited", html)
        self.assertIn("Next evidence", html)
        self.assertRegex(html, r'href="#[^"]*-c\d+-e1"')

    def test_count_chips_link_and_contradicted_list_sits_under_them(self):
        self.code = _code()
        self.check = make_check(claims=[
            _claim("supported"),
            _claim("contradicted", claim="Uses Postgres", reason="No Postgres import exists.",
                   evidence=[{"file": "code/library_submission.py", "line": 20, "quote": "    other = 1  # plain"}])])
        html = self.page_html()
        self.assertRegex(html, r'<a class="claim-count-link" href="#cc-[^"]*-c\d+-e1">')
        self.assertIn("Contradicted by the code", html)
        # レビュー 1 回目：食い違いの箱が件数の札より先。1 主張 1 行と「View evidence」のリンク
        self.assertLess(html.index("Contradicted by the code"), html.index("1 contradicted"))
        self.assertLess(html.index("1 contradicted"), html.index('class="review-comment'))
        self.assertRegex(html, r'<a class="claim-bad-refs" href="#cc-[^"]*-c\d+-e1">View evidence</a>')

    def test_supported_comment_is_one_line_and_text_is_not_repeated(self):
        self.code = _code()
        self.check = make_check(claims=[_claim("supported", claim="Uses sqlite3 directly.", reason="Uses sqlite3 directly.",
            evidence=[{"file": "code/library_submission.py", "line": 12, "quote": "    conn = sqlite3.connect(path)"}])])
        html = self.page_html()
        self.assertIn('<details class="claim-one"', html)
        self.assertEqual(html.count("Uses sqlite3 directly."), 1)

    def test_replay_notice_is_visible_and_model_and_time_are_inside_the_fold(self):
        self.code = _code()
        self.check = make_check(claims=[_claim("supported")])
        html = self.page_html()
        notice = html[html.index('<details class="claim-replayed">'):]
        notice = notice[:notice.index("</details>")]
        self.assertIn("Saved result, replayed. The AI is not running now.", notice.split("</summary>")[0])
        self.assertIn("JST", notice.split("</summary>")[1])

    def test_decision_bar_names_the_scored_item_and_points_match_the_grading(self):
        self.code = _code()
        self.check = make_check(claims=[_claim("supported")])
        html = self.page_html()
        self.assertIn("Your score: Why this stack", html)
        self.assertIn("Right (10 pts)", html)
        self.assertIn("Partly (5 pts)", html)
        self.assertIn("Wrong (0 pts)", html)

    def test_later_evidence_is_a_thin_band_and_same_file_refs_are_short(self):
        self.code = _code()
        self.check = make_check(claims=[_claim("supported", evidence=[
            {"file": "code/library_submission.py", "line": 12, "quote": "    conn = sqlite3.connect(path)"},
            {"file": "code/library_submission.py", "line": 20, "quote": "    other = 1  # plain"}])])
        html = self.page_html()
        self.assertIn('class="claim-more"', html)
        self.assertIn("Evidence 2 of 2", html)
        self.assertIn("line 20", html)
        self.assertNotIn("Also cited: code/library_submission.py", html)

    def test_header_shows_a_state_chip_without_the_long_intro_sentence(self):
        html = self.page_html()
        # 第2回レビュー：最初の画面を低くするため、説明の段落は出さない
        self.assertNotIn("The AI checks each claim against the code. You decide the score.", html)
        self.assertNotIn("State: ", html)
        self.assertRegex(html, r'class="prof-toprow"><span class="chip [^"]*">')

    def test_code_that_does_not_match_falls_back_to_quotes(self):
        self.code = {"code/library_submission.py": "nothing here\n"}
        html = self.page_html()
        self.assertEqual(len(re.findall(r'class="claim claim-', html)), 2)  # 根拠のある 2 件は引用だけで出す
        self.assertIn("Student wrote:", html)
        self.assertNotIn("code-file", html)

    def test_unreadable_code_does_not_crash(self):
        def boom(*a, **k):
            raise RuntimeError("no snapshot")
        svc.for_ctx(self.app.ctx).claims.read_code = boom
        html = self.page_html()
        self.assertEqual(len(re.findall(r'class="claim claim-', html)), 4)

    def test_script_in_code_is_escaped(self):
        self.code = _code(EVIL)
        html = self.page_html()
        self.assertNotIn("<script>alert", html)
        self.assertNotIn("onerror=1>", html)


class QuoteNotInAnswerTest(ClaimsViewBase):
    check = make_check(claims=[_claim("supported", answer_quote="words the student never wrote", evidence=[])])

    def test_quote_missing_from_the_answer_is_not_shown(self):
        html = self.item_html()
        self.assertNotIn("Student wrote:", html)
        self.assertNotIn("words the student never wrote", html)


class DowngradeNoteTest(ClaimsViewBase):
    def test_quote_too_short_has_its_own_note(self):
        html = page._claim_html(_claim("unverifiable", downgrade_reasons=["answer_quote_not_found"], evidence=[]))
        self.assertIn("claim-downgraded", html)
        self.assertNotIn("cited evidence could not be confirmed", html)
        both = page._claim_html(_claim("unverifiable", downgrade_reasons=["answer_quote_not_found", "evidence_not_found"],
                                       evidence=[]))
        self.assertIn("Quoted lines and the student", both)


class ProgramUnverifiableLabelTest(ClaimsViewBase):
    """プログラムが Unverifiable に置き換えた主張は、札を AI の判定とは言わない。ほかの札は変えない。"""

    SET = "Unverifiable (set by program)"

    def test_downgraded_claim_label_in_the_quote_only_form(self):
        html = page._claim_html(_claim("unverifiable", model_verdict="supported",
                                       downgrade_reasons=["evidence_not_found"], evidence=[]))
        self.assertIn(self.SET, html)
        self.assertNotIn("AI verdict: Unverifiable", html)

    def test_downgraded_claim_label_in_the_no_evidence_list_and_on_code_lines(self):
        down = _claim("unverifiable", model_verdict="supported", downgrade_reasons=["evidence_not_found"], evidence=[])
        html = page.claim_review([down], {}, "I chose Flask", "x")
        self.assertIn(self.SET, html)
        self.assertNotIn("AI verdict: Unverifiable", html)
        files = {"code/library_submission.py": "\n" * 11 + "    conn = sqlite3.connect(path)\n"}
        placed = _claim("unverifiable", model_verdict="supported", downgrade_reasons=["answer_quote_not_found"])
        html = page.claim_review([placed], files, "I chose Flask", "x")
        self.assertIn(self.SET, html)
        self.assertNotIn("AI verdict: Unverifiable", html)

    def test_other_labels_keep_their_text(self):
        self.assertEqual(page._verdict_label("unverifiable"), "AI verdict: Unverifiable")
        self.assertEqual(page._verdict_label("supported"), "AI verdict: Supported")
        plain = page._claim_html(_claim("unverifiable", downgrade_reasons=[], evidence=[]))
        self.assertIn("AI verdict: Unverifiable", plain)
        self.assertNotIn(self.SET, plain)
