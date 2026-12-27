"""学生の画面：変更カードの表示と影響予測の提出（L4）。"""

from __future__ import annotations

import dataclasses
from typing import Any

from n1.api.deps import open_db, require_user
from n1.web.render import Raw, join_raw
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.api.ui._detail import stored_rule_texts
from n1.contracts import AttemptState, InvalidRequest, StateConflict
from n1.web import services as svc
from n1.web import views
from n1.web.format import state_label
from n1.web.pages import common_stages
from n1.web.strings import t
from n1.web.views import e

router = Router()

REASON_SLOTS = ("change", "keep")  # 枠全体の理由（L4 の REASON_SLOTS と同じ）


@dataclasses.dataclass(frozen=True)
class PredictionForm:
    """L4 の submit_prediction に渡す引数。「なし」は none_change・none_keep で明示する。"""

    change_set: list[str]
    keep_set: list[str]
    reasons: dict[str, str]
    none_change: bool
    none_keep: bool


def public_card(card: Any) -> tuple[Any, list[str]]:
    """L4 が返したカードから、学生に見せてよい項目だけを残す。"""
    if card is None:
        return None, []
    safe = {k: svc.get(card, k) for k in views.CARD_PUBLIC_KEYS}
    examples = svc.get(card, "examples") or []
    safe["examples"] = ([{k: svc.get(ex, k) for k in views.EXAMPLE_PUBLIC_KEYS} for ex in examples]
                        if isinstance(examples, (list, tuple)) else [])
    for name, keys in (("terms", views.TERM_PUBLIC_KEYS), ("loan_groups", views.LOAN_PUBLIC_KEYS)):
        rows = svc.get(card, name)
        if isinstance(rows, (list, tuple)) and rows:
            safe[name] = [{k: svc.get(row, k) for k in keys} for row in rows]
    # カードの対応案は、変更票の確定後だけ（L4 の card_for_attempt が確定前は入れない。interfaces §9.10）。
    # 画面は L4 が返した options だけを出す。予測の確定だけでは出さない
    safe["prediction_fixed"] = svc.get(card, "prediction_fixed") is True
    options = svc.get(card, "options")
    safe["options"] = ([{k: svc.get(o, k) for k in views.OPTION_PUBLIC_KEYS} for o in options]
                       if isinstance(options, (list, tuple)) else [])
    choice_ids = svc.get(card, "choice_ids") or []
    choices = [str(c) for c in choice_ids] if isinstance(choice_ids, (list, tuple)) else []
    labels = svc.get(card, "choice_labels")
    safe["choice_labels"] = ({c: str(labels[c]) for c in choices if c in labels}
                             if isinstance(labels, dict) else {})
    return safe, choices


def prediction_from_form(form: dict[str, list[str]], choices: list[str]) -> PredictionForm:
    """画面の選択を 2 集合にする。未知の ID・重複は 422（設計 §3.2）。「なし」は明示だけ認める。

    理由は ID ごとの欄と枠全体の欄（change・keep）から集め、1つもなければ 422（L4 と同じ規則）。
    """
    one = common.one
    known = set(choices)
    for key in form:
        if key.startswith("choice_") and key[len("choice_"):] not in known:
            raise InvalidRequest(t("msg_unknown_id", id=key[len("choice_"):]))
    change_set, keep_set, reasons = [], [], {}
    for cid in choices:
        values = form.get(f"choice_{cid}", [])
        if len(values) > 1:
            raise InvalidRequest(t("msg_choice_dup", id=cid))
        value = values[0] if values else "none"
        if value == "change":
            change_set.append(cid)
        elif value == "keep":
            keep_set.append(cid)
        elif value != "none":
            raise InvalidRequest(t("msg_choice_invalid", id=cid))
    for slot in [*choices, *REASON_SLOTS]:
        reason = one(form, f"reason_{slot}")
        if not reason.strip():
            continue
        if len(reason) > views.MAX_REASON_CHARS:
            raise InvalidRequest(t("msg_reason_too_long", slot=slot, limit=views.MAX_REASON_CHARS))
        reasons[slot] = reason.strip()
    flags = {}
    for selected, flag, label in ((change_set, "none_change", t("msg_word_change")),
                                  (keep_set, "none_keep", t("msg_word_keep"))):
        explicit_none = one(form, flag) == "1"
        if not selected and not explicit_none:
            raise InvalidRequest(t("msg_select_or_none", label=label))
        if selected and explicit_none:
            raise InvalidRequest(t("msg_select_and_none", label=label))
        flags[flag] = explicit_none
    if not reasons:
        raise InvalidRequest(t("msg_reason_required"))
    return PredictionForm(change_set, keep_set, reasons, flags["none_change"], flags["none_keep"])


@router.get("/ui/attempts/{attempt_id}/change")
@common.page
def change_view(req: Request) -> Response:
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = common.load_attempt(conn, req, user)
        if att.state not in common.CHANGE_VISIBLE_STATES:
            raise StateConflict(t("msg_card_not_released", state=state_label(att.state.value)))
        change = svc.for_ctx(req.ctx).change
        parts = [common_stages.lead(t("student_rule_lead"))]
        card, choices = None, []
        if change.card_for_attempt is None:
            parts.append(views.card(views.not_connected(t("nc_card_show"))))
        else:
            if is_owner and change.record_view is not None:
                change.record_view(conn, att.attempt_id)  # 初回閲覧の記録（設計 §3.2）
            card, choices = public_card(change.card_for_attempt(conn, att.attempt_id))
            if card is None:
                parts.append(views.card(f"<p>{e(t('change_unreadable'))}</p>"))
        open_now = att.state == AttemptState.CHANGE_OPEN and is_owner
        ticket = (change.get_ticket(conn, att.attempt_id)
                  if change.get_ticket is not None and att.state != AttemptState.CHANGE_OPEN else None)
        attempt = e(att.attempt_id)
        if card:
            parts.append(views.change_card(card))
        # 済んだことと、次にすること（最初の範囲に 1 つだけ置く）
        if open_now:
            nxt = f'<a class="btn btn-advance" href="#prediction">{e(t("student_rule_next_predict"))}</a>'
            strip = f'<p class="stage-next stage-done"><span class="hint">{e(t("student_rule_intro"))}</span>{nxt}</p>'
            parts.insert(1, strip)  # 次へのボタンは、他の段階と同じ「リードの直下の右」に置く
        elif att.state != AttemptState.CHANGE_OPEN:
            done = [views.chip("ok", t("student_rule_done_prediction"))]
            if ticket is not None:
                done.append(views.chip("ok", t("student_rule_done_ticket")))
                nxt = common_stages.next_button(att.attempt_id, att.state.value, views.RULE_STAGE)
            else:
                nxt = (f'<a class="btn btn-advance" href="/ui/attempts/{attempt}/ticket">{e(t("student_rule_next_ticket"))}</a>'
                       if att.state == AttemptState.REVISING and is_owner else "")
            parts.insert(1, f'<p class="stage-next stage-done">{"".join(done)}{nxt}</p>')
        if card:
            parts.append(views.change_examples(card))
        if open_now:
            connected = change.submit_prediction is not None and change.card_for_attempt is not None
            parts.append(views.panel(t("change_prediction_panel"), views.prediction_form(
                att, choices, common.new_request_id(), connected=connected,
                texts=stored_rule_texts(req, conn, att.attempt_id),
                labels=card["choice_labels"] if card else None)))
        if card:
            parts.append(views.change_options(card))
        parts.append(f'<p><a href="/ui/attempts/{attempt}">{e(t("student_back_attempt"))}</a></p>')
        return common.html_response(t("stage_name_4"), join_raw(parts), user=user, stage=views.RULE_STAGE)


@router.post("/ui/attempts/{attempt_id}/prediction")
@common.page
def submit_prediction(req: Request) -> Response:
    form = common.read_form(req)
    request_id, revision = common.mutation(form)
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = common.load_attempt(conn, req, user)
        common.require_owner(is_owner)
        if att.state != AttemptState.CHANGE_OPEN:
            raise StateConflict(t("msg_prediction_state", state=state_label(att.state.value)))
        change = svc.for_ctx(req.ctx).change
        submit = svc.require(change.submit_prediction, t("nc_submit_prediction"))
        card_for = svc.require(change.card_for_attempt, t("nc_card_show"))
        _, choices = public_card(card_for(conn, att.attempt_id))
        pred = prediction_from_form(form, choices)
        submit(conn, att.attempt_id, change_set=pred.change_set, keep_set=pred.keep_set, reasons=pred.reasons,
               none_change=pred.none_change, none_keep=pred.none_keep,
               actor_id=user.user_id, request_id=request_id, expected_revision=revision)
    return Response.redirect(f"/ui/attempts/{att.attempt_id}/ticket")  # 変更票を書いてから 5 Submit again へ進む
