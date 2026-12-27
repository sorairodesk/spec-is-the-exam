"""生成の提供者。ReplayProvider は保存済みの生成物を返すだけで、外部へ要求を出さない。

再生データの形（schema `n1.replay/v1`。1ファイル1件の JSON）:

    {"schema": "n1.replay/v1", "replay_id": "...",
     "match": {"spec_sha": "<仕様の正規 JSON の SHA-256>"} または {"default": true},
     "files": {"library_submission.py": "<コード>", ...},
     "x_test_files": {"test_library_submission.py": "<学生テスト>", ...},   # 任意
     "x_phase": "P1" または "P2",                                          # 任意
     "note": "出所の説明（任意）"}

x_test_files は学生テストで、凍結のとき tests/ の下に置き student_test_sha の元にする。
x_phase がある件はその段階の生成にだけ使う。ない件はどの段階にも使う（L3 のテスト用データ）。
default も段階ごとに持つので、P2 で仕様が一致しないときに P1 のコードを返さない。

その段階で仕様の SHA が一致する件を先に使い、なければその段階の default の件を使う。どちらもなければ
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
PHASES = ("P1", "P2")
# 本番の再生データの置き場所（L0 の資産 materials/generation/replay/）。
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
    test_files: dict = field(default_factory=dict)  # 学生テスト（パス→本文）。tests/ の下に置く

    def to_dict(self) -> dict:
        return {
            "provider": self.provider,
            "is_replay": self.is_replay,
            "files": dict(self.files),
            "test_files": dict(self.test_files),
            "artifact_sha": self.artifact_sha,
            "replay_id": self.replay_id,
            "match": self.match,
        }


class GenerationProvider(Protocol):
    name: str

    def generate(self, spec_json: dict, *, attempt_id: str, phase: str, request_id: str) -> GenerationArtifact:
        ...


def artifact_sha(files: dict, test_files: dict | None = None) -> str:
    """生成物（パス→本文）の正規 JSON の SHA-256。学生テストがあれば test_files も含める。"""
    if test_files:
        return canonical.sha256({"files": files, "test_files": test_files})
    return canonical.sha256({"files": files})


def _is_text_map(value) -> bool:
    return isinstance(value, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in value.items())


def _load_entry(path: Path) -> dict:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or data.get("schema") != REPLAY_SCHEMA:
        raise ValueError(f"{path.name}: schema が {REPLAY_SCHEMA} ではない")
    files = data.get("files")
    if not files or not _is_text_map(files):
        raise ValueError(f"{path.name}: files はパス→本文の空でないオブジェクト")
    if not _is_text_map(data.get("x_test_files", {})):
        raise ValueError(f"{path.name}: x_test_files はパス→本文のオブジェクト")
    if data.get("x_phase", None) not in (None, *PHASES):
        raise ValueError(f"{path.name}: x_phase は P1 か P2")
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
        # 段階ごとの表。x_phase のない件はどの段階の表にも入れる。
        self._by_sha: dict = {p: {} for p in PHASES}
        self._default: dict = {p: None for p in PHASES}
        if self.replay_dir.is_dir():
            for path in sorted(self.replay_dir.glob("*.json")):
                entry = _load_entry(path)
                match = entry["match"]
                phases = (entry["x_phase"],) if entry.get("x_phase") else PHASES
                for phase in phases:
                    if match.get("default") is True:
                        if self._default[phase] is not None:
                            raise ValueError(f"{phase} の default の再生データが2件以上ある")
                        self._default[phase] = entry
                    else:
                        if match["spec_sha"] in self._by_sha[phase]:
                            raise ValueError(f"{phase} で同じ spec_sha の再生データが2件ある: {match['spec_sha']}")
                        self._by_sha[phase][match["spec_sha"]] = entry

    @property
    def available(self) -> bool:
        """再生できる生成物が1件でもあるか。"""
        return any(d is not None for d in self._default.values()) or any(self._by_sha.values())

    def generate(self, spec_json: dict, *, attempt_id: str, phase: str, request_id: str) -> GenerationArtifact:
        if phase not in PHASES:
            raise InvalidRequest(f"段階は P1 か P2: {phase!r}")
        try:
            spec_sha = canonical.sha256(spec_json)
        except (TypeError, ValueError) as exc:
            raise InvalidRequest(f"仕様を正規 JSON にできない: {exc}") from exc
        entry, how = self._by_sha[phase].get(spec_sha), "spec_sha"
        if entry is None:
            entry, how = self._default[phase], "default"
        if entry is None:
            raise GenerationUnavailable(f"{phase} で再生できる生成物がない（生成の失敗は採点しない）")
        files = dict(entry["files"])
        test_files = dict(entry.get("x_test_files") or {})
        return GenerationArtifact(
            provider=self.name,
            is_replay=True,
            files=files,
            artifact_sha=artifact_sha(files, test_files),
            replay_id=entry["replay_id"],
            match=how,
            note=str(entry.get("note") or ""),
            meta={"spec_sha": spec_sha, "phase": phase},
            test_files=test_files,
        )


def default_provider(replay_dir: Path | str | None = None) -> ReplayProvider:
    """既定の提供者（保存済み生成物の再生）。置き場所は resolve_replay_dir で決める。

    置き場所に再生データがなければ、generate は GenerationUnavailable（503）を返す。
    """
    return ReplayProvider(replay_dir)
