"""`n1.spec/v1` の解析（interfaces.md §2）。

形の誤り（型の違い、欄の追加、ID の欠落）は InvalidRequest（422）にする。
内容の不足（空の欄・空の表）は誤りにせず、ゲートの規則が missing として示す。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from n1.contracts import SPEC_SCHEMA, InvalidRequest
from n1.core import canonical

FIELD_NAMES = ("purpose", "io", "classes", "acceptance", "tradeoffs")
LIST_KEYS = (
    "out_of_scope", "requirements", "acceptance_criteria", "io_defs",
    "terms", "classes_def", "trace", "tradeoff_items",
)
TOP_KEYS = {"schema", "fields", "revision", *LIST_KEYS}
ID_TABLES = ("requirements", "acceptance_criteria", "io_defs", "terms", "classes_def")


@dataclass(frozen=True)
class SpecDoc:
    """解析済みの仕様。data は欠けたキーを空で埋めた正規化前の辞書。"""

    data: dict
    spec_sha: str
    warnings: tuple = field(default=())

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    @property
    def fields(self) -> dict:
        return self.data["fields"]

    @property
    def requirements(self) -> list:
        return self.data["requirements"]

    @property
    def acceptance_criteria(self) -> list:
        return self.data["acceptance_criteria"]


def _fail(msg: str):
    raise InvalidRequest(msg)


def _str_or_none(value, where):
    if value is not None and not isinstance(value, str):
        _fail(f"{where} は文字列か null")


def parse(spec_json: Any) -> SpecDoc:
    if not isinstance(spec_json, dict):
        _fail("仕様は JSON オブジェクト")
    extra = set(spec_json) - TOP_KEYS
    if extra:
        _fail(f"未知のキー: {sorted(extra)}")
    schema = spec_json.get("schema", SPEC_SCHEMA)
    if schema != SPEC_SCHEMA:
        _fail(f"schema は {SPEC_SCHEMA}")
    try:
        sha = canonical.sha256(spec_json)
    except (TypeError, ValueError) as exc:
        _fail(f"正規 JSON にできない値がある: {exc}")

    fields_in = spec_json.get("fields", {})
    if not isinstance(fields_in, dict):
        _fail("fields はオブジェクト")
    extra = set(fields_in) - set(FIELD_NAMES)
    if extra:
        _fail(f"fields の欄は5つだけ（増やさない）: {sorted(extra)}")
    fields_out = {}
    for name in FIELD_NAMES:
        value = fields_in.get(name, "")
        if value is None:
            value = ""
        if not isinstance(value, str):
            _fail(f"fields.{name} は文字列")
        fields_out[name] = value

    data: dict = {"schema": SPEC_SCHEMA, "fields": fields_out}
    for key in LIST_KEYS:
        value = spec_json.get(key, [])
        if value is None:
            value = []
        if not isinstance(value, list):
            _fail(f"{key} は配列")
        data[key] = value

    for i, item in enumerate(data["out_of_scope"]):
        if not isinstance(item, str):
            _fail(f"out_of_scope[{i}] は文字列")
    for key in ID_TABLES + ("trace", "tradeoff_items"):
        for i, item in enumerate(data[key]):
            if not isinstance(item, dict):
                _fail(f"{key}[{i}] はオブジェクト")
    for key in ID_TABLES:
        for i, item in enumerate(data[key]):
            if not isinstance(item.get("id"), str) or not item["id"]:
                _fail(f"{key}[{i}].id は空でない文字列")

    for r in data["requirements"]:
        _str_or_none(r.get("text", ""), f"requirements[{r['id']}].text")
        r_ops = r.get("ops", [])
        if not isinstance(r_ops, list):
            _fail(f"requirements[{r['id']}].ops は配列")
    for a in data["acceptance_criteria"]:
        where = f"acceptance_criteria[{a['id']}]"
        _str_or_none(a.get("text", ""), where + ".text")
        for k in ("op", "io_ref", "error_tag"):
            _str_or_none(a.get(k), f"{where}.{k}")
        refs = a.get("requirements", [])
        if not isinstance(refs, list) or not all(isinstance(x, str) for x in refs):
            _fail(f"{where}.requirements は文字列の配列")
    for t in data["terms"]:
        aliases = t.get("aliases", [])
        if not isinstance(aliases, list) or not all(isinstance(x, str) for x in aliases):
            _fail(f"terms[{t['id']}].aliases は文字列の配列")
    for i, it in enumerate(data["tradeoff_items"]):
        alts = it.get("alternatives", [])
        if alts is not None and not isinstance(alts, list):
            _fail(f"tradeoff_items[{i}].alternatives は配列")

    revision = spec_json.get("revision", {})
    if revision is None:
        revision = {}
    if not isinstance(revision, dict):
        _fail("revision はオブジェクト")
    _str_or_none(revision.get("parent_spec_sha"), "revision.parent_spec_sha")
    _str_or_none(revision.get("note"), "revision.note")
    data["revision"] = {"parent_spec_sha": revision.get("parent_spec_sha"), "note": revision.get("note") or ""}

    return SpecDoc(data=data, spec_sha=sha)
