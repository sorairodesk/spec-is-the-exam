"""学生の画面の見える文字に、内部名と日本語の教材文が出ないこと。"""

from __future__ import annotations

import itertools
import re

from n1.web.format import STATE_ORDER

from l6_helpers import UiTest

JAPANESE = re.compile(r"[぀-ヿ一-鿿]")
INTERNAL = (
    "(M9)", "M9 batch", "(M8)", "M8", "(M7)", "(M5)", "(L3)", "(L4)", "(L5)",
    "DRAFT0", "refresh_ready", "P1-TRACE", "P1-JUDGMENT", "P1-CONTRACT",
    "P2-PREDICT", "P2-MUTATION", "ORAL_PENDING", "FROZEN", "READY",
)
STEPS = ("", "/stack", "/change", "/ticket", "/again", "/quick", "/booking", "/day", "/submit", "/runs")


def _visible(html: str) -> str:
    html = re.sub(r"<(script|style)\b.*?</\1>", "", html, flags=re.S)
    return re.sub(r"<[^>]+>", " ", html)


class StudentVisibleTextTest(UiTest):
    def test_no_internal_names_and_no_japanese_course_text(self):
        client = self.login("student")
        aid = self.student_attempt(client)
        conn = self.app.ctx.connect()
        self.addCleanup(conn.close)
        for state, step in itertools.product(STATE_ORDER, STEPS):
            conn.execute("UPDATE attempts SET state=? WHERE attempt_id=?", (state, aid))
            conn.commit()
            path = f"/ui/attempts/{aid}{step}"  # state: {state}
            resp = client.get(path)
            self.assertLess(resp.status, 500, path)
            text = _visible(resp.text)
            for needle in INTERNAL:
                self.assertNotIn(needle, text, f"{state} {path}: {needle}")
            self.assertIsNone(JAPANESE.search(text), f"{state} {path}: {JAPANESE.search(text)}")
