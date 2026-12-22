"""L4 変異（設計 §5.1）。公開 API は interfaces §7 の L4 と §9.4。

型 QuizPair・FallbackDecision は当面ここで定義する（Day 3 以降に n1.contracts へ移す。L1）。
"""
from .answers import quiz_views, score_machine, student_quiz, submit_answers
from .pair import (FallbackDecision, PreparationPending, QuizPair, QuizProblem, UndecidedPolicy,
                   build_quiz_pair, build_reference_pair, choose_quiz_pair)
from .prepare import assign_slots, prepare_quiz, quiz_effects, slot_order, student_view
from .quiz import project, score_q123
from .template import (MutationTemplate, TemplateInvalid, candidate_order, directory_reader, load_template,
                       manifest_reader, validate_template)
from .transforms import KINDS, TransformError

__all__ = [
    "quiz_views", "score_machine", "student_quiz", "submit_answers",
    "FallbackDecision", "PreparationPending", "QuizPair", "QuizProblem", "UndecidedPolicy",
    "build_quiz_pair", "build_reference_pair", "choose_quiz_pair",
    "assign_slots", "prepare_quiz", "quiz_effects", "slot_order", "student_view",
    "project", "score_q123",
    "MutationTemplate", "TemplateInvalid", "candidate_order", "directory_reader", "load_template",
    "manifest_reader", "validate_template",
    "KINDS", "TransformError",
]
