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
| spec.freeze | freeze(conn, attempt_id, *, actor_id, request_id, expected_revision) -> Attempt | 提案（AUTHORING -> FROZEN） |
| spec.latest_spec | latest_spec(conn, attempt_id) -> dict or None | 提案（編集欄の初期値） |
| spec.generate | generate(conn, attempt_id, *, actor_id, request_id, spec_json=None, expected_revision=None, provider=None) -> GenerationArtifact（meta に artifact_id・phase・spec_sha・request_id・replayed） | L3（M2 の生成ガードと generation_artifacts への記録を含む）。interfaces 未記載 |
| generation.provider | provider.generate(spec_json, *, attempt_id, phase, request_id) -> GenerationArtifact | §7 L3。UI は直接呼ばず、spec.generate に provider= として渡すだけ |
| change.release | release(conn, exam_version_id, actor) -> ChangeRelease | §7 L4 |
| change.record_view | record_view(conn, attempt_id) | §7 L4 |
| change.card_for_attempt | card_for_attempt(conn, attempt_id) -> dict or None（card_id・title・variant・invariant・examples・choice_ids・prediction_fixed、確定後だけ options） | L4（PR #6）。interfaces 未記載 |
| change.submit_prediction | submit_prediction(conn, attempt_id, *, change_set, keep_set, reasons, actor_id, request_id, expected_revision, none_change=False, none_keep=False) -> Attempt | L4（PR #6）。interfaces 未記載（CHANGE_OPEN -> REVISING） |

自動検出：`n1.specgate`・`n1.generation`・`n1.change` のモジュールがあれば、上の名前の属性を拾う。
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

NOT_CONNECTED = "未接続"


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


@dataclass
class Services:
    spec: SpecGateSlot = field(default_factory=SpecGateSlot)
    generation: GenerationSlot = field(default_factory=GenerationSlot)
    change: ChangeSlot = field(default_factory=ChangeSlot)

    @classmethod
    def detect(cls) -> "Services":
        spec_mod = _optional_module("n1.specgate")
        gen_mod = _optional_module("n1.generation")
        change_mod = _optional_module("n1.change")
        provider = None
        factory = getattr(gen_mod, "default_provider", None) if gen_mod else None
        if callable(factory):
            provider = factory()
        return cls(
            spec=SpecGateSlot(**{name: _callable(spec_mod, name) for name in ("parse", "run_gate", "save_spec", "freeze", "latest_spec", "generate")}),
            generation=GenerationSlot(provider=provider),
            change=ChangeSlot(**{name: _callable(change_mod, name) for name in ("release", "record_view", "card_for_attempt", "submit_prediction")}),
        )


def _optional_module(name: str):
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        if exc.name == name:
            return None
        raise


def _callable(module, name: str):
    value = getattr(module, name, None) if module is not None else None
    return value if callable(value) else None


def require(func: Callable[..., Any] | None, what: str) -> Callable[..., Any]:
    if func is None:
        raise NotConnected(f"{what}は{NOT_CONNECTED}")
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
