"""資産 SHA 一覧 materials/MANIFEST-ASSETS.json を作る。

sha256 はファイルのバイト列の SHA-256（`sha256sum` で検証できる）。
visibility: public は学生に出してよい資産、staff は期待値・鍵・未公開カード・変異テンプレートなど。
"""

from __future__ import annotations

import hashlib
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
MAT = os.path.dirname(HERE)

PUBLIC_PREFIXES = (
    "library_contract.py", "rules/", "grading/rubric.json", "fixtures/dev/", "cases/p1_contract/", "README.md",
)
EXCLUDE = {"MANIFEST-ASSETS.json", "g1-ledger.md"}


def visibility(rel):
    return "public" if rel.startswith(PUBLIC_PREFIXES) else "staff"


def main():
    entries = []
    for root, dirs, files in os.walk(MAT):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in sorted(files):
            if name in EXCLUDE or name.endswith(".pyc"):
                continue
            full = os.path.join(root, name)
            rel = os.path.relpath(full, MAT).replace(os.sep, "/")
            with open(full, "rb") as f:
                digest = hashlib.sha256(f.read()).hexdigest()
            entries.append({"item_id": rel, "version": "1", "immutable_ref": "path:materials/" + rel,
                            "sha256": digest, "visibility": visibility(rel)})
    entries.sort(key=lambda e: e["item_id"])
    doc = {
        "manifest_schema": "n1.manifest/v1",
        "answer_key_version": "K-2026.12.22-1",
        "entries": entries,
        "rules": {"ruleset_version": "F-2026.12.22-1", "dictionary_version": "D-2026.12.22-1",
                  "m8_format_rule_ids": ["F01", "F02", "F03", "F04", "F05", "F10", "F11", "F12", "F13", "F14"],
                  "m8_threshold_points": 30, "delta_flag_low": -30, "delta_note_high": 20},
        "grading": {"p1": 40, "p2": 60, "rounding": "display_half_up_2"},
        "x_hash_basis": "file-bytes",
        "x_note": "immutable_ref は path 形式。L1 が実装前の固定コミットで git:<commit>:materials/... に置き換える。g1-ledger.md は別担当の資産で含めない。",
    }
    with open(os.path.join(MAT, "MANIFEST-ASSETS.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print("entries=%d public=%d staff=%d" % (len(entries), sum(e["visibility"] == "public" for e in entries),
                                              sum(e["visibility"] == "staff" for e in entries)))


if __name__ == "__main__":
    main()
