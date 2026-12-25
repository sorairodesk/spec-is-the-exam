"""学生の 8 段階の「終わった段階」を、実際のデータから集める（判定そのものは pages.student_progress）。"""

from __future__ import annotations

from n1.api.router import Request
from n1.api.ui.submit_steps import p1_contract_run, p1_source
from n1.booking import service as booking
from n1.web import services as svc
from n1.web.pages.student_progress import completed_stages, runs_passed
from n1.web.pages.submit_steps import runs_facts


def done_stages(req: Request, conn, att) -> frozenset[int]:
    state = att.state.value
    facts = runs_facts(p1_source(req, conn, att.attempt_id), p1_contract_run(conn, att.attempt_id))
    stack_saved = False
    written = svc.for_ctx(req.ctx).written
    if written.latest_answer is not None:
        stack_saved = written.latest_answer(conn, att.attempt_id, written.stack_rationale) is not None
    booked = booking.current_reservation(conn, att.attempt_id) is not None
    return completed_stages(state, repo_checks_passed=runs_passed(facts) and state != "DRAFT", stack_saved=stack_saved,
                            booked=booked)
