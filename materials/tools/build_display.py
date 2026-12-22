#!/usr/bin/env python3
"""教材の英語の表示データ（materials/display/）の検査（interfaces.md §9.11）。

訳は表示だけに使う。原文は変えない。ここでは次を確かめる（Python 標準ライブラリだけ）。
  1. 各項目の asset と pointer が実在し、原文が文字列で、source_sha256（原文の UTF-8 の SHA-256）が一致する。
  2. 原文の ID・数字・日付・コード・比較演算子が訳に残り、訳に原文にない数字や日付が増えていない。
  3. 同じ原文に違う訳がない（ファイルの内と、学生用と職員用の間）。
  4. 学生用に、職員だけの資産・鍵・推奨の印・期待値・影響集合・未出題の口頭の問いの内容が入っていない。
  5. 訳に日本語が残っていない。同じ (asset, pointer) が二重にない。

使い方: python3 materials/tools/build_display.py   （失敗すると終了コード 1）
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

MATERIALS = Path(__file__).resolve().parent.parent
DISPLAY = MATERIALS / "display"
SCHEMA = "n1.display-en/v1"

JA = re.compile(r"[぀-ヿ一-鿿＀-￯]")
IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
DATE_ISO = re.compile(r"\d{4}-\d{2}-\d{2}")
DATE_MD = re.compile(r"\d{1,2}/\d{1,2}")
NUMBER = re.compile(r"\d+")
OPERATOR = re.compile(r"<=|>=|<|>")

# 学生用に入れてはいけない資産（職員だけ・鍵・期待値・採点の内部）。
STAFF_ONLY_PREFIXES = (
    "staff/", "oral/", "expected/", "ledger/", "mutation/templates/", "grading/", "rules/",
    "reference/", "cases/", "generation/", "fixtures/quiz/",
)
# 学生用に入れてはいけない項目名（pointer の途中・末尾にあってはならない）。
FORBIDDEN_POINTER_PARTS = (
    "recommended", "expected", "keys", "accepted", "accepted_examples", "affected_acs", "keep_acs",
    "eligibility", "yes_key", "no_key", "answer_key", "variants", "q1_variants", "q2_variants",
    "anchors", "mock_answer",
)

NUMBER_WORDS = {
    0: ("zero", "no"), 1: ("one", "first", "once", "single"), 2: ("two", "second", "twice", "both"),
    3: ("three", "third"), 4: ("four", "fourth"), 5: ("five", "fifth"), 6: ("six", "sixth"),
    7: ("seven", "seventh"), 8: ("eight",), 9: ("nine",), 10: ("ten",),
}


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def resolve(doc, pointer: str):
    """JSON Pointer（RFC 6901）。見つからなければ KeyError。"""
    if pointer == "":
        return doc
    if not pointer.startswith("/"):
        raise KeyError(pointer)
    cur = doc
    for raw in pointer[1:].split("/"):
        part = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict):
            cur = cur[part]
        elif isinstance(cur, list):
            if not part.isdigit():
                raise KeyError(pointer)
            cur = cur[int(part)]
        else:
            raise KeyError(pointer)
    return cur


def walk_strings(o):
    if isinstance(o, dict):
        for v in o.values():
            yield from walk_strings(v)
    elif isinstance(o, list):
        for v in o:
            yield from walk_strings(v)
    elif isinstance(o, str):
        yield o


def must_keep_idents(s: str) -> set[str]:
    """数字・下線・大文字を含む英字の並び（R3、ZeroPeriod、copy_id、WHEN など）。小文字だけの語は対象にしない。"""
    return {w for w in IDENT.findall(s) if any(c.isdigit() or c == "_" or c.isupper() for c in w)}


def facts(s: str) -> tuple[set[str], set[str], set[str], set[str], set[str]]:
    """(idents, iso dates, m/d dates, plain numbers, operators)。"""
    idents = must_keep_idents(s)
    rest = s
    iso = set(DATE_ISO.findall(rest))
    rest = DATE_ISO.sub(" ", rest)
    md = set(DATE_MD.findall(rest))
    rest = DATE_MD.sub(" ", rest)
    for w in sorted(idents, key=len, reverse=True):
        rest = rest.replace(w, " ")
    nums = set(NUMBER.findall(rest))
    return idents, iso, md, nums, set(OPERATOR.findall(s))


def number_present(n: str, text_nums: set[str], text_lower: str) -> bool:
    if n in text_nums:
        return True
    try:
        words = NUMBER_WORDS.get(int(n), ())
    except ValueError:
        return False
    return any(re.search(r"\b%s\b" % w, text_lower) for w in words)


def check_text_facts(src: str, text: str) -> list[str]:
    problems: list[str] = []
    s_id, s_iso, s_md, s_num, s_op = facts(src)
    t_id, t_iso, t_md, t_num, t_op = facts(text)
    lower = text.lower()
    for w in sorted(s_id - t_id):
        problems.append("ID・コードが訳にない: %s" % w)
    for d in sorted(s_iso - t_iso):
        problems.append("日付が訳にない: %s" % d)
    for d in sorted(s_md - t_md):
        problems.append("日付が訳にない: %s" % d)
    for d in sorted((t_iso - s_iso) | (t_md - s_md)):
        problems.append("原文にない日付が訳にある: %s" % d)
    for n in sorted(s_num):
        if not number_present(n, t_num, lower):
            problems.append("数字が訳にない: %s" % n)
    for n in sorted(t_num - s_num):
        problems.append("原文にない数字が訳にある: %s" % n)
    for o in sorted(s_op - t_op):
        problems.append("比較演算子が訳にない: %s" % o)
    return problems


def load_display(name: str) -> dict:
    return json.loads((DISPLAY / name).read_text(encoding="utf-8"))


def staff_only_sources() -> dict[str, str]:
    """職員だけの資産にある日本語の文字列の SHA-256 → 出どころ。学生用の原文と重なれば、鍵の混入の疑い。"""
    found: dict[str, str] = {}
    for prefix in STAFF_ONLY_PREFIXES:
        base = MATERIALS / prefix.rstrip("/")
        if not base.exists():
            continue
        for path in sorted(base.rglob("*.json")):
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                continue
            rel = path.relative_to(MATERIALS).as_posix()
            for s in walk_strings(doc):
                if JA.search(s):
                    found.setdefault(sha256_text(s), rel)
    return found


def check_file(name: str, audience: str, staff_hashes: dict[str, str]) -> tuple[list[str], dict[str, set[str]], int]:
    errors: list[str] = []
    doc = load_display(name)
    if doc.get("schema") != SCHEMA:
        errors.append("%s: schema が %s でない" % (name, SCHEMA))
    if doc.get("audience") != audience:
        errors.append("%s: audience が %s でない" % (name, audience))
    entries = doc.get("entries")
    if not isinstance(entries, list):
        return errors + ["%s: entries が配列でない" % name], {}, 0
    seen: set[tuple[str, str]] = set()
    by_source: dict[str, set[str]] = {}
    cache: dict[str, object] = {}
    for i, e in enumerate(entries):
        where = "%s[%d]" % (name, i)
        if not isinstance(e, dict) or set(e) != {"asset", "pointer", "source_sha256", "text"}:
            errors.append("%s: 項目が asset・pointer・source_sha256・text の4つでない" % where)
            continue
        asset, pointer, sha, text = e["asset"], e["pointer"], e["source_sha256"], e["text"]
        where = "%s %s%s" % (name, asset, pointer)
        key = (asset, pointer)
        if key in seen:
            errors.append("%s: 同じ asset と pointer が二重にある" % where)
        seen.add(key)
        path = (MATERIALS / asset).resolve()
        if MATERIALS not in path.parents or not path.is_file():
            errors.append("%s: asset が materials/ の下にない、またはファイルがない" % where)
            continue
        if asset not in cache:
            cache[asset] = json.loads(path.read_text(encoding="utf-8"))
        try:
            src = resolve(cache[asset], pointer)
        except (KeyError, IndexError):
            errors.append("%s: pointer が原文にない" % where)
            continue
        if not isinstance(src, str):
            errors.append("%s: pointer の先が文字列でない" % where)
            continue
        if sha256_text(src) != sha:
            errors.append("%s: source_sha256 が原文と一致しない" % where)
        if not isinstance(text, str) or not text.strip():
            errors.append("%s: text が空" % where)
            continue
        if JA.search(text):
            errors.append("%s: 訳に日本語が残っている" % where)
        for p in check_text_facts(src, text):
            errors.append("%s: %s" % (where, p))
        by_source.setdefault(sha, set()).add(text)
        if audience == "student":
            if any(asset.startswith(p) for p in STAFF_ONLY_PREFIXES):
                errors.append("%s: 学生用に職員だけの資産が入っている" % where)
            parts = set(pointer.split("/"))
            bad = parts & set(FORBIDDEN_POINTER_PARTS)
            if bad:
                errors.append("%s: 学生用に入れてはいけない項目 %s" % (where, sorted(bad)))
            if sha in staff_hashes:
                errors.append("%s: 原文が職員だけの資産 %s にもある（鍵の混入の疑い）" % (where, staff_hashes[sha]))
    return errors, by_source, len(entries)


def main() -> int:
    staff_hashes = staff_only_sources()
    errors: list[str] = []
    e1, s1, n1 = check_file("en-student.json", "student", staff_hashes)
    e2, s2, n2 = check_file("en-staff.json", "staff", staff_hashes)
    errors += e1 + e2
    merged: dict[str, set[str]] = {}
    for src in (s1, s2):
        for sha, texts in src.items():
            merged.setdefault(sha, set()).update(texts)
    for sha, texts in sorted(merged.items()):
        if len(texts) > 1:
            errors.append("同じ原文（%s…）に違う訳がある: %s" % (sha[:12], sorted(texts)))
    for msg in errors:
        print("NG  " + msg)
    print("student=%d staff=%d distinct_sources=%d errors=%d" % (n1, n2, len(merged), len(errors)))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
