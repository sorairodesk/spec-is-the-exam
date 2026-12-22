"""学生の画面の文言（L6-U1-student）。鍵はすべて student_ で始める。"""

from __future__ import annotations

EN: dict[str, str] = {
    "student_stack_title_named": "Why {stack}?",
    "student_stack_title_plain": "Why this stack?",
    "student_stack_name_label": "Stack",
    "student_stack_name_placeholder": "e.g. Flask",
    "student_stack_answer_label": "Your reason",
    "student_stack_save": "Save and continue",
    "student_stack_saved": "Saved",
    "student_stack_locked": "Locked. The answer can be edited only before the code is frozen.",
    "student_stack_empty": "No answer yet.",
    "student_stack_too_long": "The answer is too long (up to {limit} characters).",
    "student_stack_required": "Write your reason.",
    "student_rule_before": "Before",
    "student_rule_after": "After",
}
