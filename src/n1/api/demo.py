"""合成デモの教材（L0 の資産一式）を、固定 commit から読んで用意する。

/demo/login で作る合成コースの ExamVersion は、ここで用意したマニフェストを登録し、
そのコースのデモ教授が正規の manifest.approve（resolver 必須、資産の実体とハッシュを検証）で承認する。
承認の検査は緩めない。

リポジトリの git を読めない、固定 commit がない、資産一覧を検証できないときは DemoMaterialsError で
起動を止める（デモが静かに動かなくなるのを避けるため）。教材のリポジトリの既定は、n1 パッケージの
位置（src/n1）の 2 つ上（このリポジトリの checkout）。デモを止めるのは明示の指定のときだけで、
Config の demo_enabled=False（serve.py では --no-demo）。そのとき /demo/login・/demo/switch は 404。
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

from n1.core import manifest

# L0 の固定 commit（鍵 K-2026.12.22-3。再生データ・デモの仕様・build_v3・MUT-*.v3 に加え、
# rubric v2（staff/rubric-internal-v2.json）と記述の AI の提案の再生データを含む）。
# この commit で作る新しいデモの授業は、L5 が v2 として採点する。これより前の commit
# （a68ffdeeb1b8…）で作った ExamVersion は、マニフェストに v2 がないので v1 のまま変わらない。
DEFAULT_MATERIALS_COMMIT = "8b77f707a0dc82e7c8f9cc85e95dba76b54bcc75"

# m9 は interfaces.md §5 の例の値。later_batch_rule は P2-7 の決定（L5 が後続のバッチで要求する）。
DEMO_M9 = {
    "algorithm": "python-random.Random.sample",
    "python_version": "3.12",
    "min_k": 2,
    "rate": {"num": 1, "den": 20},
    "order": "attempt_id_asc",
    "later_batch_rule": "later_bernoulli_initial_rate",
}

# image_digest は worker イメージ localhost/n1-worker:d3 の podman Image ID（`podman image inspect` の Id）。
# d3 はサブフォルダ・パッケージに分けた提出を import できる（d2b では infra_error になる）。
# レジストリの manifest digest ではない（interfaces §9.6 の決定）。limits_id は L2 の現行版。
# scorer_commit は L5 の採点器の commit が決まるまで、教材の固定 commit を置く。
DEMO_RUNNER = {
    "image_digest": "sha256:b36b2ccc547e8508084370a903c0abff888e15fa95f256a6875b73b7d4b77688",
    "limits_id": "L-2026.12.22-2",
    "scorer_commit": DEFAULT_MATERIALS_COMMIT,
}

DEMO_SELECTED_CARD = "C2"  # 既定のカード

# カードごとの教材の固定 commit
DEMO_CARD_COMMITS: dict[str, str] = {"C2": DEFAULT_MATERIALS_COMMIT,
                                            "C7": "bf04c33ee8ea790cdbdb90d803ea2673c49c3bd1"}
DEMO_CARDS = tuple(DEMO_CARD_COMMITS)


class DemoMaterialsError(RuntimeError):
    """デモの教材を固定 commit から読めない・検証できない（起動を止める）。"""


def default_repo() -> Path:
    """n1 パッケージの位置（src/n1）の 2 つ上。git のリポジトリでなければ、教材を読む段で起動が止まる。"""
    import n1

    return Path(n1.__file__).resolve().parent.parent.parent


# 固定 commit の内容は変わらないので、resolver（読んだ資産と計算した SHA-256 を保持する）を
# (リポジトリ, commit) ごとにプロセス内で共有する。2 つ目以降のアプリやログインは git を呼ばず、
# ハッシュも計算し直さない。照合（verify・approve）そのものは毎回行う。
_RESOLVERS: dict[tuple[str, str], manifest.GitResolver] = {}
_RESOLVERS_LOCK = threading.Lock()


def _shared_resolver(repo_dir: Path, commit: str) -> manifest.GitResolver:
    key = (str(Path(repo_dir).resolve()), commit)
    with _RESOLVERS_LOCK:
        resolver = _RESOLVERS.get(key)
        if resolver is None:
            resolver = manifest.GitResolver(repo_dir, commit)
            resolver.preload()
            _RESOLVERS[key] = resolver
        return resolver


class DemoMaterials:
    """固定 commit の資産を読む resolver と、登録用のマニフェスト本体を持つ。"""

    def __init__(self, repo_dir: str | Path | None = None, commit: str | None = None, card: str = DEMO_SELECTED_CARD):
        if card not in DEMO_CARD_COMMITS:
            raise DemoMaterialsError(f"デモで選べないカード: {card}（{'・'.join(DEMO_CARDS)} のどれか）")
        commit = commit or DEMO_CARD_COMMITS[card]
        repo_dir = default_repo() if repo_dir is None else Path(repo_dir)
        try:
            self.resolver = _shared_resolver(repo_dir, commit)
        except ValueError as exc:
            raise DemoMaterialsError(
                f"デモの教材を git から読めない（{repo_dir}、{commit}）: {exc}。"
                " --materials-repo で教材のリポジトリを指定するか、--no-demo でデモを無効にする"
            ) from exc
        data = self.resolver(manifest.ASSET_LIST_REF)
        if data is None:
            raise DemoMaterialsError(f"{commit} に {manifest.ASSET_LIST_REF} がない")
        try:
            assets = json.loads(data.decode("utf-8"))
            # C2 の runner はこれまでと同じ。ほかのカードの scorer_commit は、そのカードの教材の commit を置く
            runner = DEMO_RUNNER if card == DEMO_SELECTED_CARD else {**DEMO_RUNNER, "scorer_commit": commit}
            self.manifest = manifest.build_from_assets(assets, m9=DEMO_M9, runner=runner)
        except (ValueError, TypeError) as exc:
            raise DemoMaterialsError(f"資産一覧からマニフェストを作れない: {exc}") from exc
        # 起動時の事前確認。承認のたびに approve が同じ検証をもう一度行う。
        problems = manifest.verify(
            self.manifest, self.resolver,
            required_items=manifest.REQUIRED_ITEMS + manifest.CARD_REQUIRED_ITEMS.get(card, ()))
        if problems:
            summary = "; ".join(f"{p.code}:{p.item_id}" for p in problems[:10])
            raise DemoMaterialsError(f"デモの教材の検証に失敗（{len(problems)} 件）: {summary}")
        self.commit = commit
        self.selected_card = card
