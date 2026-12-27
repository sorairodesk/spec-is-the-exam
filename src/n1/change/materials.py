"""L4 が使う教材資産（カード・教員台帳・変異テンプレート）の読み込み。

資産は ExamVersion のマニフェストの entry から引き、immutable_ref の実体を読んで
entry の sha256（x_hash_basis に従う）と照合してから使う。照合できなければ使わない。
学生コード（参照実装を含む）は読み込まない。ここで扱うのは JSON の資産だけ。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from n1.contracts import StateConflict
from n1.core import canonical
from n1.core import manifest as manifest_mod

# リポジトリ直下（src/n1/change/materials.py から 3 つ上）
REPO_ROOT = Path(__file__).resolve().parents[3]

Resolver = Callable[[str], Optional[bytes]]

# 自動の採択の列（事前固定順）。C7 は教授が明示して選ぶカードなので、ここには入れない。
CARD_IDS = ("C2", "C1", "C6")
# 授業に選べるカード（card() で読める）
SELECTABLE_CARDS = CARD_IDS + ("C7",)
LEDGER_ITEM = "ledger/teacher-ledger.json"
# カードごとの台帳の追補（元の台帳は書き換えない）。マニフェストにない古い版では使わない。
LEDGER_ADDENDA = {"C7": "ledger/c7.json"}
ADDENDUM_SCHEMA = "n1.ledger-addendum/v1"
TEMPLATE_PREFIX = "mutation/templates/"


def card_item(card: str) -> str:
    return f"cards/{card}.json"


class MaterialsResolver:
    """immutable_ref から実バイトを読む。

    `git:<commit>:materials/X` はその commit の blob を読み（作業ツリーは読まない）、
    `path:materials/X` はリポジトリの作業ツリーのファイルを読む（未承認の版・テスト用）。
    """

    def __init__(self, repo_root: str | Path = REPO_ROOT):
        self.repo_root = Path(repo_root).resolve()
        self._git: dict[str, manifest_mod.GitResolver] = {}

    def __call__(self, ref: str) -> bytes | None:
        parsed = manifest_mod.ref_path(ref)
        if parsed is None:
            return None
        commit, path = parsed
        if commit is not None:
            try:
                resolver = self._git.get(commit) or self._git.setdefault(commit, manifest_mod.GitResolver(self.repo_root, commit))
            except ValueError:
                return None
            return resolver(ref)
        target = (self.repo_root / path).resolve()
        materials = (self.repo_root / "materials").resolve()
        if materials not in target.parents or not target.is_file():
            return None
        return target.read_bytes()


def default_resolver() -> MaterialsResolver:
    return MaterialsResolver(REPO_ROOT)


def find_entry(manifest: Mapping[str, Any], item_id: str) -> Mapping[str, Any]:
    for entry in manifest.get("entries", []) or []:
        if isinstance(entry, Mapping) and entry.get("item_id") == item_id:
            return entry
    raise StateConflict(f"マニフェストに資産がない: {item_id}")


def read_verified(entry: Mapping[str, Any], resolver: Resolver) -> bytes:
    """entry の実体を読み、sha256 を照合する。違えば StateConflict（封印された資産と一致しない）。"""
    item_id = entry.get("item_id")
    basis = entry.get("x_hash_basis", "canonical_json")
    data = resolver(str(entry.get("immutable_ref")))
    if data is None:
        raise StateConflict(f"資産の実体が読めない: {item_id}")
    try:
        actual = manifest_mod.asset_sha256(data, basis)
    except ValueError as exc:
        raise StateConflict(f"資産を検証できない: {item_id}: {exc}") from exc
    if actual != entry.get("sha256"):
        raise StateConflict(f"資産の SHA-256 が封印と一致しない: {item_id}")
    return data


def load_json(manifest: Mapping[str, Any], item_id: str, resolver: Resolver) -> Any:
    data = read_verified(find_entry(manifest, item_id), resolver)
    return json.loads(data.decode("utf-8"))


class ExamMaterials:
    """1 つの ExamVersion の L4 用資産（読み込み時に SHA を照合済み）。"""

    def __init__(self, manifest: Mapping[str, Any], resolver: Resolver | None = None):
        self.manifest = manifest
        self.resolver = resolver or default_resolver()
        self._cache: dict[str, Any] = {}

    def _get(self, item_id: str) -> Any:
        if item_id not in self._cache:
            self._cache[item_id] = load_json(self.manifest, item_id, self.resolver)
        return self._cache[item_id]

    def card(self, card: str) -> dict:
        if card not in SELECTABLE_CARDS:
            raise StateConflict(f"未知のカード: {card}")
        doc = self._get(card_item(card))
        if doc.get("card_id") != card:
            raise StateConflict(f"カード資産の card_id が一致しない: {card}")
        return doc

    def cards(self) -> dict[str, dict]:
        return {c: self.card(c) for c in CARD_IDS}

    def _has(self, item_id: str) -> bool:
        return any(isinstance(e, Mapping) and e.get("item_id") == item_id
                   for e in self.manifest.get("entries", []) or [])

    def _addendum(self, card: str) -> dict | None:
        """カードの台帳の追補。マニフェストになければ None。元の台帳と合わなければ StateConflict。"""
        item_id = LEDGER_ADDENDA.get(card)
        if item_id is None or not self._has(item_id):
            return None
        doc = self._get(item_id)
        base = doc.get("base") or {}
        if (doc.get("ledger_schema") != ADDENDUM_SCHEMA or base.get("path") != LEDGER_ITEM
                or base.get("sha256") != canonical.sha256(self._get(LEDGER_ITEM))):
            raise StateConflict(f"台帳の追補が元の台帳と合わない: {item_id}")
        cards = doc.get("cards")
        if not isinstance(cards, Mapping) or set(cards) != {card} or not doc.get("answer_key_version"):
            raise StateConflict(f"台帳の追補の形が違う: {item_id}")
        return doc

    def ledger(self) -> dict:
        """元の台帳に、追補のカードを重ねたもの。answer_key_version は元の台帳のまま。"""
        ledger = self._get(LEDGER_ITEM)
        added: dict = {}
        for card in LEDGER_ADDENDA:
            doc = self._addendum(card)
            if doc is not None:
                added.update(doc["cards"])
        return {**ledger, "cards": {**ledger.get("cards", {}), **added}} if added else ledger

    def key_version(self, card: str) -> str | None:
        """カードの鍵の版。追補のあるカードは追補の版、ほかは台帳の版。"""
        doc = self._addendum(card)
        return (doc if doc is not None else self._get(LEDGER_ITEM)).get("answer_key_version")

    def templates(self) -> dict[str, dict]:
        """マニフェストにある変異テンプレート（template_id -> 本体）。"""
        out: dict[str, dict] = {}
        for entry in self.manifest.get("entries", []) or []:
            item_id = entry.get("item_id") if isinstance(entry, Mapping) else None
            if isinstance(item_id, str) and item_id.startswith(TEMPLATE_PREFIX) and item_id.endswith(".json"):
                doc = self._get(item_id)
                out[doc["template_id"]] = doc
        return out
