"""index レスの Git 証拠保存（interfaces.md §7、設計 §3.2）。

bare リポジトリに対し hash-object -w / mktree / commit-tree / update-ref だけを使う。
作業ツリーも index も使わない。ref は refs/attempts/<attempt_id>/<phase> で、作成後は不変。
Git に書けても SQLite の取引で確定していないものは証拠にしない（呼び出し側 attempts.transition）。
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import re
import subprocess
from pathlib import Path

ZERO_OID = "0" * 40
_SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SHA = re.compile(r"^[0-9a-f]{40}$")
FIXED_WHEN = "2026-12-22T00:00:00+0000"


class EvidenceError(Exception):
    pass


class RefExists(EvidenceError):
    """既存 ref の上書きは拒否する。"""


def _check_name(value: str, what: str) -> str:
    if not isinstance(value, str) or not _SAFE.match(value) or value.endswith(".lock") or ".." in value:
        raise EvidenceError(f"{what} が不正: {value!r}")
    return value


def ref_name(attempt_id: str, phase: str) -> str:
    return f"refs/attempts/{_check_name(attempt_id, 'attempt_id')}/{_check_name(phase, 'phase')}"


class EvidenceStore:
    def __init__(self, repo_dir: str | Path):
        self.repo = Path(repo_dir)
        if not (self.repo / "HEAD").exists():
            self.repo.parent.mkdir(parents=True, exist_ok=True)
            self._run(["git", "init", "--bare", "-q", str(self.repo)])
        self.lock_dir = self.repo / "n1-locks"
        self.lock_dir.mkdir(exist_ok=True)

    # ------------------------------------------------------------ 実行
    @staticmethod
    def _env(extra: dict | None = None) -> dict:
        env = os.environ.copy()
        for key in ("GIT_INDEX_FILE", "GIT_DIR", "GIT_WORK_TREE"):
            env.pop(key, None)
        env.update(
            GIT_AUTHOR_NAME="n1",
            GIT_AUTHOR_EMAIL="n1@localhost",
            GIT_COMMITTER_NAME="n1",
            GIT_COMMITTER_EMAIL="n1@localhost",
        )
        if extra:
            env.update(extra)
        return env

    def _run(self, cmd: list[str], *, data: bytes | None = None, env: dict | None = None) -> bytes:
        proc = subprocess.run(cmd, input=data, capture_output=True, env=self._env(env), check=False)
        if proc.returncode != 0:
            raise EvidenceError(f"{' '.join(cmd[:4])} 失敗: {proc.stderr.decode('utf-8', 'replace').strip()}")
        return proc.stdout

    def _git(self, *args: str, data: bytes | None = None, env: dict | None = None) -> bytes:
        return self._run(["git", "--git-dir", str(self.repo), *args], data=data, env=env)

    # ------------------------------------------------------------ 排他
    @contextlib.contextmanager
    def attempt_lock(self, attempt_id: str):
        """attempt 別のファイルロック（プロセス間・スレッド間で排他）。"""
        path = self.lock_dir / f"{_check_name(attempt_id, 'attempt_id')}.lock"
        with open(path, "a+b") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    # ------------------------------------------------------------ オブジェクト
    def put_blob(self, data: bytes) -> str:
        return self._git("hash-object", "-w", "--stdin", data=bytes(data)).decode().strip()

    def put_tree(self, files: dict[str, bytes]) -> str:
        """files: パス（/ 区切り）→ 内容。ディレクトリは自動で木にする。"""
        nested: dict = {}
        for path, content in files.items():
            parts = path.split("/")
            if not parts or any(p in ("", ".", "..", ".git") or "\0" in p for p in parts):
                raise EvidenceError(f"パスが不正: {path!r}")
            node = nested
            for part in parts[:-1]:
                node = node.setdefault(part, {})
                if isinstance(node, bytes):
                    raise EvidenceError(f"ファイルとディレクトリが衝突: {path!r}")
            if parts[-1] in node:
                raise EvidenceError(f"ファイルとディレクトリが衝突: {path!r}")
            node[parts[-1]] = bytes(content)
        return self._write_tree(nested)

    def _write_tree(self, node: dict) -> str:
        entries = []
        for name in sorted(node):
            child = node[name]
            if isinstance(child, bytes):
                entries.append(f"100644 blob {self.put_blob(child)}\t{name}".encode() + b"\0")
            else:
                entries.append(f"040000 tree {self._write_tree(child)}\t{name}".encode() + b"\0")
        return self._git("mktree", "-z", data=b"".join(entries)).decode().strip()

    def resolve(self, ref: str) -> str | None:
        proc = subprocess.run(
            ["git", "--git-dir", str(self.repo), "rev-parse", "-q", "--verify", f"{ref}^{{commit}}"],
            capture_output=True, env=self._env(), check=False,
        )
        return proc.stdout.decode().strip() if proc.returncode == 0 else None

    def _tree_of(self, commit: str) -> str:
        return self._git("rev-parse", f"{commit}^{{tree}}").decode().strip()

    def _parents_of(self, commit: str) -> list[str]:
        out = self._git("rev-list", "--parents", "-n", "1", commit).decode().split()
        return out[1:]

    def commit(
        self,
        attempt_id: str,
        tree_sha: str,
        parent: str | None,
        message: str,
        *,
        phase: str = "DRAFT0",
        when: str | None = None,
    ) -> str:
        """コミットを作り refs/attempts/<attempt_id>/<phase> を新規作成する。

        既存 ref があり、同じ tree・同じ親なら再送とみなしてその commit を返す。
        そうでなければ RefExists（上書きしない）。
        """
        if not _SHA.match(tree_sha):
            raise EvidenceError(f"tree SHA が不正: {tree_sha!r}")
        if parent is not None and not _SHA.match(parent):
            raise EvidenceError(f"親 SHA が不正: {parent!r}")
        ref = ref_name(attempt_id, phase)
        with self.attempt_lock(attempt_id):
            existing = self.resolve(ref)
            if existing is not None:
                same_parents = self._parents_of(existing) == ([parent] if parent else [])
                if self._tree_of(existing) == tree_sha and same_parents:
                    return existing
                raise RefExists(f"{ref} は既に存在する（不変）")
            stamp = when or FIXED_WHEN
            args = ["commit-tree", tree_sha, "-m", message]
            if parent:
                args += ["-p", parent]
            new = self._git(*args, env={"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}).decode().strip()
            try:
                # 旧値に 0 を渡すと「ref が存在しない場合だけ」作成される
                self._git("update-ref", ref, new, ZERO_OID)
            except EvidenceError as exc:
                raise RefExists(f"{ref} の作成に失敗（既存の可能性）: {exc}") from exc
            return new

    def read(self, ref: str, path: str) -> bytes:
        if ref.startswith("-") or path.startswith("-"):
            raise EvidenceError("ref/path が不正")
        return self._git("cat-file", "blob", f"{ref}:{path}")


# ---------------------------------------------------------------- interfaces.md §7 の関数形

_default: EvidenceStore | None = None


def configure(repo_dir: str | Path) -> EvidenceStore:
    global _default
    _default = EvidenceStore(repo_dir)
    return _default


def _store() -> EvidenceStore:
    if _default is None:
        raise EvidenceError("evidence.configure(repo_dir) が未実行")
    return _default


def put_blob(data: bytes) -> str:
    return _store().put_blob(data)


def put_tree(files: dict[str, bytes]) -> str:
    return _store().put_tree(files)


def commit(attempt_id: str, tree_sha: str, parent: str | None, message: str, *, phase: str = "DRAFT0") -> str:
    return _store().commit(attempt_id, tree_sha, parent, message, phase=phase)


def read(ref: str, path: str) -> bytes:
    return _store().read(ref, path)
