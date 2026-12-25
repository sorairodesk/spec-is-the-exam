# 層の分け方 v1（Opus アセンブラ、2026-12-22 Day 1）

正本は設計 v1.2.1（以下「設計」）。たたき台は `milestones.md` §1。層の間の取り決め（型・スキーマ・内部 API）は `interfaces.md` に固定する。本書と食い違うときは設計を優先し、`interfaces.md` を変えるときは `STATUS.md` のログに理由を残す。

## 0. 開始前の未決事項（milestones §0）の扱い

| # | 扱い（Day 1 の暫定。Duet／ユーザーが覆せる） |
|---|---|
| D1 生成経路 | API クレジット枯渇のため、製品のコード生成は既定で「保存済み生成物の再生」とし、画面に再生であることを表示する（設計 §8 G6、附表「版と再生」）。生成は `GenerationProvider` の裏に置き、Claude API を呼ぶ実装は今回は作らない（`interfaces.md` §7）。 |
| D2 役割 | 教材担当＝`materials-author`（Opus、`src/` を読まない別文脈）。G1 独立担当＝`holdout-sealer`（Opus、`src/`・辞書・開発 fixture を読まない別文脈）。実装担当＝`layer-implementer`（Opus、層ごとに別文脈）。2026-12-22 11:00 に利用者の変更（main `441d33d`）で Sonnet から Opus に替えた。同日 15:46 に利用者の承認（main `a055296`）で、実装・教材・封印の3担当を Sonnet に戻した。アセンブラ、検収、最終ゲート、予備レビューは Opus のまま。Day 5 の検収担当は、実装した文脈と別の Opus サブエージェントにする。Astra は実装レビューで、検収の判定はしない。 |
| D3 配備先 | 常時起動の Linux サーバー（podman 4.9.3、rootless、cgroup v2）。Day 1 に L2 が永続ディスク・隔離・強制終了を実測する。不合格なら設計 §9 の縮退分岐を STATUS に記録する。 |
| D4 リポジトリ | `sorairodesk/spec-is-the-exam`（本リポジトリ）。 |
| D5 A案判断 | 12/24 18:00 に材料を STATUS.md へ書き、同日夜にユーザーが判断する。 |

## 1. 層と書いてよいパス（排他）

ここに書いたパス以外へは書かない。他層のパスの変更が必要なら、変えずにアセンブラへ報告する。`tests/` は層ごとに分ける。

| 層 | 範囲 | 書いてよいパス | 読む設計の節 | 依存 |
|---|---|---|---|---|
| L0 教材資産 | `library_contract.py`、R/AC/操作ID台帳、C2/C1/C6 カード、配点・正解鍵、参照実装（P1 と各カード後）、契約ケース（F2P/P2P）、MutationTemplate、口頭バリアント、F06 曖昧語辞書 v1・規則版、M8① 適用規則 ID、開発 fixture 3件、G2 57件・G4 5行の期待値 | `materials/`（ただし `materials/g1-ledger.md` を除く） | §2・§3.1・§4（規則の定義）・§5・§5.1・§6・§8 G2/G4 | なし（最初に走る） |
| G1 独立 | holdout の作成と封印、台帳 | `materials/g1-ledger.md` のみ。本体は `~/sealed/n1-g1/`（リポジトリ外） | §2.2 C6、§4 F01–F14、§8 G1、`interfaces.md` §2（仕様文書の形式） | なし。`src/`・`materials/` の他ファイルを読まない |
| L1 基盤 | `pyproject.toml`、テスト実行器 `tools/run_tests.py`、`n1.contracts`（`interfaces.md` の型の実体）、SQLite スキーマ、indexレス Git 証拠保存、正規 JSON・マニフェスト・ExamVersion、状態機械・冪等・401/403/409/422、認証（合成デモログイン。Google は差し込み口だけ）、Web アプリの土台とルーター登録、配備スクリプト | `pyproject.toml`、`tools/run_tests.py`、`src/n1/__init__.py`、`src/n1/contracts/`、`src/n1/core/`、`src/n1/api/`（`routes_*.py` は各層。下の注）、`deploy/`、`tests/l1/`、`.gitignore`、`tests/__init__.py`（空。L2 が同じ空ファイルを先に置いたのは追認） | §3・§3.1・§3.2 | `interfaces.md` |
| L2 隔離実行 | worker イメージ、監督、資源上限と強制終了・回収、ケースごとの子プロセス、構造化結果チャネル、Run 記録、契約ケースの実行と F2P/P2P 判定、M4 用の元版／変異版の並行 Run | `src/n1/runner/`、`runner/`（Containerfile・worker 内ハーネス）、`tests/l2/`、`docs/reports/isolation-poc-*.md` | §3.2（安全と再現性・隔離）・§5 前半（F2P/P2P）、レビュー P2-2・P2-6 | L1 の `n1.contracts`・`core.db`、L0 の `library_contract.py` と契約ケース |
| L3 仕様ゲート・生成 | 仕様文書の解析、F01–F14、M1 判断ログ、M2 生成ガード、M7 表示、M3 行列（AST 突合）、`traceability.md` 再生成、`GenerationProvider`（再生） | `src/n1/specgate/`、`src/n1/generation/`、`src/n1/api/routes_spec.py`、`tests/l3/` | §4・§3.2（生成の許可）・§8 G2（F01–14 の42件） | L0 の辞書・規則版・開発 fixture、L1 |
| L4 変更・変異 | 変更公開・閲覧記録、影響予測と M5 採点、MutationTemplate の検証、AST 変換4種、witness、参照フォールバックと `fallback_reason`、Quiz と Q1–Q3 採点 | `src/n1/change/`、`src/n1/mutation/`、`src/n1/api/routes_change.py`、`tests/l4/` | §2.2・§5・§5.1、P2-1・P2-6 | L0・L1・L2 |
| L5 採点・診断 | Grade と各枠の算式（有理数）、口頭記録と三点照合、M8①②、M9 分類・バッチ・抽選、RubricAmendment と再計算 | `src/n1/grading/`、`src/n1/api/routes_grading.py`、`tests/l5/` | §3.1（別解）・§6・§6.1・§6.2、P2-3・P2-7・P3-4・P3-7 | L0・L1・L2・L3・L4（L2・L3 は 12/22 15:46 の利用者の承認で追認） |
| L6 UI | 学生画面・教授画面（最小 UI）、テンプレートと静的ファイル | `src/n1/web/`、`src/n1/api/routes_ui.py`、`src/n1/api/ui/`、`src/n1/booking/`、`src/n1/core/schema.d/40-booking.sql`、`tests/l6/` | §3.2（画面）・§4 M3 表示・§5.1 表示・§6.2 表示 | L1・L3〜L5 の service |
| L6-UI0 画面の土台（12/22 追加） | 色と部品の CSS、ページの枠、部品、文言の置き場、画面ごとのファイル分け（`ui.md` §2 の U0） | `src/n1/web/`、`src/n1/api/routes_ui.py`、`src/n1/api/ui/`（新設）、`tests/l6/` | `ui.md` 全体、§3.2（画面） | L1・L3〜L5 の service。U0 のあいだ、旧 L6 は `src/n1/web/`・`routes_ui.py` を書かない |
| L7 検収 | G1 開封、G2 57件・G4 5行・G6 と附表の実行器と結果表 | `acceptance/`、`docs/reports/acceptance-*.md` | §8 | 全層。Day 5 に実装と別の担当が走らせる |

注：`src/n1/api/app.py`・`deps.py`・`errors.py` は L1。各層の HTTP は自分の `routes_*.py` に書き、L1 の `app.py` がモジュール名の一覧から読み込む（`interfaces.md` §8）。DB のスキーマ（`src/n1/core/schema.sql`）は L1 だけが書く。機能ごとの表（`src/n1/core/schema.d/<番号>-<名前>.sql`）は、その機能の層が自分のファイルだけを書く（`ui.md` §6）。列の追加が要る層は、アセンブラに報告し、アセンブラが `interfaces.md` を改訂して L1 に戻す。

## 2. 共通の決まり（全層のプロンプトに入れる）

- 作業ブランチは `layer/<ID>-<短い名前>`。worktree は `~/Projects/worktrees/spec-is-the-exam/<ID>/` に作る（共有の checkout `~/work/spec-is-the-exam` でブランチを切り替えない）。
- commit メッセージは `prefix: 日本語の説明`。ツールの署名行（Co-Authored-By など）を付けない。PR 本文にも「Generated with Claude Code」を付けない。
- PR は draft で作り、`review:astra` ラベルを付け、本文に層 ID・設計の節・受け入れ条件・テスト結果を書く。この段階では main にマージしない。統合は `integration` ブランチでアセンブラが行う。
- Claude API を呼ばない。`~/sealed/` を読まない。`materials/expected/` を書き換えない（L0 の追記版を除く）。学生コード（参照実装・fixture の `library_submission.py` を含む）をホストで import / exec しない。
- 期待値を後から書き換えてテストを通さない。失敗は失敗として報告する。
- Python 3.12 の標準ライブラリだけを使う（外部依存なし。`interfaces.md` §8 v1.1）。テストは `unittest`、実行は `python3 tools/run_tests.py <層>`。`pyproject.toml` と `tools/run_tests.py` は L1 が書く。
- ヘッドレス実行の Bash は、1回に1コマンド・許可済みの先頭コマンド（`git -C`、`python3`、`gh pr`、`ls`、`mkdir`、`sha256sum`、`chmod`、`date`、`cat`、`podman`）だけ。`&&`・`;`・パイプ・リダイレクト・`cd`・環境変数の前置きは拒否される。拒否されたら回り道をせず報告する。

## 3. Day ごとの割当（JST）

| 日 | 起動する層 | その日の受け入れ条件 |
|---|---|---|
| Day 1（12/22） | L0、G1、L1（土台）、L2（隔離 PoC） | L0：G2 57件・G4 5行の期待値と契約ケースを commit し SHA を報告。G1：封印と台帳。L1：`n1.contracts`、スキーマ、正規 JSON、Git 証拠保存、2ロールのデモログインと初稿保存（DRAFT→AUTHORING）。L2：配備先でダミー隔離テスト1件成功、CPU 超過とメモリ超過の worker が強制終了・回収されたことを監督記録（原因・上限・時刻・イメージ digest・終了・回収）で確認。 |
| Day 2（12/23） | L1（状態機械の残り）、L2（F2P/P2P 隔離実行、P2-4 前倒し）、L3、L4（公開と予測）、L6（最小 UI） | サーバーの生成ガード、契約の隔離実行、状態ごとの受入（DRAFT〜REVISING）。 |
| Day 3（12/24） | L4（変異2問）、L5（口頭・READY・FINAL）、L6、L3（行列） | 合成 C2 を学生・教授の両役で DRAFT→FINAL まで通す。18:00 に A案材料を STATUS へ。P2-6 の §5.1 への追記は 12/23 22:00 に承認済みで、L4 に実装する。 |
| Day 4（12/25） | L4（witness、3種の fallback_reason）、L5（M8/M9・再採点）、L2（障害の負例） | 全ケースを事前期待値と比較。 |
| Day 5（12/26） | L7（実装と別の Opus 検収担当） | G1 開封、G2 57/57、G4 5/5、G6＋附表。 |
| Day 6（12/27） | アセンブラが最終ゲート | 正午に凍結、G1/G2/G4/G6 の個別判定。 |

## 4. G2 57件の担当の対応

| 区分 | 件数 | 期待値の作成 | 実装 | 実行（Day 5） |
|---|---|---|---|---|
| F01–F14 × 開発 fixture 3 | 42 | L0 | L3 | L7 |
| Q1–Q4 × 固定 quiz 3 | 12 | L0 | L4（Q1–Q3）・L5（Q4 の人手点の取り込みと計算） | L7 |
| C2/C1/C6 の適格＋影響集合 | 3 | L0 | L4 | L7 |

G4 5行：期待値 L0、実装 L4（変換・witness）と L2（隔離 Run）、実行 L7（隔離 CLI）。

## 5. 12/23 の修正の回の割当（排他。§1 より優先）

自動レビュー（#27〜#57）の指摘を直す。採否は `interfaces.md` §9.14。各担当は `integration` から新しいブランチを切り、draft の PR を `integration` に出す。

| 担当 | ブランチ | 書いてよいパス |
|---|---|---|
| L1 | `layer/L1-review-fix` | `src/n1/core/db.py`、`src/n1/api/multipart.py`、`tests/l1/` |
| L3 | `layer/L3-review-fix` | `src/n1/specgate/`（`decisions.py` を除く）、`src/n1/api/routes_spec.py`、`tests/l3/` |
| L4 | `layer/L4-review-fix` | `src/n1/change/`、`src/n1/specgate/decisions.py`、`src/n1/core/attempts.py`（変更票の条件だけ）、`tests/l4/` |
| L5 | `layer/L5-review-fix` | `src/n1/grading/`、`src/n1/api/routes_grading.py`、`src/n1/api/routes_change.py`（予測の採点の表示だけ）、`src/n1/core/schema.d/` の L5 のファイル、`tests/l5/` |
| L6 学生 | `layer/L6-review-fix-student` | `src/n1/web/pages/{student,submit,booking}_*.py`、`src/n1/api/ui/{student,submit,booking}_*.py`、`src/n1/web/strings_{student,submit,booking}.py`、`src/n1/web/static/parts/{student,submit,booking}*.css`、`src/n1/booking/`、`src/n1/core/schema.d/40-booking.sql`、`tests/l6/{student,submit,booking}/` |
| L6 教授 | `layer/L6-review-fix-prof` | `src/n1/web/`・`src/n1/api/ui/`・`tests/l6/` のうち、L6 学生のパスを除いた残り |
| L2 | `layer/L2-load-flake`（#56 の続き） | `src/n1/runner/`、`tests/l2/` |
| L0 | `layer/L0-proposals-guard` | `materials/tools/build_proposals.py` と、それが読む本文ハッシュの固定ファイル |
| L7（Opus） | `layer/L7-acceptance`（#53 の続き） | `acceptance/`、`docs/reports/acceptance-*.md` |

## 6. 12/23 午後の修正の回の割当（排他。§1・§5 より優先）

朝の修正（#53・#56・#58〜#64）に付いた自動レビューの指摘を直す。採否は `interfaces.md` §9.15。#56 のほかは `integration`（`4f083fe`）から新しいブランチを切り、draft の PR を `integration` に出す。

| 担当 | ブランチ | 書いてよいパス |
|---|---|---|
| L0・L1・L4（1担当） | `layer/L1-review-fix2` | `materials/tools/build_proposals.py`、`src/n1/core/db.py`、`src/n1/core/schema.d/README.md`、`tests/l1/`、`src/n1/change/`、`tests/l4/` |
| L3 | `layer/L3-review-fix2` | `src/n1/specgate/`（`decisions.py` を除く）、`src/n1/api/routes_spec.py`、`tests/l3/` |
| L5 | `layer/L5-review-fix2` | `src/n1/grading/`、`src/n1/api/routes_grading.py`、`src/n1/core/schema.d/` の L5 のファイル、`tests/l5/` |
| L6（学生・教授・予約を1担当） | `layer/L6-review-fix2` | `src/n1/web/`、`src/n1/api/ui/`、`src/n1/booking/`、`tests/l6/` |
| L2 | `layer/L2-load-flake`（#56 の続き。12/23 15:10 に承認済み。`integration` に取り込む） | `src/n1/runner/`、`tests/l2/` |
| L7（Opus） | `layer/L7-review-fix2` | `acceptance/`、`docs/reports/acceptance-*.md` |

podman を使うテストは L2 だけが回す。L7 は自己テストまでとし、試運転は修正の統合後に別に行う。

上の修正を統合したあとの追加（`766aeb1` から切る。仕様は `interfaces.md` §9.16）。

| 担当 | ブランチ | 書いてよいパス |
|---|---|---|
| L5・L6（1担当、Sonnet） | `layer/L5-m9-readings` | `src/n1/grading/readings.py`、`src/n1/grading/machine.py`（D3 の読み出しだけ）、`src/n1/core/schema.d/70-readings.sql`、`src/n1/web/`、`src/n1/api/ui/`、`tests/l5/`、`tests/l6/` |

M9 の統合後の追加（`3cd77b5` から切る。仕様は `interfaces.md` §9.17）。

| 担当 | ブランチ | 書いてよいパス |
|---|---|---|
| L3・L6（1担当、Sonnet） | `layer/L3-p1-compare` | `src/n1/specgate/service.py`、`src/n1/api/`（P1 側の Run を学生に出さない処理に限る）、`src/n1/web/`、`tests/l3/`、`tests/l5/`（比較の読み出しのテストの追加だけ）、`tests/l6/` |
| L7（Opus、実装とは別） | `layer/L7-p1-compare` | `acceptance/` |

利用者の決定（12/23 15:10）を受けた検収の実行器の修正（完了。#74）。

| 担当 | ブランチ | 書いてよいパス |
|---|---|---|
| L7（Opus、実装とは別） | `layer/L7-decisions` | `acceptance/` |

## 7. 12/23 夜の修正の回の割当（排他。§1・§5・§6 より優先）

#56・#65〜#74 に付いた自動レビューの指摘を直す。採否は `interfaces.md` §9.18。各担当は最新の `integration` から新しいブランチを切り、draft の PR を `integration` に出す。

| 担当 | ブランチ | 書いてよいパス |
|---|---|---|
| L0（Sonnet） | `layer/L0-proposals-guard2` | `materials/tools/build_proposals.py` と、そのテスト |
| L2（Sonnet） | `layer/L2-review-fix3` | `src/n1/runner/`、`tests/l2/` |
| L3（Sonnet） | `layer/L3-review-fix3` | `src/n1/specgate/`（`decisions.py` を除く）、`tests/l3/` |
| L5・L6（1担当、Sonnet） | `layer/L6-review-fix3` | `src/n1/grading/readings.py`、`tests/l5/`（読了と D2 のテストだけ）、`src/n1/web/`、`src/n1/api/ui/`、`tests/l6/` |
| L7（Opus、実装とは別） | `layer/L7-review-fix3` | `acceptance/` |

podman を使うテストは L2 だけが回す。L7 は自己テストまでとし、試運転は統合のあとに行う。

## 8. 12/23 22時からの回の割当（排他。§1・§5〜§7 より優先）

#75〜#79 に付いた自動レビューの指摘を直し、利用者の決定（P2-6 の分類、空の提出）を実装する。採否と口は `interfaces.md` §9.19。各担当は最新の `integration` から新しいブランチを切り、draft の PR を `integration` に出す。

| 担当 | ブランチ | 書いてよいパス |
|---|---|---|
| L0・L2（1担当、Sonnet） | `layer/L0-review-fix4` | `materials/tools/build_proposals.py` と、そのテスト（`tests/l1/` の該当ファイル）、`tests/l2/test_retry.py` |
| L3（Sonnet） | `layer/L3-review-fix4` | `src/n1/specgate/`（`decisions.py` を除く）、`tests/l3/` |
| L4（Sonnet） | `layer/L4-p2-6` | `src/n1/mutation/`、`tests/l4/` |
| L5・L6（1担当、Sonnet） | `layer/L6-review-fix4` | `src/n1/web/`、`src/n1/api/ui/`、`tests/l5/test_v2_e2e.py`、`tests/l6/` |
| L7（Opus、実装とは別） | `layer/L7-review-fix4` | `acceptance/` |

podman を使うテストは L4 だけが回す。L7 は自己テストまでとし、試運転は統合のあとに行う。

## 9. 12/24 朝の修正の回の割当（排他。§1・§5〜§8 より優先）

#80〜#84 に付いた自動レビューの指摘を直す。採否は `interfaces.md` §9.20。各担当は最新の `integration` から新しいブランチを切り、draft の PR を `integration` に出す。

| 担当 | ブランチ | 書いてよいパス |
|---|---|---|
| L3（Sonnet） | `layer/L3-review-fix5` | `src/n1/specgate/trace_matrix.py`、`tests/l3/` |
| L4・L2（1担当、Sonnet） | `layer/L4-review-fix5` | `src/n1/mutation/`、`tests/l4/`、`tests/l2/test_retry.py` |
| L6（Sonnet） | `layer/L6-review-fix5` | `src/n1/web/`、`src/n1/api/ui/`、`tests/l6/` |
| L7（Opus、実装とは別） | `layer/L7-review-fix5` | `acceptance/` |

podman を使うテストは L4・L2 の担当だけが回す。L7 は自己テストまでとし、試運転は統合のあとに行う。

## 10. 12/24 午後の回の割当（排他。§1・§5〜§9 より優先）

#85・#86 に付いた自動レビューの指摘を直す（採否は `interfaces.md` §9.21）。あわせて、附表の「主張」（G6-T8）と提出に要る README の初稿を作る。各担当は最新の `integration` から新しいブランチを切り、draft の PR を `integration` に出す。

| 担当 | ブランチ | 書いてよいパス |
|---|---|---|
| L3（Sonnet） | `layer/L3-review-fix6` | `src/n1/specgate/trace_matrix.py`、`tests/l3/` |
| L7（Opus、実装とは別） | `layer/L7-review-fix6` | `acceptance/` |
| README（Sonnet） | `docs/readme` | `README.md` |

podman を使うテストは、統合のあとにアセンブラが回す。

## 11. 12/25 朝の回の割当（排他。§1・§5〜§10 より優先）

#92〜#95 に付いた自動レビューの指摘を直す（採否は `interfaces.md` §9.23）。各担当は最新の `integration` から新しいブランチを切り、draft の PR を `integration` に出す。

| 担当 | ブランチ | 書いてよいパス |
|---|---|---|
| L3（Sonnet） | `layer/L3-review-fix8` | `src/n1/specgate/trace_matrix.py`、`tests/l3/` |
| L7（Sonnet、製品の実装とは別） | `layer/L7-review-fix8` | `acceptance/` |
| README（Sonnet） | `docs/readme-mktemp` | `README.md` |

実 podman を動かすのは、L7 の `acceptance/preflight.py` の確認だけにする。ほかの podman のテストと試運転は、統合のあとにアセンブラが回す。
