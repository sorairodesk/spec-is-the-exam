# STATUS — The Spec Is the Exam

Opus アセンブラが終業時ごとに更新する。Duet はこのファイルを読んで進捗を報告する。

## 現在
- 日：Day 1（2026-12-22 火）
- 状態（12/22 12:3x 更新）：Day 2 の層（L1・L2・L3・L4・L6）の分は `integration` `c8b51b2` にそろい、l1 111・l2（実 podman）・l3 87（skip 1）・l4 43・l6 33 が全件 OK。Day 2 ゲートは **FAIL**（12:4x）。生成ガードと状態ごとの受入は PASS だが、契約実行が凍結の流れにつながっていなかった。接続を interfaces §9.6 で決め、L1（`runs.purpose`・`Config.runner_mode`・証拠要件）、L2（`contract_run` と偽の runner）、L3（凍結で `contract_run` を呼ぶ）に依頼した。3層がそろったら同じ検収を再実行して判定し直す。前倒しで Day 3 分を起動した：L4（変異2問：テンプレート検証・AST 変換4種・`build_quiz_pair`・Q1–Q3）、L3（M3 行列・`traceability.md`）、L5（新規、`layer/L5-grading`：Grade の算式・口頭の三点照合・READY／FINAL・Q4）。いずれも Opus の layer-implementer、base は `integration`。L2 の上限の見直し（Run 全体の CPU 超過と P2-6 の食い違い）は、§5.1 の追記（P2-6）が Duet／利用者に承認されてから着手する。L6 の Day 3 画面は L4・L5 の公開関数がそろってから起動する。以下は 12:1x の状態：自動レビューの指摘への修正は、G1（v2 で封印し直し）・L0（`97bfbab`）・L1（`a27ad67`）が完了し、L2 は Opus 担当が作業中（下の「自動レビュー」）。12:2x に統合ブランチ `integration`（main＋L0 `97bfbab`＋L1 `a27ad67`、L1 の unittest 102件 OK をアセンブラが確認）を作り、Day 2 の L3（仕様ゲート・生成、`layer/L3-specgate`）・L4（変更公開と予測、`layer/L4-change`）・L6（最小 UI、`layer/L6-ui`）を前倒しで起動した（いずれも Opus の layer-implementer、`integration` が base）。12:4x に L2 の修正（`6682dfb`）も受領して `integration`（`3e45d46`）に取り込み、L2 の Day 2 分（`n1.contracts` への切替、公開契約、参照実装による L0 契約ケースの隔離実測、dict の値の表現、P2-4 の前倒し）を Opus で起動した。修正が終わりしだい、Day 2 の層（L3・L4・L6）を前倒しで起動する（main `441d33d` の前倒しの指示）。以下は 10:00 時点の状態：Day 1 の作業は終了。L0・G1・L1・L2 の Day 1 分はすべて draft PR（#1〜#4、`review:astra`）になった。G1 封印・G2/G4 の期待値固定・隔離 PoC はいずれも PASS（隔離 PoC は但し書きつき）。配備 PoC（手動起動での永続確認）も PASS。残りは systemd での常駐化（利用者の操作が必要）と、12:00 の Duet 承認。

## ゲート
| ゲート | 結果（PASS／FAIL／未評価） | 証拠（SHA・ログ） |
|---|---|---|
| Day 1 隔離PoC（強制終了・回収） | PASS（但し書きつき：上限超過の**原因**は推定を含む。下記ログ） | PR #2（`layer/L2-isolation`）。監督記録 `~/n1-data/runs/poc-20261222T091050-{cpu,memory,memory-cgroup}/supervisor.json` をアセンブラが直接確認。イメージ digest `sha256:8742017639728845d54fc9389d4e0a38fa127ac7ace4a761dd9a9b6aa84af522`、上限 `L-2026.12.22-1` |
| Day 1 配備 PoC（永続ディスク） | PASS（手動起動。常駐化は未実施） | 09:3x アセンブラが thinkpad-server で L1（PR #3 の head）を `127.0.0.1:8765`、データ `~/n1-data` で起動。`/healthz` が `{"ok":true}`。学生でデモログインして草稿を保存（証拠 commit `fe85ab44c2b8aaeb2deff7b6221e17b84278d668`、状態 AUTHORING）。停止して再起動し、同じ cookie で同じ Attempt と草稿を読めた。証拠 commit は `~/n1-data/evidence.git` に残っている |
| G2/G4 期待値の実装前固定 | PASS（固定の記録として。参照実装との一致の実測は Day 2） | **訂正版（Day 5 の判定に使う）**：固定 commit `97bfbabc5d2a6eb9e5cd44d4cbfc8cf411cfd788`、鍵の版 `K-2026.12.22-2`、索引 `materials/expected/g2/index.v2.json`。アセンブラが確認：`dd250d7` からの `materials/expected/` の差分は追加13件だけ（`G2-Q*-quiz*.v2.json` 12件と `index.v2.json`）で、固定版の書き換えはない。v2 索引は 57件・ID 重複なし・正準 JSON のハッシュ不一致 0件。G4 は 5行のまま。以下は最初の固定：固定 commit `dd250d73a7a84b8a0a4ddd775e3a6f2dfbb52100`（`layer/L0-materials`、PR #4）。アセンブラが commit から直接確認：G2 は 57件（ゲート規則 42・クイズ 12・適格性 3、ID 重複なし）、57件すべてで index の sha256 と正準 JSON のハッシュが一致。G4 は 5行（Q2 合計 3）。台本 `materials/cases/` と期待値 `materials/expected/` は別ファイル |
| G1 封印 | **v2 を封印（PASS、Day 1 の封印記録として。G1 そのものの判定は Day 5）**。v1 は不採用（公開台帳に holdout の特徴が出ていた） | v2：台帳 commit `785c40e`（PR #1）。封印 2026-12-22T11:44:23+09:00、まとめのハッシュ `53fb1d59f57e4959768f1ceef63bdc798d388e6f849d259babc0bf9d65a8e467`（アセンブラが封印側の `SHA256SUMS` を sha256sum して一致を確認）、14ファイル、84判定（陽性31・陰性53）。全規則で陽性・陰性とも2件以上。公開台帳はハッシュ・件数・手順だけで、中身の特徴を含まないことをアセンブラが読んで確認。v1 の公開ハッシュとの文の重なりは0件。開発 fixture との照合は Day 5 に検収担当が行う。以下は v1 の記録（不採用）： | 台帳 commit `c6af3b46b5db4d01b0765cafb56df7c7bf23f2d6`（PR #1）。封印 2026-12-22T09:07:47+09:00、まとめのハッシュ `a25d14e8463b4638547816f22449027e9a67dbc7378195d20026c2b897fa9803`、14ファイル、6仕様×14規則＝84判定（陽性27・陰性54・na 3）。F01–F14 すべてに陽性・陰性あり |
| Day 2 状態ごとの受入 | **FAIL**（`c8b51b2`）。3項目のうち生成ガードは PASS、状態ごとの受入は PASS、契約実行は FAIL（アプリの流れにつながっていない）。接続を interfaces §9.6 で決め、L1・L2・L3 に依頼した | 実装と別の Opus 検収担当が `serve` を空きポートで起動し、学生・教授の2役で DRAFT〜REVISING を HTTP で通した（199行中 FAIL 2行。同じ1件を2つのモードで数えたもの）。結果 `/tmp/n1-d2-accept/results-20261222T123609.json`、スクリプト `/tmp/n1-d2-accept/accept_d2.py`。生成ガード：非所有 403、DRAFT・FROZEN・CHANGE_OPEN・予測前の REVISING は 409 で記録が増えない、冪等も効く、外部接続 0。正規の HTTP の生成は再生データが無く 503（未決のとおり）。契約実行：`run_suite`／`run_cases` を呼ぶのは `src/n1/runner/` の中だけで、凍結時の gate_run は仕様ゲートの記録。L2 単体では実 podman で一致している。FAIL の1件（凍結前の変更公開が 201）は、設計が禁じていないため許すと決めた（§9.6）|
| Day 3 縦の1本（DRAFT→FINAL） | 未評価 | |
| Day 4 事前期待値との一致 | 未評価 | |
| G1 / G2 / G4 / G6（Day 5） | 未評価 | |

## 層
| 層 | ブランチ | PR | 状態 | Astraレビュー |
|---|---|---|---|---|
| L0 教材資産 | `layer/L0-materials` | #4（draft） | Day 1 分と自動レビューの修正を完了（`97bfbab`）。期待値は訂正版で固定済み（上表） | 依頼中（`review:astra`） |
| G1 独立 | `layer/G1-holdout-ledger` | #1（draft） | 封印完了（holdout-sealer、別文脈） | 依頼中（`review:astra`） |
| L1 基盤 | `layer/L1-foundation` | #3（draft） | Day 1 分と自動レビューの修正（13件）を完了。head `a27ad67`、unittest 102件 OK（アセンブラが再実行して確認）。PR のファイルはすべて L1 の範囲内。thinkpad-server での常駐起動は未実施。追補 `43b3527`（デモの ExamVersion を L0 資産 `97bfbab` の正規の承認で作る、`manifest.ref_path` の公開）で l1 109件 OK。ただし `integration` に取り込むと、既定でデモが無効になるため他層のテストのログインが 404 になり、l3 38件・l6 27件・l4 1件が失敗。`integration` への push を止め、L1 に修正させた（`1d035ea`：既定でリポジトリの教材を使い、明示の指定でだけデモを止める。資産ハッシュの再計算を省き l1 は約7秒）。`integration`（`b0263f4`）で l1 111・l3 87（skip 1）・l6 30 が OK、l4 は 42 OK・1 FAIL（デモの版が未承認である前提のテスト。L4 に修正を依頼中）。interfaces §9.5 で追認。§9.6 の分（PR #12）：`e473d5a`（`runs.purpose`・`phase`、既存 DB の移行、`Config.runner_mode`、`serve --runner`）を `integration` `e23e5e9` に取り込み、l1 116・l3 87（skip 1）・l4 43・l6 33 が OK。凍結の証拠要件 `90d0dfe` は、入れると他層の凍結テスト 11件が 409 になるため、L3 の接続と同時に入れる | 依頼中（`review:astra`） |
| L2 隔離実行 | `layer/L2-isolation` | #2（draft） | Day 1 分と自動レビューの修正（16件）を完了。head `6682dfb`、実 podman で unittest 53件 OK・終了後のコンテナ 0（アセンブラが再実行して確認）。PR のファイルはすべて L2 の範囲内。Day 2 分を完了：head `dd039f2`、実 podman で unittest 60件 OK・終了後のコンテナ 0（アセンブラが再実行）。L0 の実ケースを参照実装で隔離実行し、p1_contract 採点 22/22・前提 8/8、C2・C1 は F2P 3/3・P2P 5/5、C6 は F2P 2/2・P2P 5/5 で不一致 0。公式の契約で提出物を上書き、`__pycache__` を除いたイメージ `n1-worker:d2b`、P2-4 前倒し。interfaces §9.5 で追認。未解決：Run 全体の CPU 30 秒を使い切ると infra_error になり P2-6（ケース単位の超過は fail）と食い違う（limits の見直しが要る）、承認済み manifest の契約を渡す形は未対応 | 依頼中（`review:astra`） |
| L3 仕様ゲート・生成 | `layer/L3-specgate` | #7（draft、base `integration`） | Day 2 分を完了。head `d0e7cf9`、unittest 78件 OK、G2 の F ルール 42/42 一致（アセンブラが再実行）。PR のファイルはすべて L3 の範囲内。REVISING での `require_prediction_fixed` も反映。`integration` に取り込み、本物の L4 と組み合わせて l3 78件 OK（skip 1）。interfaces §9.5 で追認。UI からの生成を記録とガードに通す公開関数 `n1.specgate.generate` を追加（PR #9、head `99fd256`、l3 87件 OK・skip 1、範囲内、`integration` に取り込み済み）。L6 がこの関数へ切り替え中。課題：本番の再生データの置き場所が未決（案 `materials/generation/replay/`、無ければ生成と凍結が 503）、L6 の生成が生成記録とガードを通らない、schema に仕様の一時保存と M1 下書きの場所がない（今は audit の payload） | 依頼中（`review:astra`） |
| L4 変更・変異 | `layer/L4-change` | #6（draft、base `integration`） | Day 2 分（公開と予測、M5）完了。head `d259f2b`、unittest 43件 OK（アセンブラが再実行して確認）。PR のファイルはすべて L4 の範囲内。G2 の C2・C1・C6 の適格＋影響集合の3件が期待値と一致（担当の報告、テスト `test_g2_elig_cases_match_expected` が通ることをアセンブラが確認）。変異（Day 3〜4）は未着手。追加 API は interfaces §9.4 で追認。デモの ExamVersion が未承認で公開が 409 になる件は L1 に、「なし」の明示の引数は L6 に戻した。`integration`（`d4ff449`）に取り込み、そこで l4 43件 OK。L1 のデモ承認に合わせたテストの書き換えと `materials.py` の公開 `ref_path` への切替（PR #10、head `b1eb694`、範囲内）を `integration`（`d07faff`）に取り込み、l1 111・l3 87（skip 1）・l4 43・l6 30 が全件 OK、l2 も実 podman で全件 OK（アセンブラが再実行） | 依頼中（`review:astra`） |
| L6 UI | `layer/L6-ui` | #5（draft、base `integration`） | Day 2 分（最小 UI）と L4 の形への追従を完了。head `0d0cc5e`、unittest 29件 OK（アセンブラが再実行して確認）。PR のファイルはすべて L6 の範囲内。「なし」の明示（`none_change`・`none_keep`）を L4 に渡し、変更票の案は予測の確定後だけ表示。`integration`（`d4ff449`）に取り込んだところ、l6 で1件 FAIL（`test_auto_detect_without_modules_is_not_connected`。L4 が無い前提のテストで、本物の L4 を検出するのは正しい動作）。テストの修正を L6 に戻し、修正 `4d0c160`（PR #8。PR #5 は head が integration に入ったため GitHub 上で merged 扱い）で l6 30件 OK。生成を L3 の `n1.specgate.generate` 経由に切り替えた（head `881cc15`、範囲内。M2 ガード・予測確定の確認・冪等・生成記録は L3 に任せ、未接続なら 503、再生であることと仕様 SHA・記録 ID を表示）。`integration`（`c8b51b2`）に取り込み、l1 111・l3 87（skip 1）・l4 43・l6 33 が全件 OK（アセンブラが再実行）。担当の `gh pr create` は権限で拒否され、head はすでに `integration` に入ったため、`881cc15` の PR はない（レビューは `integration` の差分 `d07faff..c8b51b2` で行う）。実際の再生データでの画面確認は未実施 | 依頼中（`review:astra`） |

## 自動レビュー（codex、PR #1〜#4、11:38 に確認）への対応
各 PR に自動レビュー（codex CLI、read-only）が付いた。アセンブラが設計と照合し、採否を決めて各層へ戻した。モデルは利用者の変更（main `441d33d`）に従い、全担当を Opus にした（前任の Sonnet は再開せず、新しい Opus を起動）。

| PR | 指摘 | アセンブラの判断 | 担当 |
|---|---|---|---|
| #1 G1 | P0×2・P1×2：公開台帳に holdout の保管パス、仕様ごとの欠陥構成、正規化文ハッシュ。非重複確認が構造化入力を含まない | **採用**。リポジトリは public で、履歴は消せない（force push 禁止）。v1 を不採用にし、新しい holdout（v2、各規則の陽性・陰性を2件以上）を独立文脈で作り直す。台帳はハッシュと件数だけにする。文と構造化入力の照合一覧は封印側に置き、Day 5 に検収担当が開発 fixture と照合する | holdout-sealer（Opus） |
| #2 L2 | P0×4・P1×10・P2×1 | P2（`tests/__init__.py`）以外を**すべて採用**。特に P0：学生コードとケース進行が同じプロセス、Run 全体の CPU 上限なし（設計 §3.2 で必須）、提出コードの書き換え、kill 失敗時に回収されない | layer-implementer（Opus） |
| #3 L1 | P0×3・P1×7・P2×1 | **すべて採用**。P0 の「任意のコースに教授として入れる」は、アセンブラが interfaces v1.2 で追認した `course=` が原因。§9.1 で撤回し、同じセッション内のロール切替 `/demo/switch` に替えた（main `5bdde6b`） | layer-implementer（Opus） |
| #4 L0 | P0×2・P1×6・P2×1 | **すべて採用**。P0：P1 契約点の分母に初期化8件（設計 §2.1・§6 で除外と確認）、公開ルーブリックに YES/NO の構成。固定版は書き換えず、訂正は**追記版**の鍵で行う。L5（採点）は未着手なので、訂正版も実装前の固定になる | materials-author（Opus） |

ゲートへの影響：
- **Day 1 隔離 PoC** は、Day 1 の基準（上限超過の worker の強制終了・回収）を満たしたので PASS のまま。設計 §3.2 の隔離要件の P0 4件は `6682dfb` で直り、攻撃側の学生コードによる回帰テストをアセンブラが実 podman で再実行して通ることを確かめた（例：Run 全体の CPU 超過は 30.2 秒で `cgroup.kill`、`/proc/1` の読み取りは拒否、提出コードの書き換えは拒否）。残る弱点：学生が自分のケースを missing にできる経路（L2 の報告書「残る課題」、Day 2 で対応を依頼）。
- **G2/G4 の実装前固定**は、訂正した追記版 `97bfbab`（鍵 `K-2026.12.22-2`）で記録した（上表）。G2/G4 の Day 5 の判定には訂正版を使う。
- L0 の修正の要点（担当の報告。アセンブラが確かめたのは上表の2点だけ）：P1 契約点の分母を4操作の22件にし、初期化 `P1-INIT-01..08` を分けた。公開物を `materials/public/`、職員用を `materials/staff/` に分け、公開側のクイズ名を `quiz_slot_1`／`quiz_slot_2` にした。`materials/public/library_contract.py`（library-contract/2）から C6 の手がかりを除いた（旧 `materials/library_contract.py` はそのまま）。MUT-SH-A5-01 に O9 を足し、Q3 の正解を O7,O8 から O7,O9 に直した（G4 は影響なし）。Q4 クイズ2 の点を訂正。固定資産の上書きを `write_frozen` で防ぐ。F06 の NFKC を文字列全体に適用（G2 の F06 は変わらず）。正準化の CRLF の扱いをキーにも適用。ハッシュの方式を `x_hash_basis` で統一（正準 225件、バイト 17件）。
- L1 の修正（`a27ad67`）：`/demo/login` は呼ぶたびに新しい合成コースを作り、`/demo/switch` で同じコースの中だけロールを切り替える。ほかに、初稿の検証、承認時の資産検証と `git:` への固定、冪等の記録への実行者と操作の追加、遷移ごとの証拠の確認（`EVIDENCE_REQUIREMENTS`。アセンブラが設計 §3.2 の表と照合した）、REPLACE による差し替えの防止、git の ref を DB の確定後に張る順序、鍵ファイルの検査、`StateDirectory`、入力の上限、`.gitignore` を直した。追加の API は interfaces §9.1 で追認した。L1 が範囲外として挙げた L0 の2点（`canonical.py` の CRLF の順序、manifest の項目ごとの `x_hash_basis`）は、L0 の訂正版 `97bfbab` ですでに直っていることをアセンブラが確かめた。`item_id` の表記は L0 側（`materials/` からの相対パス）に合わせた。残り：既存 DB にトリガーの変更が入らない（本番 DB はまだない）、既存の `data_dir` の権限を検査しない。
- L0 からの引き継ぎ：L2・L5 は契約を `materials/public/library_contract.py` に切り替える。L7 は L1 の正準化と L0 の正準化（キーの改行も正規化）が一致するか確かめる。新しい `x_` フィールドは interfaces §9.2 で追認した。

## 判断が必要なこと
- **G1 v1 の公開（報告）**：リポジトリが public で、G1 v1 の台帳（欠陥構成と正規化文ハッシュ）が GitHub の履歴に残る。v2 で作り直すので判断は不要だが、記録として報告する。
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
