"""UI から他層（L3・L4）の service を呼ぶための差し込み口。

L3・L4 は Day 2 に並行して作られているため、UI は service を直接 import せず、ここで「接続済みか」を
判定して呼ぶ。未接続の操作は画面に「未接続」と表示し、POST されたら 503 を返す。

関数名と引数は interfaces.md §7 に合わせる。§7 にない関数（下の「提案」）は、UI が要る最小の形で
置いた仮の名前で、アセンブラが interfaces に追記するまで確定ではない。

| 枠 | 関数 | 出典 |
|---|---|---|
| spec.parse | parse(spec_json: dict) -> SpecDoc | §7 L3 |
| spec.run_gate | run_gate(spec: SpecDoc, *, phase, ruleset_version, dictionary_version) -> GateResult | §7 L3 |
| spec.save_spec | save_spec(conn, attempt_id, spec_json, *, actor_id, request_id, expected_revision) | 提案（作業中の仕様の一時保存） |
| spec.freeze | freeze(conn, attempt_id, *, actor_id, request_id, expected_revision, code_files=None, test_files=None, source=None, use_stored_artifact=False) -> Attempt | L3（AUTHORING -> FROZEN）。UI はコードとテストを出したときは code_files・test_files（パス→本文）を渡し、取り込み（intake）を使ったときだけ source を渡す（§9.8）。どの方法も使わない提出は UI が 422 にする。保存済みの生成物を使うのは、別のフォームの use_stored_artifact=1 のときだけで、UI は use_stored_artifact=True を渡す（§9.19） |
| spec.latest_spec | latest_spec(conn, attempt_id) -> dict or None | 提案（編集欄の初期値） |
| spec.generate | generate(conn, attempt_id, *, actor_id, request_id, spec_json=None, expected_revision=None, provider=None) -> GenerationArtifact（meta に artifact_id・phase・spec_sha・request_id・replayed） | L3（M2 の生成ガードと generation_artifacts への記録を含む）。interfaces 未記載 |
| generation.provider | provider.generate(spec_json, *, attempt_id, phase, request_id) -> GenerationArtifact | §7 L3。UI は直接呼ばず、spec.generate に provider= として渡すだけ |
| spec.freeze_p2 | freeze_p2(conn, attempt_id, *, actor_id, request_id, expected_revision, code_files=None, test_files=None, source=None, use_stored_artifact=False) -> Attempt | L3（REVISING -> PREDICTING。出題の準備が保留なら REVISING のまま返す。HTTP 向けの service.freeze_p2 は使わない）。code_files・test_files・source・use_stored_artifact の渡し方は spec.freeze と同じ |
| intake.multipart | multipart(req) -> list[Part]（Part は name・filename・content_type・data: bytes） | §9.8 L1（Request.multipart()） |
| intake.from_entries | from_entries(entries: list[tuple[str, bytes]], *, source=None) -> Submission | §9.8 L3 n1.specgate.intake（フォルダのアップロード） |
| intake.from_zip | from_zip(data: bytes) -> Submission | §9.8 L3 n1.specgate.intake |
| intake.from_github | from_github(url, ref) -> Submission | §9.8 L3 n1.specgate.intake |
| intake.error | IntakeError（例外のクラス。reason を持つ） | §9.8 L3 n1.specgate.intake。UI は 422 にして理由を見せる |
| change.release | release(conn, exam_version_id, actor, *, resolver=None, expected_release_count=None, idempotency=None) -> ChangeRelease | §7・§9.4 L4 |
| change.record_view | record_view(conn, attempt_id) | §7 L4 |
| change.card_for_attempt | card_for_attempt(conn, attempt_id) -> dict or None（card_id・title・variant・invariant・examples・choice_ids・prediction_fixed、確定後だけ options） | L4（PR #6）。interfaces 未記載 |
| change.submit_prediction | submit_prediction(conn, attempt_id, *, change_set, keep_set, reasons, actor_id, request_id, expected_revision, none_change=False, none_keep=False) -> Attempt | L4（PR #6）。interfaces 未記載（CHANGE_OPEN -> REVISING） |
| quiz.student_quiz | student_quiz(conn, attempt_id) -> list[dict]（slot 順に prepare.student_view の形＋quiz_id。出題前は StateConflict） | L4（n1.mutation.answers） |
| quiz.submit_answers | submit_answers(conn, attempt_id, body, *, actor_id, request_id, expected_revision) -> (dict, replayed)（body は {"answers": [{quiz_id, q1, q2, q3, q4}, ...2 件]}） | L4（n1.mutation.answers。PREDICTING -> ORAL_PENDING） |
| grading.oral_card_view | oral_card_view(conn, attempt_id, resolver) -> dict | L5 n1.grading.oral |
| grading.record_oral | record_oral(conn, attempt_id, body, *, examiner_id, request_id, expected_revision, resolver) -> (dict, replayed) | L5 n1.grading.oral |
| grading.record_q4 | record_q4(conn, quiz_id, body, *, scored_by, request_id, expected_revision, machine_scorer) -> (dict, replayed) | L5 n1.grading.quiz |
| grading.default_machine_scorer | default_machine_scorer() -> MachineScorer or None | L5 n1.grading.quiz |
| grading.record_professor_inputs | record_professor_inputs(conn, attempt_id, body, *, actor_id, request_id, expected_revision) -> (dict, replayed) | L5 n1.grading.grade |
| grading.current_grade | current_grade(conn, attempt_id, *, resolver, machine_inputs) -> state | L5 n1.grading.grade |
| grading.grade_view | grade_view(state) -> dict（slots・p1・p2・total・quiz・oral・pending・answer_key_version） | L5 n1.grading.grade |
| grading.final_grade | final_grade(conn, attempt_id) -> dict or None | L5 n1.grading.grade |
| grading.mark_ready | mark_ready(conn, attempt_id, *, actor_id, request_id, expected_revision, resolver, machine_inputs) -> (dict, replayed) | L5 n1.grading.grade |
| grading.finalize | finalize(conn, attempt_id, *, actor_id, request_id, expected_revision, resolver, machine_inputs) -> (dict, replayed) | L5 n1.grading.grade |
| grading.refresh_ready_request | refresh_ready_request(conn, attempt_id, *, actor_id, request_id, expected_revision, resolver, machine_inputs) -> (dict, replayed) | L5 n1.grading.grade（READY だけ。revision は進まない） |
| grading.run_batch | run_batch(conn, exam_version_id, cutoff_jst, *, actor_id, request_id, expected_count) -> (batch_view, existed) | L5 n1.grading.m9 |
| grading.list_batches | list_batches(conn, exam_version_id) -> list[batch_view] | L5 n1.grading.m9 |
| grading.batch_count | batch_count(conn, exam_version_id) -> int | L5 n1.grading.m9（M9 バッチのフォームの revision） |
| grading.classification | classification(conn, attempt_id) -> dict or None（batch_id・category・reason・cutoff_jst・selected） | L5 n1.grading.m9 |
| grading.p1_trace | p1_trace(conn, attempt_id) -> dict（confirmed・required・pending・items） | L3 n1.specgate（成績の P1-TRACE の内訳） |
| grading.cohort_summary | cohort_summary(conn, exam_version_id) -> dict（sources→指標→{n, median}） | L5 n1.grading.m8（interfaces §9.12。一覧の参考集計） |
| grading.record_view・record_reading・reading_state・reading_summary・timing_view | 教授の閲覧・読了・分数と D2 | L5 n1.grading.readings（interfaces §9.16） |
| grading.d3_value | d3_value(maintenance) -> {numerator, denominator} or None | L5 n1.grading.machine（interfaces §9.16） |

| written.submit_answer・latest_answer・record_decision | L5 n1.grading.written（選定理由の答えと、教授の判定） | U2 で追加 |
| claims.run_check・latest_check | L5 n1.grading.claims（AI による主張の確かめ。保存済みの結果の再生） | claim check で追加 |
| review.review_view・record_presentation・load_rubric | L5 n1.grading.review・rubric（教授の 1 人分） | U2 で追加 |
| points.points_view・save_points | L5 n1.grading.points（7 項目の配点） | U2 で追加 |
| slides.slides_info・upload_slides | L3 n1.specgate.slides（発表用スライドの PDF） | U2 で追加 |

written・review・points・slides の 4 枠は、省くと本物のモジュールを拾う（テストが一部の枠だけ差し替えられる）。

自動検出：`n1.specgate`・`n1.generation`・`n1.change`・`n1.mutation`・`n1.grading.{oral,quiz,grade,m9}` の
モジュールがあれば、上の名前の属性を拾う。取り込みは `n1.specgate.intake` の関数と IntakeError を拾い、
`Request` に `multipart` があれば `req.multipart()` をつなぐ。
生成は `n1.specgate.generate` が接続の条件で、provider には `n1.generation.default_provider()` が返すものを
渡す（None なら L3 が既定の provider を使う）。モジュールがなければ未接続。
モジュールの中の import 失敗は隠さない（L1 の load_routers と同じ扱い）。
テストは install(ctx, Services(...)) でスタブを差し込む。
"""

from __future__ import annotations

import importlib
import weakref
from dataclasses import dataclass, field
from typing import Any, Callable

from n1.contracts import N1Error

NOT_CONNECTED = "Not connected"


class NotConnected(N1Error):
    """差し込み口に service がつながっていない（L6 の UI だけが使う）。"""

    status = 503
    code = "not_connected"


@dataclass
class SpecGateSlot:
    parse: Callable[..., Any] | None = None
    run_gate: Callable[..., Any] | None = None
    save_spec: Callable[..., Any] | None = None
    freeze: Callable[..., Any] | None = None
    latest_spec: Callable[..., Any] | None = None
    generate: Callable[..., Any] | None = None
    freeze_p2: Callable[..., Any] | None = None

    @property
    def gate_connected(self) -> bool:
        return self.parse is not None and self.run_gate is not None


@dataclass
class GenerationSlot:
    """L3 の generate に渡す provider（None なら L3 の既定）。接続の判定は spec.generate で行う。"""

    provider: Any | None = None


@dataclass
class ChangeSlot:
    release: Callable[..., Any] | None = None
    record_view: Callable[..., Any] | None = None
    card_for_attempt: Callable[..., Any] | None = None
    submit_prediction: Callable[..., Any] | None = None
    submit_ticket: Callable[..., Any] | None = None
    get_ticket: Callable[..., Any] | None = None


@dataclass
class QuizSlot:
    """学生が変異の 2 問を読み、答える口（L4）。"""

    student_quiz: Callable[..., Any] | None = None
    submit_answers: Callable[..., Any] | None = None


@dataclass
class GradingSlot:
    """口頭・Q4・教授の枠・成績・READY・FINAL（L5）。UI は判定せず、ここに渡すだけ。"""

    oral_card_view: Callable[..., Any] | None = None
    record_oral: Callable[..., Any] | None = None
    record_q4: Callable[..., Any] | None = None
    default_machine_scorer: Callable[..., Any] | None = None
    record_professor_inputs: Callable[..., Any] | None = None
    current_grade: Callable[..., Any] | None = None
    grade_view: Callable[..., Any] | None = None
    final_grade: Callable[..., Any] | None = None
    mark_ready: Callable[..., Any] | None = None
    finalize: Callable[..., Any] | None = None
    refresh_ready_request: Callable[..., Any] | None = None
    run_batch: Callable[..., Any] | None = None
    list_batches: Callable[..., Any] | None = None
    batch_count: Callable[..., Any] | None = None
    classification: Callable[..., Any] | None = None
    p1_trace: Callable[..., Any] | None = None
    cohort_summary: Callable[..., Any] | None = None
    record_view: Callable[..., Any] | None = None
    record_reading: Callable[..., Any] | None = None
    reading_state: Callable[..., Any] | None = None
    reading_summary: Callable[..., Any] | None = None
    timing_view: Callable[..., Any] | None = None
    d3_value: Callable[..., Any] | None = None

    @property
    def view_connected(self) -> bool:
        return self.current_grade is not None and self.grade_view is not None


@dataclass
class IntakeSlot:
    """学生のプロジェクトの取り込み（§9.8）。multipart は L1、ほかは L3 の n1.specgate.intake。"""

    multipart: Callable[..., Any] | None = None
    from_entries: Callable[..., Any] | None = None
    from_zip: Callable[..., Any] | None = None
    from_github: Callable[..., Any] | None = None
    error: type[BaseException] | None = None

    @property
    def upload_connected(self) -> bool:
        """フォルダと ZIP のアップロードを受けられるか（multipart の本文を読めて、取り込みの関数がある）。"""
        return self.multipart is not None and self.from_entries is not None and self.from_zip is not None

    @property
    def github_connected(self) -> bool:
        return self.from_github is not None


def _slot_from(module_name: str, names: tuple[str, ...]) -> dict[str, Any]:
    module = _optional_module(module_name)
    return {name: _callable(module, name) for name in names}


@dataclass
class WrittenSlot:
    """記述の答えと、教授の判定（L5 n1.grading.written）。stack_rationale は選定理由の項目 ID。

    既定では本物のモジュールを拾う（slot を省いた Services でも、画面が今までどおり動くように）。
    """

    submit_answer: Callable[..., Any] | None = None
    latest_answer: Callable[..., Any] | None = None
    record_decision: Callable[..., Any] | None = None
    stack_rationale: str = "stack_rationale"

    @classmethod
    def detect(cls) -> "WrittenSlot":
        module = _optional_module("n1.grading.written")
        item = getattr(module, "STACK_RATIONALE", None) if module is not None else None
        extra = {"stack_rationale": item} if isinstance(item, str) else {}
        return cls(**_slot_from("n1.grading.written", ("submit_answer", "latest_answer", "record_decision")), **extra)


@dataclass
class ClaimsSlot:
    """AI による主張の確かめ（L5 n1.grading.claims）。画面は保存済みの結果の再生だけを扱う。"""

    run_check: Callable[..., Any] | None = None
    latest_check: Callable[..., Any] | None = None
    read_code: Callable[..., Any] | None = None  # 結果の根拠になったコード全体（読むだけ）

    @classmethod
    def detect(cls) -> "ClaimsSlot":
        found = _slot_from("n1.grading.claims", ("run_check", "latest_check", "read_checked_code"))
        return cls(run_check=found["run_check"], latest_check=found["latest_check"],
                   read_code=found["read_checked_code"])


@dataclass
class ReviewSlot:
    """教授の 1 人分の見直し・スライドの判定・rubric の読み込み（L5 n1.grading.review・rubric）。"""

    review_view: Callable[..., Any] | None = None
    record_presentation: Callable[..., Any] | None = None
    load_rubric: Callable[..., Any] | None = None

    @classmethod
    def detect(cls) -> "ReviewSlot":
        values = _slot_from("n1.grading.review", ("review_view", "record_presentation"))
        values["load_rubric"] = _slot_from("n1.grading.rubric", ("load",))["load"]
        return cls(**values)


@dataclass
class PointsSlot:
    """7 項目の配点（L5 n1.grading.points）。"""

    points_view: Callable[..., Any] | None = None
    save_points: Callable[..., Any] | None = None

    @classmethod
    def detect(cls) -> "PointsSlot":
        return cls(**_slot_from("n1.grading.points", ("points_view", "save_points")))


@dataclass
class SlidesSlot:
    """発表用スライドの PDF（L3 n1.specgate.slides）。"""

    slides_info: Callable[..., Any] | None = None
    upload_slides: Callable[..., Any] | None = None

    @classmethod
    def detect(cls) -> "SlidesSlot":
        return cls(**_slot_from("n1.specgate.slides", ("slides_info", "upload_slides")))


SPEC_NAMES = ("parse", "run_gate", "save_spec", "freeze", "latest_spec", "generate", "freeze_p2")
CHANGE_NAMES = ("release", "record_view", "card_for_attempt", "submit_prediction", "submit_ticket", "get_ticket")
QUIZ_NAMES = ("student_quiz", "submit_answers")
GRADING_SOURCES = {
    "n1.grading.oral": ("oral_card_view", "record_oral"),
    "n1.grading.quiz": ("record_q4", "default_machine_scorer"),
    "n1.grading.grade": ("record_professor_inputs", "current_grade", "grade_view", "final_grade", "mark_ready", "finalize",
                         "refresh_ready_request"),
    "n1.grading.m9": ("run_batch", "list_batches", "batch_count", "classification"),
    "n1.specgate": ("p1_trace",),
    "n1.grading.m8": ("cohort_summary",),
    "n1.grading.readings": ("record_view", "record_reading", "reading_state", "reading_summary", "timing_view"),
    "n1.grading.machine": ("d3_value",),
}


@dataclass
class Services:
    spec: SpecGateSlot = field(default_factory=SpecGateSlot)
    generation: GenerationSlot = field(default_factory=GenerationSlot)
    change: ChangeSlot = field(default_factory=ChangeSlot)
    quiz: QuizSlot = field(default_factory=QuizSlot)
    grading: GradingSlot = field(default_factory=GradingSlot)
    intake: IntakeSlot = field(default_factory=IntakeSlot)
    written: WrittenSlot = field(default_factory=WrittenSlot.detect)
    review: ReviewSlot = field(default_factory=ReviewSlot.detect)
    claims: ClaimsSlot = field(default_factory=ClaimsSlot.detect)
    points: PointsSlot = field(default_factory=PointsSlot.detect)
    slides: SlidesSlot = field(default_factory=SlidesSlot.detect)

    @classmethod
    def detect(cls) -> "Services":
        spec_mod = _optional_module("n1.specgate")
        intake_mod = _optional_module("n1.specgate.intake")
        router_mod = _optional_module("n1.api.router")
        gen_mod = _optional_module("n1.generation")
        change_mod = _optional_module("n1.change")
        mutation_mod = _optional_module("n1.mutation")
        provider = None
        factory = getattr(gen_mod, "default_provider", None) if gen_mod else None
        if callable(factory):
            provider = factory()
        grading: dict[str, Any] = {}
        for module_name, names in GRADING_SOURCES.items():
            module = _optional_module(module_name)
            grading.update({name: _callable(module, name) for name in names})
        return cls(
            spec=SpecGateSlot(**{name: _callable(spec_mod, name) for name in SPEC_NAMES}),
            generation=GenerationSlot(provider=provider),
            change=ChangeSlot(**{name: _callable(change_mod, name) for name in CHANGE_NAMES}),
            quiz=QuizSlot(**{name: _callable(mutation_mod, name) for name in QUIZ_NAMES}),
            grading=GradingSlot(**grading),
            intake=_detect_intake(intake_mod, router_mod),
            written=WrittenSlot.detect(),
            review=ReviewSlot.detect(),
            claims=ClaimsSlot.detect(),
            points=PointsSlot.detect(),
            slides=SlidesSlot.detect(),
        )


INTAKE_NAMES = ("from_entries", "from_zip", "from_github")


def _detect_intake(intake_mod, router_mod) -> IntakeSlot:
    request_cls = getattr(router_mod, "Request", None) if router_mod is not None else None
    multipart = None
    if callable(getattr(request_cls, "multipart", None)):
        multipart = lambda req: req.multipart()  # noqa: E731  Request のメソッドをそのまま呼ぶ
    error = getattr(intake_mod, "IntakeError", None) if intake_mod is not None else None
    if not (isinstance(error, type) and issubclass(error, BaseException)):
        error = None
    return IntakeSlot(multipart=multipart, error=error,
                      **{name: _callable(intake_mod, name) for name in INTAKE_NAMES})


def _optional_module(name: str):
    """モジュールがなければ None。親パッケージ（n1.grading など）がないときも None。"""
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        if exc.name is not None and (name == exc.name or name.startswith(exc.name + ".")):
            return None
        raise


def _callable(module, name: str):
    value = getattr(module, name, None) if module is not None else None
    return value if callable(value) else None


def require(func: Callable[..., Any] | None, what: str) -> Callable[..., Any]:
    if func is None:
        raise NotConnected(f"{what}: {NOT_CONNECTED}")
    return func


_REGISTRY: "weakref.WeakKeyDictionary[Any, Services]" = weakref.WeakKeyDictionary()


def install(ctx: Any, services: Services) -> None:
    """アプリ（AppContext）ごとに service を差し込む。テストのスタブ用。"""
    _REGISTRY[ctx] = services


def for_ctx(ctx: Any) -> Services:
    services = _REGISTRY.get(ctx)
    if services is None:
        services = Services.detect()
        _REGISTRY[ctx] = services
    return services


def get(obj: Any, key: str, default: Any = None) -> Any:
    """dict でも dataclass でも同じに読む（L3・L4 の戻り値の型がまだ決まっていないため）。"""
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)
