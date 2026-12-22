"""生成の提供者。ReplayProvider は保存済みの生成物を返すだけで、外部へ要求を出さない。

再生データの形（schema `n1.replay/v1`。1ファイル1件の JSON）:

    {"schema": "n1.replay/v1", "replay_id": "...",
     "match": {"spec_sha": "<仕様の正規 JSON の SHA-256>"} または {"default": true},
     "files": {"library_submission.py": "<コード>", ...},
     "note": "出所の説明（任意）"}

仕様の SHA が一致する件を先に使い、なければ default の件を使う。どちらもなければ
GenerationUnavailable（生成失敗は採点しない。設計 §3.2）。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from n1.contracts import InvalidRequest, N1Error
from n1.core import canonical

REPLAY_SCHEMA = "n1.replay/v1"
# 本番の再生データの置き場所の案（L0 の管理下）。まだ L0 の資産にはない。
DEFAULT_REPLAY_DIR = Path(__file__).resolve().parents[3] / "materials" / "generation" / "replay"
# 置き場所を差し替える環境変数（L0 の判断で場所が変わっても、コードを変えずに読み替える）。
REPLAY_DIR_ENV = "N1_REPLAY_DIR"


def resolve_replay_dir(replay_dir: Path | str | None = None) -> Path:
    """再生データの置き場所。引数 → 環境変数 N1_REPLAY_DIR → DEFAULT_REPLAY_DIR の順に決める。

    空文字の環境変数は設定なしとみなす。場所にデータがなくても誤りにしない（generate が 503 を返す）。
    """
    if replay_dir is not None:
        return Path(replay_dir)
    configured = os.environ.get(REPLAY_DIR_ENV, "").strip()
    if configured:
        return Path(configured)
    return DEFAULT_REPLAY_DIR


class GenerationUnavailable(N1Error):
    """使える生成物がない。生成の失敗は採点に使わない。"""

    status = 503
    code = "generation_unavailable"


@dataclass(frozen=True)
class GenerationArtifact:
    provider: str
    is_replay: bool
    files: dict
    artifact_sha: str
    replay_id: str | None = None
    match: str | None = None  # "spec_sha" か "default"
    note: str = ""
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "provider": self.provider,
            "is_replay": self.is_replay,
            "files": dict(self.files),
            "artifact_sha": self.artifact_sha,
            "replay_id": self.replay_id,
            "match": self.match,
        }


class GenerationProvider(Protocol):
    name: str

    def generate(self, spec_json: dict, *, attempt_id: str, phase: str, request_id: str) -> GenerationArtifact:
        ...


def artifact_sha(files: dict) -> str:
    """生成物（パス→本文）の正規 JSON の SHA-256。"""
    return canonical.sha256({"files": files})


def _load_entry(path: Path) -> dict:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or data.get("schema") != REPLAY_SCHEMA:
        raise ValueError(f"{path.name}: schema が {REPLAY_SCHEMA} ではない")
    files = data.get("files")
    if not isinstance(files, dict) or not files or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in files.items()
    ):
        raise ValueError(f"{path.name}: files はパス→本文の空でないオブジェクト")
    match = data.get("match")
    if not isinstance(match, dict) or not (match.get("default") is True or isinstance(match.get("spec_sha"), str)):
        raise ValueError(f"{path.name}: match は spec_sha か default")
    if not isinstance(data.get("replay_id"), str) or not data["replay_id"]:
        raise ValueError(f"{path.name}: replay_id が空")
    return data


class ReplayProvider:
    """保存済み生成物の再生。is_replay は常に True。"""

    name = "replay"

    def __init__(self, replay_dir: Path | str | None = None):
        self.replay_dir = resolve_replay_dir(replay_dir)
        self._by_sha: dict = {}
        self._default: dict | None = None
        if self.replay_dir.is_dir():
            for path in sorted(self.replay_dir.glob("*.json")):
                entry = _load_entry(path)
                match = entry["match"]
                if match.get("default") is True:
                    if self._default is not None:
                        raise ValueError("default の再生データが2件以上ある")
                    self._default = entry
                else:
                    if match["spec_sha"] in self._by_sha:
                        raise ValueError(f"同じ spec_sha の再生データが2件ある: {match['spec_sha']}")
                    self._by_sha[match["spec_sha"]] = entry

    @property
    def available(self) -> bool:
        """再生できる生成物が1件でもあるか。"""
        return self._default is not None or bool(self._by_sha)

    def generate(self, spec_json: dict, *, attempt_id: str, phase: str, request_id: str) -> GenerationArtifact:
        try:
            spec_sha = canonical.sha256(spec_json)
        except (TypeError, ValueError) as exc:
            raise InvalidRequest(f"仕様を正規 JSON にできない: {exc}") from exc
        entry, how = self._by_sha.get(spec_sha), "spec_sha"
        if entry is None:
            entry, how = self._default, "default"
        if entry is None:
            raise GenerationUnavailable("再生できる生成物がない（生成の失敗は採点しない）")
        files = dict(entry["files"])
        return GenerationArtifact(
            provider=self.name,
            is_replay=True,
            files=files,
            artifact_sha=artifact_sha(files),
            replay_id=entry["replay_id"],
            match=how,
            note=str(entry.get("note") or ""),
            meta={"spec_sha": spec_sha, "phase": phase},
        )


def default_provider(replay_dir: Path | str | None = None) -> ReplayProvider:
    """既定の提供者（保存済み生成物の再生）。置き場所は resolve_replay_dir で決める。

    置き場所に再生データがなければ、generate は GenerationUnavailable（503）を返す。
    """
    return ReplayProvider(replay_dir)
