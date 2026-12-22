"""資産 SHA 一覧 materials/MANIFEST-ASSETS.json を作る（manifest v2、鍵の版 K-2026.12.22-2）。

ハッシュの方式は interfaces §9.2 に従い、各項目の x_hash_basis に書く。
  canonical_json  .json の資産。正準 JSON（tools/canonical.py）にしたものの SHA-256。
                  浮動小数点数があれば canonical が ValueError を出して止まる。
  file_bytes      .json でない資産（.py・.md など）。ファイルのバイト列の SHA-256（sha256sum で検証できる）。

entries には各資産の現行の版だけを載せる。訂正版で置き換えた旧版は x_superseded に、
ファイルのバイト列の SHA で記録する（旧版の JSON は浮動小数点数を含むことがあるため）。
旧版のファイルは消さずに残す（固定 commit dd250d7 の再現と監査のため）。

visibility と x_visibility は同じ値で、public は学生に出してよい資産、staff は教員だけの資産。
"""

from __future__ import annotations

import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MAT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import canonical  # noqa: E402

KEY_VERSION = "K-2026.12.22-2"
PUBLIC_PREFIXES = ("public/", "rules/", "fixtures/dev/", "cases/p1_contract/")
EXCLUDE = {"MANIFEST-ASSETS.json", "g1-ledger.md"}
# 名前の規則（X.v2.json が X.json を置き換える）に当てはまらない置き換え
REPLACED_BY = {
    "library_contract.py": ["public/library_contract.py"],
    "grading/rubric.json": ["public/rubric.json", "staff/rubric-internal.json"],
}


def visibility(rel):
    return "public" if rel.startswith(PUBLIC_PREFIXES) else "staff"


def file_sha(full):
    with open(full, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def asset_sha(full, rel):
    if rel.endswith(".json"):
        with open(full, encoding="utf-8") as f:
            return canonical.sha256(json.load(f)), "canonical_json"
    return file_sha(full), "file_bytes"


def list_files():
    out = []
    for root, dirs, files in os.walk(MAT):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in sorted(files):
            if name in EXCLUDE or name.endswith(".pyc"):
                continue
            out.append(os.path.relpath(os.path.join(root, name), MAT).replace(os.sep, "/"))
    return sorted(out)


def v1_name(rel):
    return rel[:-len(".v2.json")] + ".json" if rel.endswith(".v2.json") else None


def main():
    files = list_files()
    present = set(files)
    superseded_by = {}
    for rel in files:
        old = v1_name(rel)
        if old:
            assert old in present, rel
            superseded_by.setdefault(old, []).append(rel)
    for old, news in REPLACED_BY.items():
        assert old in present and all(n in present for n in news), old
        superseded_by.setdefault(old, []).extend(news)
    entries, superseded = [], []
    for rel in files:
        full = os.path.join(MAT, rel)
        if rel in superseded_by:
            superseded.append({"path": rel, "sha256": file_sha(full), "x_hash_basis": "file_bytes",
                               "visibility": "staff", "x_visibility": "staff", "superseded_by": superseded_by[rel],
                               "immutable_ref": "path:materials/" + rel})
            continue
        sha, basis = asset_sha(full, rel)
        old = v1_name(rel)
        vis = visibility(rel)
        e = {"item_id": old or rel, "version": "2" if old else "1", "path": rel, "immutable_ref": "path:materials/" + rel,
             "sha256": sha, "x_hash_basis": basis, "visibility": vis, "x_visibility": vis}
        olds = [o for o, news in superseded_by.items() if rel in news]
        if olds:
            e["version"] = "2"
            e["x_supersedes"] = olds
        entries.append(e)
    # 公開側に staff の資産を参照する文字列がないこと
    for e in entries:
        if e["visibility"] == "public" and e["path"].startswith("public/"):
            with open(os.path.join(MAT, e["path"]), encoding="utf-8") as f:
                text = f.read()
            for word in ("staff/", "teacher-ledger", "expected/", "mutation/templates", "YES", "quiz_yes", "quiz_no"):
                assert word not in text, (e["path"], word)
    # G2 の索引（最新版）の各 sha がマニフェストと一致すること
    by_path = {e["path"]: e for e in entries}
    with open(os.path.join(MAT, "expected", "g2", "index.v2.json"), encoding="utf-8") as f:
        g2 = json.load(f)
    assert len(g2["cases"]) == 57
    for c in g2["cases"]:
        m = by_path[c["path"]]
        assert m["x_hash_basis"] == "canonical_json" and m["sha256"] == c["sha256"], c["case_id"]
    doc = {
        "manifest_schema": "n1.manifest/v2",
        "manifest_version": "2",
        "answer_key_version": KEY_VERSION,
        "entries": entries,
        "x_superseded": superseded,
        "rules": {"ruleset_version": "F-2026.12.22-1", "dictionary_version": "D-2026.12.22-1",
                  "m8_format_rule_ids": ["F01", "F02", "F03", "F04", "F05", "F10", "F11", "F12", "F13", "F14"],
                  "m8_threshold_points": 30, "delta_flag_low": -30, "delta_note_high": 20},
        "grading": {"p1": 40, "p2": 60, "rounding": "display_half_up_2"},
        "x_hash_basis": "per_entry",
        "x_note": ("各項目の x_hash_basis が方式を示す（canonical_json／file_bytes、interfaces §9.2）。"
                   "entries は現行の版だけ。旧版は x_superseded にバイト列の SHA で残す。"
                   "immutable_ref は path 形式。L1 が実装前の固定コミットで git:<commit>:materials/... に置き換える。"
                   "g1-ledger.md は別担当の資産で含めない。前版の manifest は commit dd250d7 にある。"),
    }
    canonical.dumps(doc)
    with open(os.path.join(MAT, "MANIFEST-ASSETS.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print("entries=%d public=%d staff=%d superseded=%d g2_checked=%d" % (
        len(entries), sum(e["visibility"] == "public" for e in entries),
        sum(e["visibility"] == "staff" for e in entries), len(superseded), len(g2["cases"])))


if __name__ == "__main__":
    main()
