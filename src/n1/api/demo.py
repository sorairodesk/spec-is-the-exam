"""合成デモの教材（L0 の資産一式）を、固定 commit から読んで用意する。

/demo/login で作る合成コースの ExamVersion は、ここで用意したマニフェストを登録し、
そのコースのデモ教授が正規の manifest.approve（resolver 必須、資産の実体とハッシュを検証）で承認する。
承認の検査は緩めない。

リポジトリの git を読めない、固定 commit がない、資産一覧を検証できないときは DemoMaterialsError で
起動を止める（デモが静かに動かなくなるのを避けるため）。デモを使わない配備では、Config の
demo_materials_repo を None にする（serve.py では --no-demo）。そのとき /demo/login・/demo/switch は 404。
"""

from __future__ import annotations

import json
from pathlib import Path

from n1.core import manifest

# L0 の訂正版の固定 commit（鍵 K-2026.12.22-2。STATUS.md の G2/G4 固定の記録）
DEFAULT_MATERIALS_COMMIT = "97bfbabc5d2a6eb9e5cd44d4cbfc8cf411cfd788"

# m9 は interfaces.md §5 の例の値。
DEMO_M9 = {
    "algorithm": "python-random.Random.sample",
    "python_version": "3.12",
    "min_k": 2,
    "rate": {"num": 1, "den": 20},
    "order": "attempt_id_asc",
    "later_batch_rule": "P2-7 で確定",
}

# runner はデモの仮の値。image_digest は Day 1 隔離 PoC のイメージ、limits_id は L2 の現行版。
# scorer_commit は L5 の採点器がまだないため、教材の固定 commit を置く（L5 の確定後に差し替える）。
DEMO_RUNNER = {
    "image_digest": "sha256:8742017639728845d54fc9389d4e0a38fa127ac7ace4a761dd9a9b6aa84af522",
    "limits_id": "L-2026.12.22-2",
    "scorer_commit": DEFAULT_MATERIALS_COMMIT,
}

DEMO_SELECTED_CARD = "C2"


class DemoMaterialsError(RuntimeError):
    """デモの教材を固定 commit から読めない・検証できない（起動を止める）。"""


class DemoMaterials:
    """固定 commit の資産を読む resolver と、登録用のマニフェスト本体を持つ。"""

    def __init__(self, repo_dir: str | Path, commit: str = DEFAULT_MATERIALS_COMMIT):
        try:
            self.resolver = manifest.GitResolver(repo_dir, commit)
            self.resolver.preload()
        except ValueError as exc:
            raise DemoMaterialsError(f"デモの教材を git から読めない（{repo_dir}、{commit}）: {exc}") from exc
        data = self.resolver(manifest.ASSET_LIST_REF)
        if data is None:
            raise DemoMaterialsError(f"{commit} に {manifest.ASSET_LIST_REF} がない")
        try:
            assets = json.loads(data.decode("utf-8"))
            self.manifest = manifest.build_from_assets(assets, m9=DEMO_M9, runner=DEMO_RUNNER)
        except (ValueError, TypeError) as exc:
            raise DemoMaterialsError(f"資産一覧からマニフェストを作れない: {exc}") from exc
        # 起動時の事前確認。承認のたびに approve が同じ検証をもう一度行う。
        problems = manifest.verify(self.manifest, self.resolver)
        if problems:
            summary = "; ".join(f"{p.code}:{p.item_id}" for p in problems[:10])
            raise DemoMaterialsError(f"デモの教材の検証に失敗（{len(problems)} 件）: {summary}")
        self.commit = commit
        self.selected_card = DEMO_SELECTED_CARD
