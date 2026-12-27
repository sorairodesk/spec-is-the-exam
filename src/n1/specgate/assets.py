"""L0 の判定資産（materials/rules/*.json）を読み、判定に使う値を取り出す。

判定パラメータ（EARS の正規表現、合致率、ID の形、辞書語、指示語、形式率の分母）は
資産の文字列から取り出し、コードに複製しない。資産の形が想定と違うときは
AssetError で止める（黙って既定値に落とさない）。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

DEFAULT_RULES_DIR = Path(__file__).resolve().parents[3] / "materials" / "rules"


class AssetError(RuntimeError):
    """資産ファイルの形が判定の前提と合わない。"""


@dataclass(frozen=True)
class Assets:
    ruleset_version: str
    dictionary_version: str
    rules: dict            # rule_id -> ruleset.json の規則（name・check・各状態の説明）
    rule_order: tuple      # ruleset.json に書かれた順の rule_id
    ears_patterns: tuple   # F02 の正規表現（コンパイル済み）
    ears_min_rate: Fraction  # F02 の合格に要る合致率
    id_pattern: re.Pattern   # F10 の ID 形式（語の途中を除く境界つき）
    normalization_form: str  # 辞書の normalization の先頭（NFKC）
    entries: tuple         # 辞書語
    deictic: dict          # {"ja": [...], "en": [...]}
    format_rate_rule_ids: tuple  # 形式率の分母に入る規則


def _load_json(path: Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _ears_patterns(check: str) -> tuple:
    # 「^ で始まり、空白や全角括弧の前で終わる」部分を正規表現として取り出す。
    found = re.findall(r"\^[^\s（]+", check)
    if len(found) < 1:
        raise AssetError("F02 の check に EARS の正規表現が見つからない")
    return tuple(re.compile(p) for p in found)


def _ratio(text: str) -> Fraction:
    m = re.search(r"(\d+)\s*/\s*(\d+)", text)
    if not m:
        raise AssetError("F02 の pass に合致率（a/b）が見つからない")
    return Fraction(int(m.group(1)), int(m.group(2)))


def _id_pattern(check: str) -> re.Pattern:
    m = re.search(r"\([A-Z|]+\)-\[[^\]]+\]\+", check)
    if not m:
        raise AssetError("F10 の check に ID 形式が見つからない")
    # 語の途中（英数字の直後）から始まるものは ID とみなさない。
    return re.compile(r"(?<![A-Za-z0-9])" + m.group())


def load(rules_dir: Path | str | None = None) -> Assets:
    base = Path(rules_dir) if rules_dir is not None else DEFAULT_RULES_DIR
    ruleset = _load_json(base / "ruleset.json")
    dictionary = _load_json(base / "ambiguity-dict.json")
    m8 = _load_json(base / "m8-rules.json")

    rules = {r["id"]: r for r in ruleset["rules"]}
    order = tuple(r["id"] for r in ruleset["rules"])
    for rid in ("F02", "F10"):
        if rid not in rules:
            raise AssetError(f"ruleset.json に {rid} がない")
    if m8.get("ruleset_version") != ruleset["ruleset_version"]:
        raise AssetError("m8-rules.json の ruleset_version が ruleset.json と違う")

    form = str(dictionary.get("normalization", "")).split(",")[0].strip()
    if form not in ("NFC", "NFD", "NFKC", "NFKD"):
        raise AssetError(f"辞書の normalization が読めない: {form!r}")
    deictic = dictionary.get("deictic") or {}

    return Assets(
        ruleset_version=ruleset["ruleset_version"],
        dictionary_version=dictionary["dictionary_version"],
        rules=rules,
        rule_order=order,
        ears_patterns=_ears_patterns(rules["F02"]["check"]),
        ears_min_rate=_ratio(rules["F02"]["pass"]),
        id_pattern=_id_pattern(rules["F10"]["check"]),
        normalization_form=form,
        entries=tuple(dictionary["entries"]),
        deictic={"ja": list(deictic.get("ja", [])), "en": list(deictic.get("en", []))},
        format_rate_rule_ids=tuple(m8["p2_3_resolution"]["denominator_rule_ids"]),
    )


_cache: dict = {}


def default() -> Assets:
    """既定の置き場所の資産を一度だけ読む。"""
    if "assets" not in _cache:
        _cache["assets"] = load()
    return _cache["assets"]
