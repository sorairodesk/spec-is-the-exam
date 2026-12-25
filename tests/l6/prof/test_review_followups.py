"""画面の改修の独立レビュー（12/25）の指摘の回帰テスト。直す前は落ちる。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path
from types import SimpleNamespace

from n1.web.pages import prof_review as page
from n1.web.pages import prof_roster, student_quick, student_ticket, submit_steps

PARTS = Path(prof_roster.__file__).resolve().parents[1] / "static" / "parts"
ROW = {"attempt_id": "a1", "name": "Student One", "before": None, "after": None, "total": None, "flagged": True,
       "state": "READY", "no": 1}


def _att(state):
    return SimpleNamespace(attempt_id="a1", revision=2, state=SimpleNamespace(value=state))


class RowLinkOnPhoneTest(unittest.TestCase):
    """行のリンクは、狭い幅で隠すセルの中に置かない（置くとスマホで学生を開けない）。"""

    def test_link_is_in_a_cell_that_is_never_hidden(self):
        source = Path(prof_roster.__file__).read_text(encoding="utf-8")
        cell = re.search(r'\("(\w+)", f\'<a class="row-anchor"', source).group(1)
        css = (PARTS / "prof_list.css").read_text(encoding="utf-8")
        hidden = set()
        for selectors in re.findall(r"([^{}]+)\{[^{}]*display:\s*none", css):
            hidden |= set(re.findall(r"td\.c-(\w+)", selectors))
        self.assertIn("no", hidden)
        self.assertNotIn(cell, hidden)


class FinalFlagTest(unittest.TestCase):
    """確定した行は、赤い確認待ちではなく、灰色の印の記録にする。確定前の表示は変えない。"""

    def table(self, **extra):
        return str(prof_roster.roster_table([{**ROW, **extra}], sort="no", descending=False, exam=None))

    def test_before_final_keeps_the_red_mark_and_count(self):
        for state in ("ORAL_PENDING", "READY"):
            text = self.table(state=state)
            self.assertIn("Check needed", text)
            self.assertIn("row-link flagged", text)
            self.assertNotIn("flag-record", text)
            self.assertIn('class="stat-alert">1<', prof_roster.summary_stats([{**ROW, "state": state}]))

    def test_final_shows_the_record_and_leaves_the_count(self):
        text = self.table(state="FINAL")
        self.assertNotIn("Check needed", text)
        self.assertNotIn("row-link flagged", text)
        self.assertRegex(text, r'class="flag-record"[^>]*>Flagged<')
        self.assertIn('class="stat-calm">0<', prof_roster.summary_stats([{**ROW, "state": "FINAL"}]))

    def test_final_without_a_flag_has_no_mark(self):
        self.assertNotIn("Flagged", self.table(state="FINAL", flagged=False))


class DroppedEvidenceTest(unittest.TestCase):
    """外した根拠があることは、コードつきの表示でも、たたんだ Supported でも見える。"""

    def claim(self, **extra):
        base = {"claim": "Uses SQLite", "verdict": "supported", "reason": "It opens a connection.", "downgrade_reasons": [],
                "dropped_evidence": 2}
        base.update(extra)
        return base

    def test_note_is_in_the_shared_texts(self):
        self.assertIn("2 quoted line(s) not found in the code (checked by program) were removed.", "".join(page._claim_texts(self.claim(), None)))

    def test_folded_supported_line_says_so_in_the_summary(self):
        html = str(page._supported_line(self.claim(), 1, "", "x"))
        self.assertIn("2 quoted line(s) not found (checked by program)", html.split("</summary>")[0])

    def test_nothing_when_none_dropped_or_downgraded(self):
        for c in (self.claim(dropped_evidence=0), self.claim(dropped_evidence=True),
                  self.claim(downgrade_reasons=["evidence_not_found"])):
            self.assertNotIn("claim-dropped", "".join(page._claim_texts(c, None)))
            self.assertNotIn("claim-one-dropped", str(page._supported_line(c, 1, "", "x")))


class TodoOralLinkTest(unittest.TestCase):
    def test_no_link_to_a_section_that_is_not_drawn(self):
        key = next(m for m in ("oral q1", "oral", "口頭 q1", "口頭") if page.section_of(m) == "oral")
        self.assertIn('href="#sec-oral"', page.todo_block({"missing": [key]}))
        html = page.todo_block({"missing": [key]}, oral_shown=False)
        self.assertNotIn("#sec-oral", html)
        self.assertIn("todo-link", html)


class NextStepLeadTest(unittest.TestCase):
    """次の段階へ進んだあとは「Next」と案内しない。"""

    def test_quick_check(self):
        self.assertIn("Next is the oral check", str(student_quick.quick_done("a1", "ORAL_PENDING")))
        for state in ("READY", "FINAL"):
            self.assertNotIn("Next is", str(student_quick.quick_done("a1", state)))

    def test_ticket(self):
        ticket = {"variant": "A", "invariant": "B", "affected": ["x.py"], "options": [{"title": "t", "cost": "c"}],
                  "recommendation": 1, "reason": "r", "cost": "c"}
        text = "Next, submit your revised"
        self.assertIn(text, str(student_ticket.ticket_page(_att("REVISING"), "r", connected=True, ticket=ticket)))
        for state in ("PREDICTING", "ORAL_PENDING", "FINAL"):
            self.assertNotIn(text, str(student_ticket.ticket_page(_att(state), "r", connected=True, ticket=ticket)))

    def test_runs(self):
        facts = {"branch": "not_checked", "branch_detail": "", "contract": "not_checked", "contract_detail": "", "commit": None}
        text = "Next, the professor releases"
        self.assertIn(text, str(submit_steps.runs_page(_att("FROZEN"), facts)))
        self.assertNotIn(text, str(submit_steps.runs_page(_att("REVISING"), facts)))


if __name__ == "__main__":
    unittest.main()
