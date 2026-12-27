"""MutationTemplate の読み込みと検証（設計 §5.1）。

テンプレートは L0 の資産で、ここでは書き換えない。台本・期待値・Q3 の選択肢・参照実装を
`read(relpath)`（materials からの相対パス -> バイト列）で読み、テンプレートの中身と食い違いが
ないかを確かめる。参照実装はバイト列として読み、AST にかけるだけで import も exec もしない。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from . import quiz as quiz_mod
from . import transforms as T

SCHEMA = "n1.mutation-template/v1"
ROLES = ("yes", "no", "witness")
PURPOSES = {"yes": "MUT_YES", "no": "MUT_NO", "witness": "MUT_WITNESS"}
SUFFIX = {"yes": "YES", "no": "NO", "witness": "WITNESS"}
FALLBACK_REASONS = ("p2_contract_fail", "ast_unmatched", "witness_fail")
REQUIRED = ("template_schema", "template_id", "ac_id", "card", "target_op", "ast_transform", "position_match",
            "pair_unit", "scripts", "expectations", "q2", "q3", "q4_scale", "priority", "reference_pair")

Reader = Callable[[str], Optional[bytes]]


class TemplateInvalid(ValueError):
    def __init__(self, template_id: str, problems: list[str]):
        super().__init__("%s: %s" % (template_id, "; ".join(problems)))
        self.template_id = template_id
        self.problems = problems


@dataclass(frozen=True)
class CaseAsset:
    role: str                   # yes | no | witness（staff のみ）
    case_id: str
    script: dict                # worker に渡す台本
    original_steps: list        # 元版の期待値（expected の steps）
    mutant_steps: list          # 変異版の期待値（expected の x_mutant_steps）

    def expected(self, version: str) -> dict:
        return {"case_id": self.case_id, "steps": self.original_steps if version == "original" else self.mutant_steps}


@dataclass(frozen=True)
class MutationTemplate:
    template_id: str
    ac_id: str
    card: str | None
    target_op: str
    priority: int
    transform: Any              # transforms._Spec
    cases: Mapping[str, CaseAsset]
    q2: Mapping[str, Any]
    q3: Mapping[str, Any]
    q3_pool: tuple              # ({"id","op","text"}, ...) 表示順
    q4_scale: Mapping[str, Any]
    reference_pair: Mapping[str, Any]
    doc: Mapping[str, Any] = field(compare=False, repr=False)

    @property
    def slot_order(self) -> tuple[str, str] | None:
        """v3 の slot_order.order（order[i] の問題を quiz_slot_{i+1} に置く）。v2 以前は None。"""
        so = self.doc.get("slot_order")
        return tuple(so["order"]) if isinstance(so, Mapping) else None  # type: ignore[return-value]

    def key(self, kind: str) -> dict:
        role = kind.lower()
        return quiz_mod.problem_key(kind, self.q2["%s_key" % role], self.q3["accepted"][role],
                                    {"parts": list(self.q4_scale["parts"][role]),
                                     "keys": dict(self.q4_scale["keys"][role]),
                                     "levels": list(self.q4_scale["levels"])})


# ---------------------------------------------------------------- 読み手

def directory_reader(materials_dir: str | Path) -> Reader:
    """materials ディレクトリから直接読む（テスト・教材の検収用）。"""
    base = Path(materials_dir).resolve()

    def read(rel: str) -> bytes | None:
        target = (base / rel).resolve()
        if base not in target.parents or not target.is_file():
            return None
        return target.read_bytes()
    return read


def manifest_reader(manifest: Mapping[str, Any], resolver: Callable[[str], Optional[bytes]]) -> Reader:
    """封印済みマニフェストから読む。entry の SHA を照合し、合わなければ None ではなく例外にする。

    テンプレートの参照（例 `mutation/q3-pool.v2.json`）は item_id（`mutation/q3-pool.json`）と違う
    ことがあるので、item_id か immutable_ref のパスのどちらかで引く。
    """
    from n1.change.materials import read_verified

    by_key: dict[str, Mapping[str, Any]] = {}
    for entry in manifest.get("entries", []) or []:
        if not isinstance(entry, Mapping):
            continue
        if isinstance(entry.get("item_id"), str):
            by_key.setdefault(entry["item_id"], entry)
        ref = str(entry.get("immutable_ref", ""))
        if "materials/" in ref:
            by_key.setdefault(ref.split("materials/", 1)[1], entry)

    def read(rel: str) -> bytes | None:
        entry = by_key.get(rel)
        if entry is None:
            return None
        return read_verified(entry, resolver)
    return read


def _json(read: Reader, rel: str, problems: list[str]) -> Any:
    data = read(rel)
    if data is None:
        problems.append("資産が読めない: %s" % rel)
        return None
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        problems.append("JSON として読めない: %s: %s" % (rel, exc))
        return None


# ---------------------------------------------------------------- 検証

def _rational_ok(v: Any) -> bool:
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return True
    return isinstance(v, Mapping) and set(v) == {"num", "den"} and isinstance(v["num"], int) \
        and isinstance(v["den"], int) and v["den"] > 0


def validate_template(doc: Mapping[str, Any], read: Reader) -> list[str]:
    """テンプレートを検査し、見つけた問題を文の並びで返す（空なら合格）。"""
    problems: list[str] = []
    try:
        load_template(doc, read)
    except TemplateInvalid as exc:
        problems = exc.problems
    return problems


def load_template(doc: Mapping[str, Any], read: Reader) -> MutationTemplate:
    """テンプレートを検査して読み込む。問題があれば TemplateInvalid。"""
    tid = str(doc.get("template_id", "?"))
    problems: list[str] = []
    missing = [k for k in REQUIRED if k not in doc]
    if missing:
        raise TemplateInvalid(tid, ["欄がない: %s" % ", ".join(missing)])
    if doc["template_schema"] != SCHEMA:
        problems.append("template_schema が %s でない" % SCHEMA)
    if doc.get("visibility") != "staff":
        problems.append("visibility が staff でない")
    if not isinstance(doc["priority"], int) or isinstance(doc["priority"], bool) or doc["priority"] < 1:
        problems.append("priority が正の整数でない")

    # 変換と位置
    tr = doc["ast_transform"]
    spec = None
    try:
        spec = T.compile_transform(tr.get("kind"), tr.get("from", ""), tr.get("to", ""))
    except T.TransformError as exc:
        problems.append("ast_transform: %s" % exc)
    pm = doc["position_match"]
    if spec is not None:
        try:
            anchor = T.compile_transform(tr["kind"], pm.get("anchor", ""), tr["to"])
            if T._dump(anchor.pattern) != T._dump(spec.pattern):
                problems.append("position_match.anchor が ast_transform.from と構造で一致しない")
        except T.TransformError as exc:
            problems.append("position_match.anchor: %s" % exc)
    if pm.get("must_match_exactly_once") is not True:
        problems.append("must_match_exactly_once が true でない")

    pu = doc["pair_unit"]
    if tuple(pu.get("fallback_reasons", ())) != FALLBACK_REASONS:
        problems.append("pair_unit.fallback_reasons が 3 種でない")
    if pu.get("unit") != "pair" or pu.get("fallback_unit") != "pair":
        problems.append("pair_unit がペア単位でない")

    # 台本と期待値
    cases: dict[str, CaseAsset] = {}
    for role in ROLES:
        ref = doc["scripts"].get(role) or {}
        cid = "%s-%s" % (tid, SUFFIX[role])
        if ref.get("case_id") != cid:
            problems.append("scripts.%s.case_id が %s でない" % (role, cid))
        script = _json(read, str(ref.get("script")), problems)
        expected = _json(read, str(ref.get("expected")), problems)
        exp_doc = doc["expectations"].get(role) or {}
        if script is None or expected is None:
            continue
        if script.get("case_id") != cid or expected.get("case_id") != cid:
            problems.append("%s: 台本・期待値の case_id が一致しない" % cid)
        if script.get("purpose") != PURPOSES[role]:
            problems.append("%s: purpose が %s でない" % (cid, PURPOSES[role]))
        if script.get("card") != doc["card"] or script.get("ac_ids") != [doc["ac_id"]]:
            problems.append("%s: 台本の card・ac_ids がテンプレートと違う" % cid)
        if expected.get("steps") != exp_doc.get("original_steps"):
            problems.append("%s: 期待値 steps が expectations.original_steps と違う" % cid)
        if expected.get("x_mutant_steps") != exp_doc.get("mutant_steps"):
            problems.append("%s: 期待値 x_mutant_steps が expectations.mutant_steps と違う" % cid)
        cases[role] = CaseAsset(role, cid, script, expected.get("steps"), expected.get("x_mutant_steps"))
    if len(cases) == 3:
        if cases["yes"].original_steps == cases["yes"].mutant_steps:
            problems.append("YES の元版と変異版の期待値が同じ")
        if cases["no"].original_steps != cases["no"].mutant_steps:
            problems.append("NO の元版と変異版の期待値が違う")
        if cases["witness"].original_steps == cases["witness"].mutant_steps:
            problems.append("witness の元版と変異版の期待値が同じ")

    # Q2・Q3・Q4
    q2 = doc["q2"]
    if len(cases) == 3:
        for role in ("yes", "no"):
            try:
                got = quiz_mod.project(cases[role].mutant_steps, q2["projection"])
            except (quiz_mod.ProjectionError, KeyError) as exc:
                problems.append("q2.projection を %s に適用できない: %s" % (role, exc))
                continue
            if got != q2.get("%s_key" % role):
                problems.append("q2.%s_key が変異版の期待値の射影 %r と違う" % (role, got))
    q3 = doc["q3"]
    pool_doc = _json(read, str(q3.get("pool_ref")), problems)
    pool: tuple = ()
    if pool_doc is not None:
        pool = tuple(pool_doc.get("options") or ())
        ids = [o.get("id") for o in pool]
        for role in ("yes", "no"):
            acc = (q3.get("accepted") or {}).get(role)
            if not acc or any(a not in ids for a in acc):
                problems.append("q3.accepted.%s が選択肢にない ID を含むか空" % role)
    q4 = doc["q4_scale"]
    if not q4.get("levels") or not all(_rational_ok(v) for v in q4["levels"]):
        problems.append("q4_scale.levels が整数か有理数 {num,den} でない")
    for role in ("yes", "no"):
        parts = (q4.get("parts") or {}).get(role) or []
        keys = (q4.get("keys") or {}).get(role) or {}
        if len(parts) != 2 or set(parts) != set(keys):
            problems.append("q4_scale の %s の採点軸が 2 つでないか鍵と合わない" % role)

    # 参照ペアと照合済みの参照実装
    rp = doc["reference_pair"]
    if rp.get("find") != tr.get("from") or rp.get("replace") != tr.get("to"):
        problems.append("reference_pair の find/replace が ast_transform と違う")
    if rp.get("same_ac_pair") is not True:
        problems.append("reference_pair.same_ac_pair が true でない")
    if spec is not None:
        base = read(str(rp.get("base_reference")))
        if base is None:
            problems.append("参照実装が読めない: %s" % rp.get("base_reference"))
        elif hashlib.sha256(base).hexdigest() != rp.get("base_sha256"):
            problems.append("参照実装の sha256 が base_sha256 と違う")
        else:
            try:
                made = T.mutate_files(spec, {"library_submission.py": base})
            except T.TransformError as exc:
                problems.append("参照実装の変異に失敗: %s" % exc)
                made = None
            if made is None:
                problems.append("参照実装で変異位置を一意に特定できない")
            elif hashlib.sha256(made[1]["library_submission.py"]).hexdigest() != rp.get("mutant_sha256"):
                problems.append("参照の変異版の sha256 が mutant_sha256 と違う")
        for ref in pm.get("checked_references") or []:
            data = read(str(ref))
            if data is None:
                problems.append("checked_references が読めない: %s" % ref)
                continue
            n = len(T.locate(spec, {"library_submission.py": data}).matches)
            if n != 1:
                problems.append("checked_references %s で一致が %d か所" % (ref, n))

    # 枠の並び順（v3 から。v2 以前には無く、その場合は出題できない＝prepare.slot_order が UndecidedPolicy）
    if "slot_order" in doc:
        so = doc["slot_order"] if isinstance(doc["slot_order"], Mapping) else {}
        order = so.get("order")
        if not isinstance(order, list) or sorted(order) != ["NO", "YES"]:
            problems.append("slot_order.order が YES と NO の並びでない")
        elif "slots" in so and so["slots"] != {"quiz_slot_%d" % (i + 1): k for i, k in enumerate(order)}:
            problems.append("slot_order.slots が slot_order.order と合わない")

    if problems:
        raise TemplateInvalid(tid, problems)
    return MutationTemplate(
        template_id=tid, ac_id=doc["ac_id"], card=doc["card"], target_op=doc["target_op"],
        priority=doc["priority"], transform=spec, cases=cases, q2=q2, q3=q3, q3_pool=pool,
        q4_scale=q4, reference_pair=rp, doc=doc,
    )


def candidate_order(templates: list[MutationTemplate], card: str) -> list[MutationTemplate]:
    """出題候補（選ばれたカードのテンプレートと共通テンプレート）を事前順に並べる。

    優先順位（priority の小さい順）、同順位は template_id の順。
    """
    picked = [t for t in templates if t.card in (card, None)]
    return sorted(picked, key=lambda t: (t.priority, t.template_id))
