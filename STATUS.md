# STATUS — The Spec Is the Exam

Opus アセンブラが終業時ごとに更新する。Duet はこのファイルを読んで進捗を報告する。

## 現在
- 日：Day 1（2026-12-22 火）
- 状態：Day 1 の作業は終了。L0・G1・L1・L2 の Day 1 分はすべて draft PR（#1〜#4、`review:astra`）になった。G1 封印・G2/G4 の期待値固定・隔離 PoC はいずれも PASS（隔離 PoC は但し書きつき）。配備 PoC（手動起動での永続確認）も PASS。残りは systemd での常駐化（利用者の操作が必要）と、12:00 の Duet 承認。

## ゲート
| ゲート | 結果（PASS／FAIL／未評価） | 証拠（SHA・ログ） |
|---|---|---|
| Day 1 隔離PoC（強制終了・回収） | PASS（但し書きつき：上限超過の**原因**は推定を含む。下記ログ） | PR #2（`layer/L2-isolation`）。監督記録 `~/n1-data/runs/poc-20261222T091050-{cpu,memory,memory-cgroup}/supervisor.json` をアセンブラが直接確認。イメージ digest `sha256:8742017639728845d54fc9389d4e0a38fa127ac7ace4a761dd9a9b6aa84af522`、上限 `L-2026.12.22-1` |
| Day 1 配備 PoC（永続ディスク） | PASS（手動起動。常駐化は未実施） | 09:3x アセンブラが thinkpad-server で L1（PR #3 の head）を `127.0.0.1:8765`、データ `~/n1-data` で起動。`/healthz` が `{"ok":true}`。学生でデモログインして草稿を保存（証拠 commit `fe85ab44c2b8aaeb2deff7b6221e17b84278d668`、状態 AUTHORING）。停止して再起動し、同じ cookie で同じ Attempt と草稿を読めた。証拠 commit は `~/n1-data/evidence.git` に残っている |
| G2/G4 期待値の実装前固定 | PASS（固定の記録として。参照実装との一致の実測は Day 2） | 固定 commit `dd250d73a7a84b8a0a4ddd775e3a6f2dfbb52100`（`layer/L0-materials`、PR #4）。アセンブラが commit から直接確認：G2 は 57件（ゲート規則 42・クイズ 12・適格性 3、ID 重複なし）、57件すべてで index の sha256 と正準 JSON のハッシュが一致。G4 は 5行（Q2 合計 3）。台本 `materials/cases/` と期待値 `materials/expected/` は別ファイル |
| G1 封印 | PASS（Day 1 の封印記録として。G1 そのものの判定は Day 5） | 台帳 commit `c6af3b46b5db4d01b0765cafb56df7c7bf23f2d6`（PR #1）。封印 2026-12-22T09:07:47+09:00、まとめのハッシュ `a25d14e8463b4638547816f22449027e9a67dbc7378195d20026c2b897fa9803`、14ファイル、6仕様×14規則＝84判定（陽性27・陰性54・na 3）。F01–F14 すべてに陽性・陰性あり |
| Day 2 状態ごとの受入 | 未評価 | |
| Day 3 縦の1本（DRAFT→FINAL） | 未評価 | |
| Day 4 事前期待値との一致 | 未評価 | |
| G1 / G2 / G4 / G6（Day 5） | 未評価 | |

## 層
| 層 | ブランチ | PR | 状態 | Astraレビュー |
|---|---|---|---|---|
| L0 教材資産 | `layer/L0-materials` | #4（draft） | Day 1 分完了。期待値は固定済み（上表） | 依頼中（`review:astra`） |
| G1 独立 | `layer/G1-holdout-ledger` | #1（draft） | 封印完了（holdout-sealer、別文脈） | 依頼中（`review:astra`） |
| L1 基盤 | `layer/L1-foundation` | #3（draft） | Day 1 分完了。unittest 71件 OK（アセンブラが再実行して確認）。thinkpad-server での常駐起動は未実施 | 依頼中（`review:astra`） |
| L2 隔離実行 | `layer/L2-isolation` | #2（draft） | Day 1 分完了（unittest 20件 OK と担当が報告） | 依頼中（`review:astra`） |

## 判断が必要なこと
- **12:00 の承認依頼（Duet）**：`docs/plan/layers.md`（層・排他パス・Day ごとの割当）と `docs/plan/interfaces.md`（正規 JSON、仕様文書 `n1.spec/v1`、契約ケースの台本と期待値の分離 `n1.case/v1`、Run 結果 `n1.run/v1`、マニフェスト、DB スキーマ、内部 API、HTTP）。重なりと依存の確認をお願いしたい。
- **milestones §0 の暫定の扱い**（`layers.md` §0）。D1：生成は保存済み生成物の再生のみ（画面で区別）。D2：Day 5 の検収担当は実装と別の Opus サブエージェント、Astra は実装レビューのみ。D3：thinkpad-server（podman rootless）。D4：本リポジトリ。D5：12/24 18:00 材料、同夜判断。覆す場合は指示がほしい。
- **配備の常駐化（利用者の操作が必要）**：ヘッドレスの許可には `systemctl`・`loginctl`・環境変数の前置きがないため、アセンブラは `n1-web.service` を入れられない。常駐させるなら、L1 の `deploy/README.md` の手順（unit の配置、`systemctl --user enable --now n1-web`、`loginctl enable-linger ubuntu`）を手で実行するか、許可を足してほしい。デモの公開（外向き）は Day 5 の録画まででよい。
- **環境（参考）**：thinkpad-server に `uv`・`pip` がない。依存なしで進めるので判断は不要だが、入れる場合は `.claude/settings.json` の許可も合わせて見直す必要がある。
- **正本の欠落**：起動プロンプトが正本3番に挙げる `docs/design/neon-review-v1.2.1.md` がリポジトリにない。内容は Opus 最終レビューの照合から読み取れるので作業は止めていないが、追加してほしい。

## ログ
時刻は JST。
- 2026-12-22 09:00 Day 1 開始。設計 v1.2.1・Opus 最終レビュー・決定シート・milestones を読んだ。
- 09:0x `docs/plan/layers.md`・`docs/plan/interfaces.md` v1 を main に push（4363885）。P2-1 は「1テンプレート＝1変異＝YES/NO/witness の3台本、フォールバックはペア単位」と方針を決め、L0 に資産で確定させる。P2-2 は台本と期待値のファイル分離と構造化チャネルの分離を interfaces に入れた。P2-6 は Run 結果で「ケース単位の上限超過（outcome）」と「基盤障害（infra_error）」を分けて返す形にした（§5.1 への追記は Day 3 に承認を得る）。
- 09:0x L0（materials-author）と G1（holdout-sealer）を先に起動し、続けて L1（基盤の土台）と L2（隔離 PoC）を起動。L1・L2 には G2/G4 の期待値に依存しない作業だけを渡し、`materials/` を読まないよう指示した。L0 は最初の Bash がヘッドレスの許可で拒否されたため、1コマンドずつ・許可済みコマンドだけで再開させた。
- 09:0x **interfaces v1.1**：L1 が「`uv`・`pip` がこのPCにない」と報告。venv の pip はヘッドレスの許可外で拒否された（回り道はしない）。外部依存（FastAPI など）をやめ、標準ライブラリ（wsgiref・string.Template・hmac・unittest）だけで作るよう §8 を改訂した。6日の工程では依存なしの方が配備と再現が単純なので、このまま進める。
- 09:07 G1 封印（上表）。担当の報告では、陽性が1件だけの規則が F01・F08・F14 の3つあり、Day 5 の適合率・再現率の分母が小さい。封印後に追加すると「封印後の後出し」になるので、追加しない。
- 09:1x **Day 1 隔離 PoC を PASS（但し書きつき）と判定**。担当の報告を使わず、監督記録を直接読んだ。
  - CPU 超過（`while True: pass`、`--cpus=1`、`--ulimit cpu=2:3`）：終了 137、壁時計 3370 ms、`--rm` で回収済み。原因 `cpu`、上限、開始・終了時刻（UTC と JST）、イメージ digest が記録されている。
  - メモリ超過（96 MiB 上限で 8 MiB ずつ確保）：終了 137、223 ms、回収済み。項目は CPU と同じくそろっている。
  - 但し書き：rootless podman 4.9.3 では `OOMKilled` が常に false で、原因は「137＋監督は kill していない＋壁時計」からの推定（記録の `note` に推定と明記）。container 内の `memory.events` で `oom_kill=1` になることは別試験で確認済み。
  - Day 2 の L2 の受け入れ条件に次を加える。ハーネスが Run の終わりに `memory.events` と子の CPU 時間（rusage）を構造化チャネルへ出し、監督記録の原因を推定から実測に替える。
  - 範囲外の書き込み：`tests/__init__.py`（空）だけ。L1 の範囲とみなし、L1 と同じ空ファイルなので統合時の衝突はない。
- 09:2x **L1 の Day 1 分を受領**（PR #3）。アセンブラが `python3 tools/run_tests.py l1` を再実行し、71件 OK を確認。PR の変更ファイルはすべて L1 の範囲内。
  - interfaces の曖昧な点に、L1 は最小の追加で対応した。追記のみの例外2つ（`exam_versions` の承認メタデータと `quizzes.superseded_by` は、一度だけ書ける）。`snapshots` の `UNIQUE(attempt_id, phase)`。`evidence.commit(phase=…)`。`manifest.register`。`attempts.transition` の `response`。デモログインの `course`。`NotFound`／`Unauthenticated`。`rubric_amendments` の列（設計 §3.1 から決めた）。Day 2 にアセンブラが interfaces v1.2 へ取り込む。
  - 未了：配備 unit（`deploy/n1-web.service`）の thinkpad-server での起動、Google 認証の差し込み口。`.gitignore` がないため、`layers.md` で `.gitignore` を L1 の範囲に加え、Day 2 に L1 が足す。
- 09:3x **L0 の Day 1 分を受領**（PR #4）。G2/G4 の期待値を固定 commit `dd250d7` で凍結した。以後 `materials/expected/` は追記版でだけ変える。これで実装層は期待値に依存する作業へ進める（Day 2 から）。
  - 期待値は教師モデル（参照実装とは別の実装）から機械的に作った。参照実装はホストで実行していない。参照実装との一致は、Day 2 に L2 の隔離ワーカーで実測する。
  - P2-1 は L0 で確定した。1テンプレートは1変異、台本は YES/NO/witness の3本、フォールバックは YES/NO のペア単位、AST 変換は4種。P2-3 も確定した。M8 ① の分母は F01–F05 と F10–F14 で、N/A の F06–F09 は除く。本体が空のテストは「対応あり」に数えない。
  - G4 の5行：MUT-C2-A2-01（initial_value）、MUT-C1-A3-01（boundary）、MUT-C6-A4-01（exception）、MUT-SH-A5-01（order）、MUT-SH-A1-01（exception）。予備は MUT-SH-A7-01。
  - interfaces の不足を L0 が解釈で埋めた。例：p1_contract の `purpose: "P2P"`、表全体の指摘の位置 `start=end=0`、`InvalidDate`／`InvalidPeriod` の振り分け、例外を投げた `borrow` の bind は参照しない、追加フィールド `x_*` 4つ。Day 2 にアセンブラが追認して interfaces v1.2 に入れる。
  - 担当の報告では「資産の sha256 はファイルのバイト列」としていたが、G2 の各期待値は正準 JSON のハッシュだった（照合で一致を確認）。どの資産をどちらの方式でハッシュしたかは、Day 2 に `MANIFEST-ASSETS.json` と合わせて統一する。
- 09:10 G1 担当が holdout の文面を含む生成スクリプトを `/tmp/g1gen/` に残していた。実装担当が読める場所なので、アセンブラが中身を開かずに `~/sealed/n1-g1-gen/`（台帳のハッシュ対象外、`go-rwx`）へ移した。実装担当の誰かがそれ以前に `/tmp/g1gen/` を読んだ形跡は、Day 5 の検収でサブエージェントの記録から確かめる。
