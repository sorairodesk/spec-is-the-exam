"""凍結した版（snapshot）から M3 行列と traceability.md を作る service 関数（UI と HTTP の両方から呼ぶ）。

正本は DB の snapshots と証拠の Git。P1 の commit の tree は `spec.json`・`code/<パス>`・`tests/<パス>`
（service.freeze_p1 と同じ置き方。P2 も同じ置き方を前提にする）。学生コードは AST で読むだけ。
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from n1.contracts import AttemptState, InvalidRequest, NotFound
from n1.core import attempts
from n1.core.evidence import EvidenceError, EvidenceStore

from n1.core import decisions as m1
from .trace_matrix import Matrix, load_ledger, matrix, render_traceability
from .spec import parse

PHASES = ("P1", "P2")
SPEC_PATH = "spec.json"
CODE_PREFIX = "code/"
TESTS_PREFIX = "tests/"
SOURCE_LIMIT = 512 * 1024
_BEFORE_FREEZE = (AttemptState.DRAFT, AttemptState.AUTHORING)

_ledger_cache: dict | None = None


def default_ledger() -> dict:
    global _ledger_cache
    if _ledger_cache is None:
        _ledger_cache = load_ledger()
    return _ledger_cache


@dataclass(frozen=True)
class SnapshotInfo:
    attempt_id: str
    phase: str
    snapshot_id: str
    spec_sha: str
    git_commit: str

    def to_dict(self) -> dict:
        return {"attempt_id": self.attempt_id, "phase": self.phase, "snapshot_id": self.snapshot_id,
                "spec_sha": self.spec_sha, "git_commit": self.git_commit}


def find_snapshot(conn, attempt_id: str, phase: str | None = None) -> SnapshotInfo:
    """凍結した版を選ぶ。phase を省くと、ある中で最新（P2、なければ P1）。なければ 404。"""
    if phase is not None and phase not in PHASES:
        raise InvalidRequest(f"phase は {'/'.join(PHASES)}")
    # 凍結が契約実行や遷移の途中で止まると、AUTHORING のまま P1 snapshot が残る。遷移前の版は見せない。
    unfrozen = attempts.get_attempt(conn, attempt_id).state in _BEFORE_FREEZE
    for p in ((phase,) if phase else tuple(reversed(PHASES))):
        if p == "P1" and unfrozen:
            continue
        row = conn.execute(
            "SELECT snapshot_id, spec_sha, git_ref FROM snapshots WHERE attempt_id=? AND phase=?",
            (attempt_id, p),
        ).fetchone()
        if row is not None:
            return SnapshotInfo(attempt_id, p, row["snapshot_id"], row["spec_sha"], row["git_ref"])
    raise NotFound("凍結した版がない" if phase is None else f"{phase} の凍結した版がない")


def _list_paths(store: EvidenceStore, commit: str) -> list[str]:
    """commit の tree にあるファイルのパス。

    EvidenceStore に一覧の公開 API がまだないため、あれば list_paths を使い、なければ ls-tree で読む
    （L1 への追加の依頼は報告に書いた）。
    """
    lister = getattr(store, "list_paths", None)
    if callable(lister):
        return sorted(lister(commit))
    out = store._git("ls-tree", "-r", "-z", "--name-only", commit)  # noqa: SLF001
    return sorted(p for p in out.decode("utf-8").split("\0") if p)


def read_snapshot(store: EvidenceStore, snap: SnapshotInfo) -> tuple[dict, dict, dict]:
    """(spec_json, code_files, test_files)。ファイルのキーは commit の中のパス（code/…、tests/…）。"""
    try:
        spec_json = json.loads(store.read(snap.git_commit, SPEC_PATH).decode("utf-8"))
        code, tests = {}, {}
        for path in _list_paths(store, snap.git_commit):
            if path.startswith(CODE_PREFIX):
                code[path] = store.read(snap.git_commit, path).decode("utf-8", "replace")
            elif path.startswith(TESTS_PREFIX):
                tests[path] = store.read(snap.git_commit, path).decode("utf-8", "replace")
    except EvidenceError as exc:
        raise NotFound(f"凍結した版を証拠の Git から読めない: {exc}") from exc
    return spec_json, code, tests


def snapshot_matrix(conn, store: EvidenceStore, attempt_id: str, *, phase: str | None = None,
                    ledger: dict | None = None) -> tuple[SnapshotInfo, Matrix]:
    snap = find_snapshot(conn, attempt_id, phase)
    spec_json, code, tests = read_snapshot(store, snap)
    return snap, matrix(parse(spec_json), code, tests, ledger if ledger is not None else default_ledger(),
                        spec_file=SPEC_PATH)


def snapshot_decisions(conn, snap: SnapshotInfo) -> list[dict]:
    """その版までの判断ログ（P1 なら P1、P2 なら P1 と P2）。"""
    phases = PHASES[: PHASES.index(snap.phase) + 1]
    rows = conn.execute(
        "SELECT * FROM decisions WHERE attempt_id=? AND phase IN (%s) ORDER BY server_time_utc, decision_id"
        % ",".join("?" * len(phases)),
        (snap.attempt_id, *phases),
    ).fetchall()
    return [m1.row_to_dict(r) for r in rows]


def traceability(conn, store: EvidenceStore, attempt_id: str, *, phase: str | None = None,
                 ledger: dict | None = None) -> tuple[SnapshotInfo, str]:
    """traceability.md を再生成する（保存しない。同じ DB と Git なら同じバイト列）。"""
    snap, m = snapshot_matrix(conn, store, attempt_id, phase=phase, ledger=ledger)
    text = render_traceability(m, attempt_id=snap.attempt_id, phase=snap.phase, snapshot_id=snap.snapshot_id,
                               git_commit=snap.git_commit, decisions=snapshot_decisions(conn, snap))
    return snap, text


def snapshot_source(conn, store: EvidenceStore, attempt_id: str, path: str, *,
                    phase: str | None = None) -> tuple[SnapshotInfo, str]:
    """根拠の表示用に、同じ凍結版のファイルを返す（spec.json・code/・tests/ だけ）。"""
    if not isinstance(path, str) or not (path == SPEC_PATH or path.startswith((CODE_PREFIX, TESTS_PREFIX))):
        raise InvalidRequest(f"path は {SPEC_PATH} か {CODE_PREFIX}… か {TESTS_PREFIX}…")
    if any(part in ("", ".", "..") for part in path.split("/")) or path.startswith("-"):
        raise InvalidRequest("path が不正")
    snap = find_snapshot(conn, attempt_id, phase)
    try:
        data = store.read(snap.git_commit, path)
    except EvidenceError as exc:
        raise NotFound(f"{path} はこの版にない") from exc
    if len(data) > SOURCE_LIMIT:
        raise InvalidRequest("ファイルが大きすぎる")
    return snap, data.decode("utf-8", "replace")
