"""L6 再検収の直し（英語の表示の部品、M9 の既定、未判定の理由、Finalize の無効表示、内部名）。"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from unittest import TestCase, mock

from n1.web import display_en
from n1.web.pages import prof_m9

from prof.test_prof_screens import V2Base

REPO = Path(__file__).resolve().parents[3]
SRC_WEB = REPO / "src" / "n1" / "web"
JAPANESE = re.compile(r"[぀-ヿ一-鿿]")


def _visible(html: str) -> str:
    html = re.sub(r"<(script|style)\b.*?</\1>", "", html, flags=re.S)
    return re.sub(r"<[^>]+>", " ", html)


class DisplayLookupTest(TestCase):
    def setUp(self):
        display_en.clear_cache()
        self.addCleanup(display_en.clear_cache)

    def test_real_card_title_is_translated_by_sha_of_original(self):
        title = json.loads((REPO / "materials" / "cards" / "C1.json").read_text(encoding="utf-8"))["title"]
        self.assertEqual(display_en.student_text(title), "Introducing a late fee")
        self.assertEqual(display_en.staff_text(title), "Introducing a late fee")

    def test_mismatch_and_non_strings_fall_back_to_original(self):
        self.assertEqual(display_en.student_text("訳のない文"), "訳のない文")
        self.assertEqual(display_en.staff_text("訳のない文"), "訳のない文")
        self.assertIsNone(display_en.student_text(None))
        self.assertEqual(display_en.student_text(""), "")
        self.assertEqual(display_en.student_text(7), 7)

    def test_missing_files_fall_back_to_original(self):
        with mock.patch.object(display_en, "DISPLAY_DIR", Path("/nonexistent/display")):
            display_en.clear_cache()
            self.assertEqual(display_en.student_text("原文"), "原文")

    def test_student_lookup_never_opens_staff_file_and_staff_uses_it(self):
        sha = hashlib.sha256("職員用".encode("utf-8")).hexdigest()
        opened: list[str] = []

        def fake_load(name):
            opened.append(name)
            return {sha: "Staff only"} if name == display_en.STAFF_FILE else {}

        with mock.patch.object(display_en, "_load", fake_load):
            self.assertEqual(display_en.student_text("職員用"), "職員用")
            self.assertNotIn(display_en.STAFF_FILE, opened)
            self.assertEqual(display_en.staff_text("職員用"), "Staff only")
            self.assertIn(display_en.STAFF_FILE, opened)

    def test_student_screens_do_not_reference_the_staff_entry_point(self):
        names = [p for p in SRC_WEB.rglob("*.py") if p.name.startswith("student_") or p.name.startswith("submit_")]
        names += list((REPO / "src" / "n1" / "api" / "ui").glob("*.py"))
        self.assertTrue(names)
        for path in names:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("staff_text", text, path.name)
            self.assertNotIn("en-staff", text, path.name)

    def test_translation_is_escaped_by_callers(self):
        sha = hashlib.sha256("原文".encode("utf-8")).hexdigest()
        with mock.patch.object(display_en, "_load", lambda name: {sha: "<b>x</b>"}):
            from n1.api.render import escape
            self.assertEqual(str(escape(display_en.student_text("原文"))), "&lt;b&gt;x&lt;/b&gt;")


class CutoffDefaultTest(TestCase):
    def test_first_batch_default_is_not_before_a_just_ready_attempt(self):
        from datetime import datetime, timedelta, timezone
        jst = timezone(timedelta(hours=9))
        now = datetime(2026, 12, 22, 12, 0, 30, 123456, tzinfo=jst)
        ready = datetime(2026, 12, 22, 12, 0, 30, 100000, tzinfo=jst)
        default = datetime.fromisoformat(prof_m9.default_cutoff_jst(now, batch_count=0))
        self.assertGreaterEqual(default, ready)
        self.assertLessEqual(default, now)


class PolishScreensTest(V2Base):
    def test_roster_pending_reason_is_english(self):
        text = _visible(self.get("p1", "/ui/roster").text)
        self.assertNotRegex(text, JAPANESE)

    def test_disabled_finalize_looks_disabled_and_says_why(self):
        page = self.get("p1", "/ui/roster/a1").text
        self.assertRegex(page, r"<button[^>]*disabled>Mark ready")
        self.assertIn('class="hint disabled-reason"', page)
        self.assertIn("Mark ready opens", page)
        self.conn.execute("UPDATE attempts SET state='FROZEN' WHERE attempt_id='a1'")
        self.conn.commit()
        page = self.get("p1", "/ui/roster/a1").text
        self.assertRegex(page, r"<button[^>]*disabled>Finalize")
        self.assertIn("Finalize opens once the grade is ready", page)
        css = (SRC_WEB / "static" / "app.css").read_text(encoding="utf-8")
        self.assertRegex(css, r"\.btn-advance:disabled")

    def test_no_internal_names_in_visible_professor_text(self):
        for path in ("/ui/roster", "/ui/roster/a1", "/ui/schedule", "/ui/points/ev1"):
            text = _visible(self.get("p1", path).text)
            for needle in ("(M9)", "M9 batch", "(M7)", "(M5)", "DRAFT0", "refresh_ready", "P1-JUDGMENT"):
                self.assertNotIn(needle, text, f"{path}: {needle}")
