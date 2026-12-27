"""L4 変更：変更カードの公開（FROZEN→CHANGE_OPEN）と影響予測・M5（CHANGE_OPEN→REVISING）。

設計 v1.2.1 §2.2・§3.2・§5、interfaces.md §7・§8・§9。

他層（L6 の UI など）が使う公開の名前：
- release(conn, exam_version_id, actor) -> ChangeRelease
- record_view(conn, attempt_id) -> str（初回閲覧の時刻）
- card_for_attempt(conn, attempt_id) -> dict | None（学生向けのカードと choice_ids）
- submit_prediction(conn, attempt_id, *, change_set, keep_set, reasons, actor_id, request_id,
  expected_revision, none_change=False, none_keep=False) -> Attempt
- score_prediction(...) -> (Fraction, Fraction)、require_prediction_fixed(conn, attempt_id)

モジュール名 release は関数 release と衝突するので、公開の処理は publication に置く。
"""

from n1.change.prediction import (
    card_for_attempt,
    is_prediction_fixed,
    require_prediction_fixed,
    score_prediction,
    submit_prediction,
)
from n1.change.publication import ChangeRelease, record_view, release
from n1.change.ticket import get_ticket, has_ticket, submit_ticket

__all__ = [
    "ChangeRelease",
    "card_for_attempt",
    "get_ticket",
    "has_ticket",
    "submit_ticket",
    "is_prediction_fixed",
    "record_view",
    "release",
    "require_prediction_fixed",
    "score_prediction",
    "submit_prediction",
]
