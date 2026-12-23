"""記述の AI の提案（再生データ）を、本文の SHA-256 つきで materials/grading/proposals/ に書く。

提案の文（suggestion・rationale・correct_example・wrong_example）は、
materials/grading/proposal-prompt.md の方法で Claude が 2026-12-22 に1度作ったもの。
このスクリプトは文を作らない。本文の読み込みと SHA-256 の計算、JSON の書き出しだけを行う。
製品は生成も API の呼び出しもしない（interfaces.md §9.9）。

使い方: python3 materials/tools/build_proposals.py
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "grading" / "proposals"

GENERATED_BY = (
    "Claude (interactive session, subscription login; no API call, no pay-per-use key) "
    "created this once on 2026-12-22 by following materials/grading/proposal-prompt.md. "
    "Stored as replay data; the product never generates or regenerates it."
)


def decision_body(decision: dict) -> str:
    """staff/rubric-internal-v2.json の design_intent_body の規則（1件の判断）。"""
    parts = []
    for key in ("reason", "rejected_alternative", "cost"):
        value = decision[key].replace("\r\n", "\n").replace("\r", "\n").strip()
        parts.append(value)
    return "\n".join(parts)


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_decision(rel: str) -> str:
    data = json.loads((ROOT / rel).read_text(encoding="utf-8"))
    return decision_body(data["decision"])


def load_text(rel: str) -> str:
    return (ROOT / rel).read_bytes().decode("utf-8")


# 提案を作ったときの回答本文の SHA-256。本文が変わったら書き出しを拒否する。
# 提案文は固定した本文に対するもの。本文を変えたときは、この表を直さず、新しい提案を別ファイルで足す。
PINNED_ANSWER_SHA256 = {
    "design_intent-demo.json": "4972c24965a4eaddb3f2704c44088175a9fd6d2cf289bb55ca372cef581b543c",
    "design_intent-dev-1.json": "4ce0df217ddd2e8926a7d0f5370d5ea6d2a3ddf70c90e1b635ca2fe7b8cbb573",
    "design_intent-dev-2.json": "43430ce2b55d4b3acdd18197118f29d0927096f10764f91be3142f92a5c8a372",
    "design_intent-dev-3.json": "62387afe490ff04d1159a19c395fb3a084325f2189b6b34962a6b048c302f01b",
    "stack_rationale-dev-1.json": "3ec80f502fe1e8ed2a0bbfffc5f3dc97ec1c02af58f20658758bd23232e77fd8",
    "stack_rationale-dev-2.json": "76c8288762b9f308ae70899f423c2a6519d8ffab7a484e35bbd6bdb8505a7e57",
    "stack_rationale-dev-3.json": "e8bc067832619a4d05c558ae54a1574a1e9d924712d4ae1e7f8e57b4e27fcb2c",
}

PROPOSALS = [
    {
        "file": "design_intent-demo.json",
        "item_id": "design_intent",
        "source": "fixtures/demo/decision-demo.json",
        "kind": "decision",
        "suggestion": "partly",
        "rationale": (
            "The decision is clear: the due date is fixed and stored at borrow time. A concrete "
            "alternative is named (recompute at return with the current rules) and a real cost is "
            "stated (an existing loan's due date cannot be fixed later). What is missing is the "
            "reason: the text restates the decision instead of saying why it is better, for "
            "example that a rule change must not move the due dates of loans already made. The "
            "cost also stops at the limitation and does not say who handles an exceptional "
            "extension."
        ),
        "correct_example": (
            "Fixed at borrow time because a rule change must not silently move the due date of a "
            "loan a member already holds; the cost is that extending one loan needs a separate "
            "correction step, which we own."
        ),
        "wrong_example": "Due dates are stored. Recomputing is not used. It is a limit.",
    },
    {
        "file": "design_intent-dev-1.json",
        "item_id": "design_intent",
        "source": "fixtures/dev/decision-1.json",
        "kind": "decision",
        "suggestion": "right",
        "rationale": (
            "The reason is tied to the requirement (R3 may change, and a rule change must not move "
            "the due date of a loan already made). The rejected alternative is concrete: keep only "
            "the borrow date and compute the due date at each lookup, with its trade-off stated. "
            "The cost is real and names responsibility: existing loans keep their due date, a "
            "separate correction operation is needed, and it is outside the current scope."
        ),
        "correct_example": (
            "Fixed at borrow time so a rule change cannot move the due date of a loan already "
            "made; rejected recomputing at lookup; cost: individual corrections need a separate "
            "operation that we own."
        ),
        "wrong_example": "Fixed at borrow time because it is simpler. The alternative is worse.",
    },
    {
        "file": "design_intent-dev-2.json",
        "item_id": "design_intent",
        "source": "fixtures/dev/decision-2.json",
        "kind": "decision",
        "suggestion": "partly",
        "rationale": (
            "A decision is stated (the late fee is calculated at return), but the reason only "
            "repeats it and does not connect to a requirement. The rejected alternative is only "
            "\"another calculation method\", which is not concrete. The cost (the return step gets "
            "a little longer) is minor and does not name a consequence or a responsibility."
        ),
        "correct_example": (
            "The late fee is calculated at return because the return date is only known then; "
            "rejected: charging a fee at lookup time from an estimated return date; cost: the fee "
            "cannot be shown before the book is returned."
        ),
        "wrong_example": "The fee is calculated at return. Another method exists. It is a bit slower.",
    },
    {
        "file": "design_intent-dev-3.json",
        "item_id": "design_intent",
        "source": "fixtures/dev/decision-3.json",
        "kind": "decision",
        "suggestion": "wrong",
        "rationale": (
            "No design decision is stated. The reason says only that the specification was "
            "followed, the alternative is \"none\", and the cost is \"nothing in particular\". Every "
            "design choice has an alternative and a cost, so these answers show that no decision "
            "was weighed."
        ),
        "correct_example": (
            "State one choice (for example, where the due date is decided), one concrete rejected "
            "alternative, and what the choice makes harder."
        ),
        "wrong_example": "Followed the specification. No alternative. No cost.",
    },
    {
        "file": "stack_rationale-dev-1.json",
        "item_id": "stack_rationale",
        "source": "fixtures/dev/stack-rationale-1.txt",
        "kind": "text",
        "suggestion": "right",
        "rationale": (
            "The reasons are specific to this project: four operations, in-memory state, a short "
            "deadline, and the student's own experience. Two real alternatives are named with why "
            "each was rejected (Django adds an ORM, admin and a database that the setup rule makes "
            "harder; the standard library would mean writing routing by hand). The cost is stated "
            "(no built-in structure) together with how it is handled and when the choice would be "
            "revisited."
        ),
        "correct_example": (
            "Flask, because the service has four operations and no storage, and Django's ORM and "
            "admin would go unused; the cost is no built-in structure, so rules stay in plain classes."
        ),
        "wrong_example": "Flask, because it is popular and easy.",
    },
    {
        "file": "stack_rationale-dev-2.json",
        "item_id": "stack_rationale",
        "source": "fixtures/dev/stack-rationale-2.txt",
        "kind": "text",
        "suggestion": "partly",
        "rationale": (
            "Gives reasons (lightweight, easy to learn, popular), but all of them are generic and "
            "would apply to any small project. No alternative is named and no cost or limitation "
            "is mentioned, so it does not show that the choice was weighed against this project."
        ),
        "correct_example": (
            "Flask, because the service is small and I know it; I rejected Django because its ORM "
            "and admin would be unused here."
        ),
        "wrong_example": "Flask is lightweight and popular.",
    },
    {
        "file": "stack_rationale-dev-3.json",
        "item_id": "stack_rationale",
        "source": "fixtures/dev/stack-rationale-3.txt",
        "kind": "text",
        "suggestion": "wrong",
        "rationale": (
            "No reason tied to the project is given. The claims are unsupported and partly "
            "incorrect: \"Flask is the best\" is an opinion, and \"Django is too slow\" is not a "
            "reason that applies to a four-operation in-memory service. \"It was recommended to "
            "me\" is not a technical reason."
        ),
        "correct_example": (
            "Flask, because routing and request parsing are all this service needs, and I rejected "
            "Django because its ORM would go unused."
        ),
        "wrong_example": "Flask is the best. It was recommended.",
    },
]


def open_out_dir(create: bool) -> int | None:
    """OUT の記述子を返す。途中の要素を1つずつ開き、symlink があれば OSError にする。

    create が False で OUT がまだ無いときは None。
    """
    out = OUT.absolute()
    flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(out.anchor, flags)
    try:
        for part in out.parts[1:]:
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    os.close(fd)
                    return None
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, dir_fd=fd)
                child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
    except OSError:
        os.close(fd)
        raise
    return fd


def matches_existing(dir_fd: int, name: str, expected: bytes) -> bool | None:
    """既存の出力先が同じ内容の通常ファイルなら True、それ以外なら False、無ければ None。"""
    try:
        # O_NONBLOCK: FIFO を開くときに書き手を待たない。
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    except OSError:
        return False
    try:
        # ディレクトリの記述子は open() に渡すと IsADirectoryError になるため、先に種別を確かめる。
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False
        with open(fd, "rb", closefd=False) as fh:
            return fh.read(len(expected) + 1) == expected
    finally:
        os.close(fd)


def refuse_out_dir(error: OSError) -> int:
    print(f"拒否: 出力先のディレクトリを開けない（symlink は使わない）: {OUT}: {error.strerror}", file=sys.stderr)
    return 1


def main() -> int:
    # 1) すべての本文を固定のハッシュと照合する。1件でも違えば何も書かない。
    planned = []
    errors = []
    for p in PROPOSALS:
        body = load_decision(p["source"]) if p["kind"] == "decision" else load_text(p["source"])
        digest = sha(body)
        pinned = PINNED_ANSWER_SHA256.get(p["file"])
        if pinned is None:
            errors.append(f"{p['file']}: 固定のハッシュがない")
        elif digest != pinned:
            errors.append(
                f"{p['file']}: 回答本文が提案を作ったときと違う（{digest} != {pinned}）。"
                "新しい提案を別ファイルで足す"
            )
        data = {
            "schema": "n1.proposal/v1",
            "item_id": p["item_id"],
            "answer_sha256": pinned or digest,
            "suggestion": p["suggestion"],
            "rationale": p["rationale"],
            "correct_example": p["correct_example"],
            "wrong_example": p["wrong_example"],
            "generated_by": GENERATED_BY,
            "x_source": p["source"],
        }
        text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        planned.append((p["file"], text.encode("utf-8"), data["answer_sha256"]))
    # 2) 既存の提案ファイルは上書きしない。symlink、通常ファイル以外、内容の違うファイルは拒否する。
    try:
        dir_fd = open_out_dir(create=False)
    except OSError as e:
        return refuse_out_dir(e)
    if dir_fd is not None:
        for name, content, _ in planned:
            if matches_existing(dir_fd, name, content) is False:
                errors.append(f"{name}: 既存の出力先（symlink か内容の違うファイル）には書かない")
        os.close(dir_fd)
    if errors:
        for e in errors:
            print("拒否:", e, file=sys.stderr)
        return 1
    try:
        dir_fd = open_out_dir(create=True)
    except OSError as e:
        return refuse_out_dir(e)
    try:
        for name, content, digest in planned:
            # 検証済みのディレクトリを基準に排他的に作る。内容が同じ既存ファイルはそのまま残す。
            try:
                fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666, dir_fd=dir_fd)
            except FileExistsError:
                if not matches_existing(dir_fd, name, content):
                    print(f"拒否: {name}: 既存の出力先（symlink か内容の違うファイル）には書かない", file=sys.stderr)
                    return 1
            else:
                with open(fd, "wb") as fh:
                    fh.write(content)
            print(name, digest)
    finally:
        os.close(dir_fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
