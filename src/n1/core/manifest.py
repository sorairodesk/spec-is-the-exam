"""マニフェスト n1.manifest/v1（interfaces.md §5、設計 §3.1）。

manifest_sha256 は本体（entries/rules/m9/grading/runner と manifest_schema）の正規 JSON の SHA。
承認メタデータ（approved_by・approved_at_utc）は外枠で、ハッシュに入れない。

承認（approve）は resolver を必須にし、必須資産・空でない entries・各資産の実体と SHA-256
（エントリの x_hash_basis＝canonical_json か file_bytes。interfaces §9.2）を確かめる。
path:materials/... の参照は承認時に git:<commit>:materials/... へ固定し、固定後の本体の SHA で保存する。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from n1.contracts import (
    MANIFEST_SCHEMA,
    Card,
    ExamVersion,
    Forbidden,
    InvalidRequest,
    NotFound,
    Problem,
    StateConflict,
    Visibility,
)
from n1.core import canonical
from n1.core.attempts import is_course_professor
from n1.core.db import new_id, utc_now

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_ENTRY_KEYS = ("item_id", "version", "immutable_ref", "sha256", "visibility")
_BODY_KEYS = ("manifest_schema", "entries", "rules", "m9", "grading", "runner")
_RULES_KEYS = ("ruleset_version", "dictionary_version", "m8_format_rule_ids", "m8_threshold_points", "delta_flag_low", "delta_note_high")
_M9_KEYS = ("algorithm", "python_version", "min_k", "rate", "order", "later_batch_rule")
_GRADING_KEYS = ("p1", "p2", "rounding")
_RUNNER_KEYS = ("image_digest", "limits_id", "scorer_commit")

Resolver = Callable[[str], Optional[bytes]]

# 資産のハッシュ方式（interfaces.md §9.2）。各エントリの x_hash_basis に書く。
HASH_BASES = ("canonical_json", "file_bytes")

# immutable_ref の形（interfaces.md §5・§9.2）。path: は承認時に git:<commit>: へ固定する。
_PATH_REF = re.compile(r"^path:(materials/[^\0]+)$")
_GIT_REF = re.compile(r"^git:([0-9a-f]{40}):(materials/[^\0]+)$")

# 承認に必須の資産（設計 §3.1 の凍結表）。item_id は materials/ からの相対パスで、
# L0 の訂正版 MANIFEST-ASSETS.json（固定 commit a68ffde）に合わせる（interfaces §9.1・§9.2）。
REQUIRED_ITEMS = (
    "public/library_contract.py",
    "public/rubric.json",
    "staff/rubric-internal.json",
    "cards/C1.json",
    "cards/C2.json",
    "cards/C6.json",
    "rules/ruleset.json",
    "rules/ambiguity-dict.json",
    "rules/m8-rules.json",
    "oral/oral-bank.json",
    "ledger/teacher-ledger.json",
)
# 選んだカードだけに要る資産。自動の採択の列にない C7 は、選んだときだけ必須にする（古いマニフェストは通る）
CARD_REQUIRED_ITEMS = {"C7": ("cards/C7.json", "ledger/c7.json", "oral/c7.json")}
# 少なくとも 1 件は要る資産の群（ケース台本、期待値、変異テンプレート、参照実装）。
REQUIRED_PREFIXES = ("cases/", "expected/", "mutation/templates/", "reference/")
# 学生に出さない資産の群。ここが public なら承認しない（設計 §3.1、interfaces §5・§9.2）。
STAFF_ONLY_PREFIXES = ("expected/", "cards/", "reference/", "mutation/", "ledger/", "oral/", "staff/", "c7/")


def ref_path(ref: Any) -> tuple[str | None, str] | None:
    """immutable_ref を (commit か None, materials/... のパス) に分ける。形が違えば None。"""
    if not isinstance(ref, str):
        return None
    m = _GIT_REF.match(ref)
    if m:
        commit, path = m.group(1), m.group(2)
    else:
        m = _PATH_REF.match(ref)
        if not m:
            return None
        commit, path = None, m.group(1)
    parts = path.split("/")
    if any(p in ("", ".", "..") for p in parts) or path.startswith("-"):
        return None
    return commit, path


# 旧名。L4（PR #6）が使っているため残す。新しいコードは ref_path を使う。
_ref_path = ref_path


def asset_sha256(data: bytes, basis: str) -> str:
    """資産の実バイトから、x_hash_basis に従って SHA-256 を計算する。読めなければ ValueError。"""
    if basis == "file_bytes":
        return hashlib.sha256(data).hexdigest()
    if basis == "canonical_json":
        def no_float(text: str):
            raise ValueError(f"資産に浮動小数点数がある: {text}")

        try:
            obj = json.loads(data.decode("utf-8"), parse_float=no_float, parse_constant=no_float)
        except UnicodeDecodeError as exc:
            raise ValueError(f"UTF-8 ではない: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON として読めない: {exc}") from exc
        return canonical.sha256(obj)
    raise ValueError(f"未知のハッシュ方式: {basis!r}")


class GitResolver:
    """リポジトリの 1 つの commit から資産を読む resolver（承認用）。

    `path:materials/X` はコンストラクタの commit で読み、`pin` で `git:<commit>:materials/X` に固定する。
    `git:<commit>:materials/X` はその commit で読む。作業ツリーは読まない。
    commit の中身は変わらないので、読んだ結果（欠落も含む）をメモリに保持する。
    """

    def __init__(self, repo_dir: str | Path, commit: str):
        self.repo = Path(repo_dir)
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("commit は 40 桁の小文字 16 進で渡す")
        if self._git("cat-file", "-e", f"{commit}^{{commit}}") is None:
            raise ValueError(f"commit が見つからない: {commit}")
        self.commit = commit
        self._cache: dict[tuple[str, str], bytes | None] = {}
        self._sha_cache: dict[tuple[str, str, str], str] = {}

    def _git(self, *args: str, input: bytes | None = None) -> bytes | None:  # noqa: A002
        env = os.environ.copy()
        for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
            env.pop(key, None)
        try:
            proc = subprocess.run(["git", "-C", str(self.repo), *args], input=input, capture_output=True, env=env, check=False)
        except OSError:
            return None
        return proc.stdout if proc.returncode == 0 else None

    def preload(self, prefix: str = "materials") -> int:
        """commit の prefix 以下の blob を 2 回の git 呼び出しでまとめて読み、保持する。読んだ件数を返す。"""
        listing = self._git("ls-tree", "-r", "-z", "--full-tree", self.commit, "--", prefix)
        if listing is None:
            raise ValueError(f"{self.commit}:{prefix} の一覧を読めない")
        items: list[tuple[str, str]] = []
        for record in listing.split(b"\0"):
            if not record:
                continue
            meta, raw_path = record.split(b"\t", 1)
            _mode, kind, oid = meta.split()
            if kind == b"blob":
                items.append((raw_path.decode("utf-8", "surrogateescape"), oid.decode("ascii")))
        if not items:
            return 0
        out = self._git("cat-file", "--batch", input="".join(f"{oid}\n" for _, oid in items).encode("ascii"))
        if out is None:
            raise ValueError("git cat-file --batch に失敗")
        pos = 0
        for path, oid in items:
            end = out.index(b"\n", pos)
            header = out[pos:end].split()
            if len(header) != 3 or header[0].decode("ascii") != oid or header[1] != b"blob":
                raise ValueError(f"git cat-file --batch の出力が想定と違う: {path}")
            size = int(header[2])
            start = end + 1
            self._cache[(self.commit, path)] = out[start:start + size]
            pos = start + size + 1  # 内容の後の改行
        return len(items)

    def __call__(self, ref: str) -> bytes | None:
        parsed = ref_path(ref)
        if parsed is None:
            return None
        commit, path = parsed
        key = (commit or self.commit, path)
        if key not in self._cache:
            self._cache[key] = self._git("cat-file", "blob", f"{key[0]}:{path}")
        return self._cache[key]

    def sha256_of(self, ref: str, basis: str) -> str | None:
        """資産の SHA-256（x_hash_basis に従う）。欠落は None、読めない内容は ValueError。

        commit の中身は変わらないので、計算した値を (commit, パス, 方式) ごとに保持する。
        path: と、固定後の git:<同じ commit>: は同じ値を使う。
        """
        parsed = ref_path(ref)
        if parsed is None:
            return None
        key = (parsed[0] or self.commit, parsed[1], basis)
        if key not in self._sha_cache:
            data = self(ref)
            if data is None:
                return None
            self._sha_cache[key] = asset_sha256(data, basis)
        return self._sha_cache[key]

    def pin(self, ref: str) -> str:
        parsed = ref_path(ref)
        if parsed is None:
            raise ValueError(f"immutable_ref の形が不正: {ref!r}")
        commit, path = parsed
        return ref if commit is not None else f"git:{self.commit}:{path}"


def build(entries: list[Mapping], rules: Mapping, m9: Mapping, grading: Mapping, runner: Mapping) -> dict:
    """マニフェスト本体を作る。entries は item_id 順に並べ、重複は ValueError。"""
    seen: set[str] = set()
    out_entries = []
    for entry in entries:
        item_id = entry.get("item_id")
        if item_id in seen:
            raise ValueError(f"item_id が重複: {item_id}")
        seen.add(item_id)
        out_entries.append(dict(entry))
    out_entries.sort(key=lambda e: str(e.get("item_id")))
    body = {
        "manifest_schema": MANIFEST_SCHEMA,
        "entries": out_entries,
        "rules": dict(rules),
        "m9": dict(m9),
        "grading": dict(grading),
        "runner": dict(runner),
    }
    canonical.dumps(body)  # float などの混入をここで検出（ValueError）
    return body


# L0 の資産一覧（リポジトリ内の位置）。
ASSET_LIST_REF = "path:materials/MANIFEST-ASSETS.json"


def build_from_assets(assets: Mapping, *, m9: Mapping, runner: Mapping) -> dict:
    """L0 の資産一覧（MANIFEST-ASSETS.json）から ExamVersion のマニフェスト本体を作る。

    entries・rules・grading は資産一覧のものをそのまま使い、m9 と runner は呼び出し側が渡す。
    資産一覧の外枠（manifest_version・answer_key_version・x_superseded など）は本体に入れない。
    資産の実体の検証は approve（verify）が行う。
    """
    entries = assets.get("entries")
    if not isinstance(entries, list) or not all(isinstance(e, Mapping) for e in entries):
        raise ValueError("資産一覧の entries がオブジェクトの配列ではない")
    for key in ("rules", "grading"):
        if not isinstance(assets.get(key), Mapping):
            raise ValueError(f"資産一覧の {key} がオブジェクトではない")
    return build(entries, assets["rules"], m9, assets["grading"], runner)


def manifest_sha(manifest: Mapping) -> str:
    body = {key: manifest[key] for key in _BODY_KEYS if key in manifest}
    return canonical.sha256(body)


def public_view(manifest: Mapping) -> dict:
    """学生向け: staff の資産と、その SHA を含まない写し。"""
    out = {key: manifest[key] for key in _BODY_KEYS if key in manifest and key != "runner"}
    out["entries"] = [dict(e) for e in manifest.get("entries", []) if e.get("visibility") == Visibility.PUBLIC.value]
    return out


def _resolved_sha256(resolver: Resolver, ref: str, basis: str) -> str | None:
    """resolver が sha256_of（固定 commit の計算結果を保持する。GitResolver）を持てばそれを使う。"""
    cached = getattr(resolver, "sha256_of", None)
    if cached is not None:
        return cached(ref, basis)
    data = resolver(ref)
    return None if data is None else asset_sha256(data, basis)


def verify(
    manifest: Mapping,
    resolver: Resolver | None = None,
    *,
    required_items: tuple[str, ...] = REQUIRED_ITEMS,
    required_prefixes: tuple[str, ...] = REQUIRED_PREFIXES,
) -> list[Problem]:
    """存在・ハッシュ・組合せを検証する。resolver(immutable_ref) は実バイトか None（欠落）を返す。

    resolver を渡さないと実バイトの照合はしない（形と組合せだけ）。承認は resolver を必須にする。
    """
    problems: list[Problem] = []

    def add(code: str, item: str | None, message: str) -> None:
        problems.append(Problem(code, item, message))

    if manifest.get("manifest_schema") != MANIFEST_SCHEMA:
        add("schema", None, f"manifest_schema が {MANIFEST_SCHEMA} ではない")
    for key in _BODY_KEYS:
        if key not in manifest:
            add("missing_key", None, f"{key} がない")
    for section, keys in (("rules", _RULES_KEYS), ("m9", _M9_KEYS), ("grading", _GRADING_KEYS), ("runner", _RUNNER_KEYS)):
        value = manifest.get(section)
        if isinstance(value, Mapping):
            for key in keys:
                if key not in value:
                    add("missing_key", None, f"{section}.{key} がない")
        elif section in manifest:
            add("bad_type", None, f"{section} がオブジェクトではない")
    grading = manifest.get("grading")
    if isinstance(grading, Mapping) and grading.get("p1") is not None and grading.get("p2") is not None:
        if grading["p1"] + grading["p2"] != 100:
            add("grading_total", None, "p1 + p2 が 100 ではない")

    try:
        canonical.dumps({key: manifest[key] for key in _BODY_KEYS if key in manifest})
    except (ValueError, TypeError) as exc:
        add("not_canonical", None, str(exc))

    seen: set[str] = set()
    entries = manifest.get("entries")
    if not isinstance(entries, list):
        if "entries" in manifest:
            add("bad_type", None, "entries が配列ではない")
        entries = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            add("bad_entry", None, "entries の要素がオブジェクトではない")
            continue
        item_id = entry.get("item_id")
        missing = [k for k in _ENTRY_KEYS if k not in entry]
        if missing:
            add("bad_entry", item_id, f"キーがない: {missing}")
            continue
        if not isinstance(item_id, str) or not item_id:
            add("bad_entry", None, "item_id が空")
            continue
        if item_id in seen:
            add("duplicate", item_id, "item_id が重複")
        seen.add(item_id)
        if entry["visibility"] not in {v.value for v in Visibility}:
            add("bad_visibility", item_id, f"visibility が不正: {entry['visibility']!r}")
        elif entry["visibility"] == Visibility.PUBLIC.value and item_id.startswith(STAFF_ONLY_PREFIXES):
            add("visibility_leak", item_id, "教員専用の資産が public になっている")
        if ref_path(entry["immutable_ref"]) is None:
            add("bad_ref", item_id, f"immutable_ref の形が不正: {entry['immutable_ref']!r}")
            continue
        basis = entry.get("x_hash_basis")
        if basis not in HASH_BASES:
            add("bad_hash_basis", item_id, f"x_hash_basis が {HASH_BASES} のどれでもない: {basis!r}")
            continue
        if not isinstance(entry["sha256"], str) or not _HEX64.match(entry["sha256"]):
            add("bad_sha", item_id, "sha256 が 64 桁の小文字 16 進ではない")
            continue
        if resolver is not None:
            try:
                actual = _resolved_sha256(resolver, entry["immutable_ref"], basis)
            except ValueError as exc:
                add("bad_asset", item_id, str(exc))
                continue
            if actual is None:
                add("missing_asset", item_id, f"資産が見つからない: {entry['immutable_ref']}")
                continue
            if actual != entry["sha256"]:
                add("sha_mismatch", item_id, f"実体の SHA-256（{basis}）が一致しない")

    # 組合せ：空の entries と、必須資産の欠落
    if isinstance(manifest.get("entries"), list) and not manifest["entries"]:
        add("no_entries", None, "entries が空")
    for item in required_items:
        if item not in seen:
            add("missing_required", item, "必須資産がない")
    for prefix in required_prefixes:
        if not any(i.startswith(prefix) for i in seen):
            add("missing_required", prefix, "この群の資産が 1 件もない")
    return problems


def pin_refs(manifest: Mapping, resolver: Resolver) -> dict:
    """path:materials/... の immutable_ref を resolver.pin で git:<commit>:materials/... に置き換えた写しを返す。"""
    pin = getattr(resolver, "pin", None)
    out = json.loads(json.dumps(manifest))
    for entry in out.get("entries", []):
        ref = entry.get("immutable_ref")
        parsed = ref_path(ref)
        if parsed is None or parsed[0] is not None:
            continue
        if pin is None:
            raise InvalidRequest(f"{entry.get('item_id')}: path: の参照を commit に固定できる resolver が要る")
        pinned = pin(ref)
        pinned_parsed = ref_path(pinned)
        if pinned_parsed is None or pinned_parsed[0] is None or pinned_parsed[1] != parsed[1]:
            raise InvalidRequest(f"{entry.get('item_id')}: 固定後の参照が不正: {pinned!r}")
        entry["immutable_ref"] = pinned
    return out


def _load(conn: sqlite3.Connection, exam_version_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM exam_versions WHERE exam_version_id=?", (exam_version_id,)).fetchone()
    if row is None:
        raise NotFound("ExamVersion が見つからない")
    return row


def _to_exam_version(row: sqlite3.Row) -> ExamVersion:
    return ExamVersion(
        exam_version_id=row["exam_version_id"],
        course_id=row["course_id"],
        manifest_schema=row["manifest_schema"],
        manifest_sha256=row["manifest_sha256"],
        approved_by=row["approved_by"],
        approved_at_utc=row["approved_at_utc"],
        selected_card=row["selected_card"],
        manifest=json.loads(row["manifest_json"]),
    )


def get_exam_version(conn: sqlite3.Connection, exam_version_id: str) -> ExamVersion:
    return _to_exam_version(_load(conn, exam_version_id))


def check_card_storable(conn: sqlite3.Connection, card: str) -> None:
    """この DB の表の CHECK がカードを受け付けるか。古い形式の DB は移行せず、分かる文で断る。"""
    if card != Card.C7.value:
        return
    for table in ("exam_versions", "change_releases"):
        row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        if row is None or f"'{card}'" not in row[0]:
            raise InvalidRequest(
                f"このデータフォルダの DB は古い形式で、カード {card} を登録できない。新しいデータフォルダ（--data）で起動する")


def register(conn: sqlite3.Connection, *, exam_version_id: str, course_id: str, manifest: Mapping, selected_card: str) -> ExamVersion:
    """未承認の ExamVersion 行を作る（interfaces.md §7 にない補助。approve の前提）。"""
    if selected_card not in {c.value for c in Card}:
        raise InvalidRequest("selected_card が不正")
    check_card_storable(conn, selected_card)
    try:
        text = canonical.dumps(manifest).decode("utf-8")
        sha = manifest_sha(manifest)
    except (ValueError, TypeError) as exc:
        raise InvalidRequest(str(exc)) from exc
    try:
        conn.execute(
            "INSERT INTO exam_versions(exam_version_id, course_id, manifest_schema, manifest_sha256, manifest_json, selected_card)"
            " VALUES (?,?,?,?,?,?)",
            (exam_version_id, course_id, manifest.get("manifest_schema", ""), sha, text, selected_card),
        )
    except sqlite3.IntegrityError as exc:
        raise InvalidRequest(f"ExamVersion を登録できない: {exc}") from exc
    return get_exam_version(conn, exam_version_id)


def _check_approvable(conn: sqlite3.Connection, exam_version_id: str, approver: str) -> sqlite3.Row:
    row = _load(conn, exam_version_id)
    if not is_course_professor(conn, row["course_id"], approver):
        raise Forbidden("承認できるのはこのコースの教授だけ")
    if row["approved_by"] is not None:
        raise StateConflict("承認済み")
    return row


def _raise_problems(problems: list[Problem]) -> None:
    if problems:
        raise InvalidRequest("マニフェストの検証に失敗: " + "; ".join(f"{p.code}:{p.item_id}" for p in problems))


def approve(
    conn: sqlite3.Connection,
    exam_version_id: str,
    approver: str,
    *,
    resolver: Resolver | None = None,
    required_items: tuple[str, ...] = REQUIRED_ITEMS,
    required_prefixes: tuple[str, ...] = REQUIRED_PREFIXES,
) -> ExamVersion:
    """教授が承認する（設計 §3.1）。承認メタデータはハッシュの外。

    resolver は必須。全件の実体の存在とハッシュ（x_hash_basis）、必須資産、空でない entries を
    確かめ、検証できなければ承認しない。path:materials/... の参照は git:<commit>:materials/... に
    固定してから保存し、manifest_sha256 は固定後の本体で計算し直す。
    """
    if conn.in_transaction:
        raise RuntimeError("approve は取引の外から呼ぶ")

    # 資産の読み出しは時間がかかるので、書き込みロックの外で検証する。
    row = _check_approvable(conn, exam_version_id, approver)
    if resolver is None:
        raise InvalidRequest("資産を検証する resolver がないため承認できない")
    registered = json.loads(row["manifest_json"])
    req = dict(required_items=required_items + CARD_REQUIRED_ITEMS.get(row["selected_card"], ()),
               required_prefixes=required_prefixes)
    if manifest_sha(registered) != row["manifest_sha256"]:
        raise InvalidRequest("保存したマニフェストの SHA が一致しない")
    _raise_problems(verify(registered, resolver, **req))
    pinned = pin_refs(registered, resolver)
    _raise_problems(verify(pinned, resolver, **req))  # 固定後の参照でも同じ実体を読めること
    pinned_sha = manifest_sha(pinned)
    pinned_text = canonical.dumps(pinned).decode("utf-8")

    conn.execute("BEGIN IMMEDIATE")
    try:
        current = _check_approvable(conn, exam_version_id, approver)
        if current["manifest_json"] != row["manifest_json"]:
            raise StateConflict("検証中にマニフェストが変わった")
        now = utc_now()
        conn.execute(
            "UPDATE exam_versions SET approved_by=?, approved_at_utc=?, manifest_json=?, manifest_sha256=?"
            " WHERE exam_version_id=? AND approved_by IS NULL",
            (approver, now, pinned_text, pinned_sha, exam_version_id),
        )
        conn.execute(
            "INSERT INTO audit_events(event_id, actor_id, action, target, payload_json, server_time_utc) VALUES (?,?,?,?,?,?)",
            (
                new_id("ev_"),
                approver,
                "exam_version.approve",
                exam_version_id,
                canonical.dumps({"manifest_sha256": pinned_sha, "registered_manifest_sha256": row["manifest_sha256"]}).decode(),
                now,
            ),
        )
        result = _to_exam_version(_load(conn, exam_version_id))
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
    return result
