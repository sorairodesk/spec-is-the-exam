"""コードの提出と凍結（Part 1・Part 2）。貼り付け、フォルダ・ZIP、GitHub のどれか 1 つ（設計 §9.8）。"""

from __future__ import annotations

import re
from typing import Any

from n1.api.deps import open_db, require_user
from n1.api.router import Request, Response, Router
from n1.api.ui import _common as common
from n1.api.ui import _detail as detail_tools
from n1.contracts import AttemptState, InvalidRequest, StateConflict
from n1.core import attempts
from n1.web import services as svc
from n1.web import views
from n1.web.format import state_label
from n1.web.pages.submit_steps import MAIN_BRANCH
from n1.web.strings import t

router = Router()

SUBMISSION_FILE_FIELDS = ("folder", "zip")
MULTIPART = "multipart/form-data"
TEST_FILE_NAME = re.compile(r"test_[A-Za-z0-9_]{1,59}\.py")

# 提出方法に関わる欄のうち、値が 1 つだけのもの（ファイルの欄 folder・zip は含めない）
SINGLE_VALUE_FIELDS = ("use_stored_artifact", "code", "github_url", "github_ref") + tuple(
    f"test_{kind}_{i}" for i in range(1, views.SUBMISSION_TEST_SLOTS + 1) for kind in ("name", "body"))


STEP_PAGES = {"runs": "runs", "again": "again"}  # 段階の画面から送った提出の戻り先（隠し欄 next）


def step_redirect(form: dict[str, list[str]], attempt_id: str) -> Response | None:
    """隠し欄 next が段階の画面を指していれば、その画面への 303。ほかの値は無視する（URL は組み立てない）。"""
    page = STEP_PAGES.get(common.one(form, "next"))
    return Response.redirect(f"/ui/attempts/{attempt_id}/{page}") if page else None


def submission_body(req: Request, intake: svc.IntakeSlot) -> tuple[dict[str, list[str]], list[Any]]:
    """提出フォームの本文を (form, ファイルの part の一覧) にする。

    multipart/form-data は L1 の multipart で読み、ファイルでない part を form にする。
    urlencoded は今までどおり read_form で読む（ファイルはない）。
    """
    content_type = (req.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if content_type != MULTIPART:
        return common.read_form(req), []
    read = svc.require(intake.multipart, t("nc_multipart"))
    form: dict[str, list[str]] = {}
    uploads: list[Any] = []
    fields = 0
    for part in read(req):
        if svc.get(part, "filename") is not None:
            uploads.append(part)
            continue
        fields += 1
        if fields > common.MAX_FORM_FIELDS:
            raise InvalidRequest(t("msg_form_too_many"))
        try:
            value = bytes(svc.get(part, "data") or b"").decode("utf-8")
        except UnicodeDecodeError as exc:
            raise InvalidRequest(t("msg_form_not_utf8")) from exc
        form.setdefault(str(svc.get(part, "name") or ""), []).append(value)
    return form, uploads


def submission_from_form(form: dict[str, list[str]]) -> tuple[dict | None, dict | None]:
    """提出フォームのコードとテストを (code_files, test_files)（パス→本文）にする。

    どちらも空なら (None, None)（呼び出し側の collect_submission が 422 にする）。片方だけ、名前の形が違う、重複、
    NUL を含む、上限を超える、のどれかなら 422。学生コードは文字列として渡すだけで、読み込みも実行もしない。
    """
    one = common.one
    code = one(form, "code")
    tests: dict[str, str] = {}
    for i in range(1, views.SUBMISSION_TEST_SLOTS + 1):
        name = one(form, f"test_name_{i}").strip()
        body = one(form, f"test_body_{i}")
        if not body.strip():
            continue  # 本文のない欄は使わない（1 つ目の名前は既定で入っている）
        if not name:
            raise InvalidRequest(t("msg_test_name_missing", index=i))
        if not TEST_FILE_NAME.fullmatch(name):
            raise InvalidRequest(t("msg_test_name_form", name=name[:64]))
        if name in tests:
            raise InvalidRequest(t("msg_test_name_dup", name=name))
        tests[name] = body
    if not code.strip():
        if tests:
            raise InvalidRequest(t("msg_code_empty", file=views.SUBMISSION_CODE_FILE))
        return None, None
    if not tests:
        raise InvalidRequest(t("msg_tests_empty"))
    files = {views.SUBMISSION_CODE_FILE: code, **tests}
    total = 0
    for path, text in files.items():
        if "\x00" in text:
            raise InvalidRequest(t("msg_file_nul", path=path))
        size = len(text.encode("utf-8"))
        if size > views.MAX_SUBMISSION_FILE_BYTES:
            raise InvalidRequest(t("msg_file_too_big", path=path, size=size, limit=views.MAX_SUBMISSION_FILE_BYTES))
        total += size
    if total > views.MAX_SUBMISSION_TOTAL_BYTES:
        raise InvalidRequest(t("msg_total_too_big", size=total, limit=views.MAX_SUBMISSION_TOTAL_BYTES))
    return {views.SUBMISSION_CODE_FILE: code}, tests


def collect_submission(form: dict[str, list[str]], uploads: list[Any],
                       intake: svc.IntakeSlot) -> tuple[dict[str, Any], Any]:
    """凍結に渡す引数（code_files・test_files・source、または use_stored_artifact）と、取り込みの結果
    （intake を使ったときだけ）を返す。

    単一値の欄が 2 回以上届いたら、空や同じ値でも 422（判定は先頭の値しか見ないので、後ろの値を黙って捨てない）。
    使った方法が 2 つ以上でも 1 つもなくても 422（interfaces §9.19）。保存済みの生成物を使うのは、
    別のフォームの use_stored_artifact=1 だけで、ほかの方法とは併用できない。
    取り込みの拒否（IntakeError）は 422 にし、理由をそのまま見せる。学生コードは読み込みも実行もしない。
    """
    one = common.one
    for name in SINGLE_VALUE_FIELDS:
        if len(form.get(name, [])) > 1:
            raise InvalidRequest(t("msg_field_repeated", name=name))
    stored_values = form.get("use_stored_artifact", [])
    if stored_values and stored_values[0] not in ("", "1"):
        raise InvalidRequest(t("msg_stored_artifact_bad"))
    stored = stored_values == ["1"]
    chosen: dict[str, list[Any]] = {name: [] for name in SUBMISSION_FILE_FIELDS}
    for part in uploads:
        name = svc.get(part, "name")
        if name not in chosen:
            raise InvalidRequest(t("msg_unexpected_file_field", name=str(name)[:32]))
        if svc.get(part, "filename"):  # ファイルを選ばない欄も、空の filename の part として届く
            chosen[name].append(part)
    github_url = one(form, "github_url").strip()
    github_ref = one(form, "github_ref").strip()
    pasted = bool(one(form, "code").strip()) or any(
        one(form, f"test_body_{i}").strip() for i in range(1, views.SUBMISSION_TEST_SLOTS + 1))
    # 欄の既定値（main）だけでは GitHub を選んだことにしない。何も出さないフォームや ZIP・フォルダと一緒に届くため
    github_chosen = bool(github_url or (github_ref and github_ref != MAIN_BRANCH))
    used = [name for name, flag in (("paste", pasted), ("folder", bool(chosen["folder"])),
                                    ("zip", bool(chosen["zip"])), ("github", github_chosen))
            if flag]
    if len(used) > 1:
        labels = " / ".join(t(f"msg_method_{name}") for name in used)
        raise InvalidRequest(t("msg_one_method_only", methods=labels))
    if stored:
        if used:
            raise InvalidRequest(t("msg_stored_artifact_alone"))
        return {"use_stored_artifact": True}, None
    if not used:
        raise InvalidRequest(t("msg_no_method"))
    if used == ["paste"]:
        code_files, test_files = submission_from_form(form)
        return {"code_files": code_files, "test_files": test_files}, None

    method = used[0]
    try:
        if method == "folder":
            read = svc.require(intake.from_entries, t("nc_import_folder"))
            entries = [(str(svc.get(p, "filename")), bytes(svc.get(p, "data") or b"")) for p in chosen["folder"]]
            submission = read(entries, source={"kind": "folder"})
        elif method == "zip":
            if len(chosen["zip"]) > 1:
                raise InvalidRequest(t("msg_one_zip_only"))
            read = svc.require(intake.from_zip, t("nc_import_zip"))
            submission = read(bytes(svc.get(chosen["zip"][0], "data") or b""))
        else:
            if not github_url:
                raise InvalidRequest(t("msg_github_url_missing"))
            if not github_ref:
                raise InvalidRequest(t("msg_github_ref_missing"))
            read = svc.require(intake.from_github, t("nc_import_github"))
            submission = read(github_url, github_ref)
    except (intake.error or ()) as exc:  # 未検出なら何も捕まえない
        raise InvalidRequest(str(getattr(exc, "reason", None) or exc)) from exc
    files = {"code_files": svc.get(submission, "code_files"), "test_files": svc.get(submission, "test_files")}
    source = svc.get(submission, "source")
    if source is not None:
        files["source"] = source
    return files, submission


@router.post("/ui/attempts/{attempt_id}/freeze")
@common.page
def freeze(req: Request) -> Response:
    services = svc.for_ctx(req.ctx)
    form, uploads = submission_body(req, services.intake)
    request_id, revision = common.mutation(form)
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = common.load_attempt(conn, req, user)
        common.require_owner(is_owner)
        if att.state != AttemptState.AUTHORING:
            raise StateConflict(t("msg_freeze_state", state=state_label(att.state.value)))
        do_freeze = svc.require(services.spec.freeze, t("nc_freeze_p1"))
        files, submission = collect_submission(form, uploads, services.intake)
        do_freeze(conn, att.attempt_id, actor_id=user.user_id, request_id=request_id, expected_revision=revision,
                  **files)
        step = step_redirect(form, att.attempt_id)
        if step is not None:
            return step
        if submission is not None:
            current = attempts.get_attempt(conn, att.attempt_id)
            return detail_tools.detail(req, conn, user, current, is_owner=True, is_prof=False,
                                       intake=("Part 1", submission))
    return Response.redirect(f"/ui/attempts/{att.attempt_id}")


@router.post("/ui/attempts/{attempt_id}/freeze_p2")
@common.page
def freeze_p2(req: Request) -> Response:
    services = svc.for_ctx(req.ctx)
    form, uploads = submission_body(req, services.intake)
    request_id, revision = common.mutation(form)
    with open_db(req) as conn:
        user = require_user(req, conn)
        att, is_owner, _ = common.load_attempt(conn, req, user)
        common.require_owner(is_owner)
        if att.state != AttemptState.REVISING:
            raise StateConflict(t("msg_freeze_p2_state", state=state_label(att.state.value)))
        do_freeze = svc.require(services.spec.freeze_p2, t("nc_freeze_p2"))
        files, submission = collect_submission(form, uploads, services.intake)
        after = do_freeze(conn, att.attempt_id, actor_id=user.user_id, request_id=request_id,
                          expected_revision=revision, **files)
        # L3 は出題の準備が保留になると、P2 を凍結したまま REVISING の Attempt を返す
        state_after = svc.get(after, "state")
        pending = state_after is not None and AttemptState(state_after) == AttemptState.REVISING
        step = step_redirect(form, att.attempt_id)
        if step is not None and not pending:  # 準備が保留なら、段階の画面（P2 凍結後は再提出欄が閉じる）ではなく保留の表示を出す
            return step
        if pending or submission is not None:
            current = attempts.get_attempt(conn, att.attempt_id)
            return detail_tools.detail(req, conn, user, current, is_owner=True, is_prof=False,
                                       notice=detail_tools.quiz_pending_notice() if pending else None,
                                       intake=("Part 2", submission) if submission is not None else None)
    return Response.redirect(f"/ui/attempts/{att.attempt_id}")
