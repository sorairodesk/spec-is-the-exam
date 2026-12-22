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
    "student_stack_locked": "Locked. The answer can be edited only before the code is submitted, so write it in step 1 first.",
    "student_stack_empty": "No answer yet.",
    "student_stack_too_long": "The answer is too long (up to {limit} characters).",
    "student_stack_required": "Write your reason.",
    "student_rule_before": "Before",
    "student_rule_after": "After",
    "student_quick_title": "Quick check",
    "student_quick_counter": "Question {n} of {total}",
    "student_quick_steps": "Input",
    "student_quick_call": "Call",
    "student_quick_args": "Arguments",
    "student_quick_name": "Name",
    "student_quick_next": "Next",
    "student_quick_submit": "Submit answers",
    "student_quick_not_ready": "Not ready",
    "student_quick_done": "Submitted.",
    "student_quick_bad_step": "Unknown question.",
}
