# L0 教材資産（教員用）

ForgeHacks N1「The Spec Is the Exam」の教材資産をまとめた層である。実装より先に作って固定した。この README は教員用（staff）で、学生には配らない。学生に配る教材の一覧は `public/README.md` にある。

## C7「延滞料の導入」の追補（鍵の版 K-2026.12.27-1）

変更カード C7 の資産を `tools/build_v4.py` で足した。変更後に借りた本は、期限から3日までの遅れを0円とし、4日目から1日100円、1冊1,000円を上限とする。初期化で受け取った貸出は、変更前からの貸出として0円のままにする。

- C7 は教授が明示して選ぶカードで、自動採択の列に入れない（列は C2、C1、C6 のまま）。
- C7 の台本と期待値は G2 の57件とは別に数える。`expected/` には何も足さない。
- 期待値は `c7/expected/cases/` に置く。`cases/index.v3.json` の C7 の項目は `expected` にこの場所を持つ。`expected` のない項目は、従来どおり `expected/cases/` を読む。
- ほかに、参照実装 `reference/c7/`、台帳の追補 `ledger/c7.json`、変異テンプレート `mutation/templates/MUT-C7-A3-01.json` と `mutation/q3-pool-c7.json`、口頭の問題集の追補 `oral/c7.json`、デモの仕様と再生データを足した。`c7/` を含め、どれも staff 扱いである。

## 実装前の固定と鍵の版

| 鍵の版 | 固定 commit | 内容 |
| --- | --- | --- |
| K-2026.12.22-1 | `dd250d73a7a84b8a0a4ddd775e3a6f2dfbb52100` | Day 1 の初版。G2 57件、G4 5行、台本、変異テンプレート |
| K-2026.12.22-2 | `97bfbab` | PR #4 の自動レビューへの訂正版。旧版のファイルは残し、`*.v2.json` などを足した |
| K-2026.12.22-3 | この版を足した commit（PR の本文に記載） | Day 3 の追補。変異テンプレートの枠の並び順（`*.v3.json`）、デモの再生データ、デモの P2 仕様を足した |

`expected/` の既存ファイルは書き換えない。直すときは新しい版のファイルを足す。生成器（`tools/build_assets.py`・`tools/build_v2.py`・`tools/build_v3.py`）は、既にあるファイルへ違う内容を書こうとすると `FrozenAssetError` で止まる。版ごとの変更と理由は `CHANGELOG.md` にある。

### ファイルの鍵の版と全体の鍵の版

各ファイルの `answer_key_version` は、そのファイルを出した版、または最後に中身を変えた版である。いま有効な鍵の版は `MANIFEST-ASSETS.json` のトップレベルの `answer_key_version` で決まる。そのため、たとえば `expected/g4/g4.json` は中身を変えていないので K-2026.12.22-1 を名乗り、テンプレートは `*.v3.json` が K-2026.12.22-3 を名乗る。この食い違いは意図したもので、誤りではない。

読む側は版の一致を求めず、次の2つを確かめる。

1. ファイルの版（マニフェストの各項目の `x_issued_in_key`）が、トップレベルの `answer_key_version` 以下であること。
2. ファイルの sha256 が、マニフェストの項目と一致すること。

## 現行の版の置き場所

| パス | 内容 | 公開区分 |
| --- | --- | --- |
| `public/library_contract.py` | 型、例外階層、契約テスト ID 22件（`CONTRACT_TEST_IDS`）、前提検証 ID 8件（`PRECONDITION_TEST_IDS`） | public |
| `public/rubric.json` | 学生向けの採点基準。配点と採点軸だけ | public |
| `public/README.md` | 学生に配る教材の一覧 | public |
| `rules/` | `ruleset.json`（F01〜F14）、`ambiguity-dict.json`、`m8-rules.json` | public |
| `fixtures/dev/` | 開発用の仕様3件 | public |
| `cases/p1_contract/` | P1 契約の台本30本（22件は採点、8件は前提検証） | public |
| `staff/rubric-internal.json` | 教員用の採点基準。変異クイズの内部構成を含む | staff |
| `ledger/teacher-ledger.json` | R1〜R5、A1〜A9、OP-* の台帳と、カードごとの変更鍵・維持鍵 | staff |
| `cards/C2.json` `C1.json` `C6.json` | 変更カード（変更点、不変条件、選択肢3つ、適格性 i〜iv） | staff |
| `reference/p1\|c2\|c1\|c6/` | 参照実装。ホストでは import も実行もしない | staff |
| `cases/<suite>/`、`cases/index.v2.json` | 台本（p1_contract 30、c2 8、c1 8、c6 7、mutation 18。計71本）と索引 | staff（p1_contract を除く） |
| `expected/cases/<suite>/` | 台本ごとの期待値 | staff |
| `expected/g2/index.v2.json` | G2 の57件の最新版の一覧 | staff |
| `expected/g4/g4.json` | G4 の5行 | staff |
| `mutation/templates/*.v3.json`、`mutation/q3-pool.v2.json` | 変異テンプレート6件（枠の並び順 `slot_order` を含む）と Q3 の候補プール | staff |
| `generation/replay/*.json` | デモ用の再生データ（`n1.replay/v1`）。保存済みの生成物で、Claude API は呼ばない | staff |
| `fixtures/demo/spec-c2-p2.json` | デモの合成 C2 の P2 仕様 | staff |
| `fixtures/quiz/quiz-*.v2.json` | 固定クイズ3件の模擬回答 | staff |
| `oral/oral-bank.v2.json` | 口頭試問の問題集 | staff |
| `tools/` | 正準 JSON、教師モデル、F 規則のオラクル、生成器、マニフェスト | staff |
| `MANIFEST-ASSETS.json` | 現行の資産の sha256、ハッシュの方式、公開区分。旧版は `x_superseded` | staff |

旧版（`library_contract.py`、`grading/rubric.json`、`*.json` や `*.v2.json` のうち新しい版で置き換えたもの）は固定の記録として残している。旧版は staff 扱いで、学生に配らない。

## P1 契約の分母（指摘1）

`init_library` は設計 §2.1 で採点用とされ、4つの公開操作に含まれない。そこで「P1 契約 10」の分母は4操作の22件とし、初期化の8件（`P1-INIT-01`〜`08`）は前提検証として分けた。ID の一覧は `public/library_contract.py`、`cases/index.v2.json`、両方のルーブリックで同じである。台本と期待値のファイルは初版のまま使う。

## G2 の内訳（57件）

- ゲート規則 42件：F01〜F14 を開発用の仕様3件に当てた `G2-Fxx-dev1..3`。初版のまま。
- クイズ項目 12件：`G2-Q1..Q4-quiz1..3`。K-2026.12.22-2 の `*.v2.json` が現行。
- 変更集合の適格性 3件：`G2-ELIG-C2`、`G2-ELIG-C1`、`G2-ELIG-C6`。初版のまま。

`expected/g2/index.v2.json` の各 sha256 は、ファイルを正準 JSON にしたもののハッシュで、`MANIFEST-ASSETS.json` の値と一致する。

## G4 の5行

変異テンプレート MUT-C2-A2-01、MUT-C1-A3-01、MUT-C6-A4-01、MUT-SH-A5-01、MUT-SH-A1-01 に対応する。Q2（変異版の出力を答える問い）の採点は 1/0/1/1/0 で、合計は3である。G4 は Q2 と YES の台本だけを使うので、K-2026.12.22-2 の訂正（Q3 の許容、Q4 の採点例）の影響を受けない。`tools/build_v2.py` が v2 のテンプレートで照合している。

## P2-1：YES/NO ペアの構成とフォールバック単位

- 1テンプレートは1変異で、台本は YES、NO、witness の3本。
- YES と NO は1組のペアで、フォールバックの単位はペア全体である。片方だけを差し替えない。
- AST 変換の種類は `boundary`、`initial_value`、`order`、`exception` の4つだけ。
- `fallback_reason` は p2_contract_fail、ast_unmatched、witness_fail のいずれか。
- 学生には YES/NO の区別、問題の内訳、順序の規則を見せない（設計 §5.1）。公開のルーブリックでは2問を `quiz_slot_1`・`quiz_slot_2` と呼ぶ。
- どちらの問題をどちらの枠に置くかは、テンプレートの `slot_order`（K-2026.12.22-3 の `*.v3.json`）で固定する。

詳しくは `mutation/README.md` に書いた。

## P2-3：M8 ① の分母

- 分母は規則 ID の一覧とする（`rules/m8-rules.json`）。F01〜F05 と F10〜F14 が対象で、F06〜F09 は N/A のため分母から外す。
- 本体が空のテストは「対応あり」に数えない。「P1 対応 10」にも入れない。

## L0 で置いた解釈

interfaces.md §9.2 で追認された。

- p1_contract の台本は `purpose: "P2P"`、`card: null` とした。
- 表全体にかかる指摘の位置は `start=end=0` とした。
- 日付でない `on` は `InvalidDate`、負・bool・int でない `period_days` は `InvalidPeriod`（`init_library` で送出）とした。
- 送出した `borrow` の bind は、後続の手順から参照しない。
- 資産のハッシュは、JSON は正準 JSON、JSON でないものはファイルのバイト列で取る。方式は `MANIFEST-ASSETS.json` の各項目の `x_hash_basis`（`canonical_json`／`file_bytes`）に書く。
- 正準 JSON は浮動小数点数を禁じるので、1/2 などは有理数 `{"num","den"}` で書く。文字列の CRLF・CR は直列化の前に LF へ直す。
- `immutable_ref` は `path:materials/...` とする。L1 が `git:<commit>:...` に置き換える。
- Q2 の射影の定義と Q3 のプールは L0 の設計である。
- F 規則の判定パラメータ（F02 の 4/5、F08 の文の規則など）も L0 で定義した。F06 は仕様の文字列全体を NFKC で正規化してから語を探し、位置は原文の文字位置で返す。
- dev の spec-3 には重複する AC がない。F13 は不正な参照（A4 が存在しない R9 を指す）と、参照されない R を検出する。

## デモの再生データ

API のクレジットが尽きたため（決定 D1）、製品の生成は再生だけで行う。`generation/replay/` に `n1.replay/v1` 形式の3件を置いた。

| ファイル | `match` | 段階 | コード | 学生テスト |
| --- | --- | --- | --- | --- |
| `default.json` | `default` | P1 | `reference/p1` をそのまま | P1 の6件 |
| `dev1-p1.json` | `fixtures/dev/spec-1.json` の正準 SHA | P1 | `reference/p1` をそのまま | P1 の6件 |
| `demo-c2-p2.json` | `fixtures/demo/spec-c2-p2.json` の正準 SHA | P2 | `reference/c2` をそのまま | P2 の7件 |

学生テストは `x_test_files` に置いた。`n1.replay/v1` には学生テストの欄がないので、`x_` の拡張として足した。どれも保存済みの生成物で、実際の開講では使わない。

## `x_` 拡張フィールド

`x_mutant_steps`（変異版の台本）、`x_evidence`、`x_hash_basis`、`x_note`、`x_visibility`、`x_supersedes`（置き換えた旧版）、`x_superseded`、`x_changes`、`x_q4_corrections`、`x_issued_in_key`（マニフェストの項目。そのファイルを出した鍵の版）、`x_test_files`・`x_phase`・`x_saved_artifact`・`x_source`（再生データ）。

## 未解決

- 教師モデルと参照実装の出力が一致することは、Day 2 の隔離ワーカーが実測で確かめる。L0 はホストで参照実装を実行していない。
- L2・L5 は、契約モジュールの参照先を `materials/public/library_contract.py` に切り替える必要がある。
