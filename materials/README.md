# L0 教材資産（Day 1）

ForgeHacks N1「The Spec Is the Exam」の教材資産をまとめた層である。実装より先に作って固定した。

## 実装前の固定

G2（57件）と G4（5行）の期待値、台本、変異テンプレートは、コミット `dd250d73a7a84b8a0a4ddd775e3a6f2dfbb52100` で固定した。この SHA が「実装前の固定」の証拠である。以後 `expected/` は書き換えず、変更は追記版（新しいファイルか版の繰り上げ）でだけ行う。

## 置き場所

| パス | 内容 |
| --- | --- |
| `library_contract.py` | 型、例外階層、契約テスト ID 30件（`CONTRACT_TEST_IDS`） |
| `ledger/teacher-ledger.json` | R1〜R5、A1〜A9、OP-* の台帳と、カードごとの変更鍵・維持鍵 |
| `cards/C2.json` `C1.json` `C6.json` | 変更カード（変更点、不変条件、選択肢3つ、適格性 i〜iv） |
| `reference/p1\|c2\|c1\|c6/` | 参照実装。ホストでは import も実行もしない |
| `cases/<suite>/` | 台本（p1_contract 30、c2 8、c1 8、c6 7、mutation 18）。計71本 |
| `expected/cases/<suite>/` | 台本ごとの期待値。台本とは別ファイルにしている |
| `expected/g2/` | G2 の57件と `index.json` |
| `expected/g4/g4.json` | G4 の5行 |
| `mutation/` | 変異テンプレート6件、Q3 の候補プール、方針の説明 |
| `rules/` | `ruleset.json`（F01〜F14）、`ambiguity-dict.json`、`m8-rules.json` |
| `fixtures/dev/`, `fixtures/quiz/` | 開発用の仕様3件と、クイズ3件 |
| `oral/oral-bank.json` | 口頭試問の問題集 |
| `grading/rubric.json` | 採点基準（P1 は 10/10/20、P2 は 10/15/10/10/15） |
| `tools/` | 正準 JSON、期待値の生成器（教師モデル）、F 規則のオラクル、生成スクリプト、マニフェスト |
| `MANIFEST-ASSETS.json` | 資産の sha256 と公開区分 |

## G2 の内訳（57件）

- ゲート規則 42件: F01〜F14 を開発用の仕様3件に当てた `G2-Fxx-dev1..3`
- クイズ項目 12件: `G2-Q1..Q4-quiz1..3`
- 変更集合の適格性 3件: `G2-ELIG-C2`、`G2-ELIG-C1`、`G2-ELIG-C6`

## G4 の5行

変異テンプレート MUT-C2-A2-01、MUT-C1-A3-01、MUT-C6-A4-01、MUT-SH-A5-01、MUT-SH-A1-01 に対応する。Q2（変異版の出力を答える問い）の採点は 1/0/1/1/0 で、合計は3である。

## P2-1: YES/NO ペアの構成とフォールバック単位

- 1テンプレートは1変異で、台本は YES、NO、witness の3本。
- YES と NO は1組のペアで、フォールバックの単位はペア全体である。片方だけを差し替えない。
- AST 変換の種類は `boundary`、`initial_value`、`order`、`exception` の4つだけ。
- `fallback_reason` は p2_contract_fail、ast_unmatched、witness_fail のいずれか。

詳しくは `mutation/README.md` に書いた。

## P2-3: M8 ① の分母

- 分母は規則 ID の一覧とする（`rules/m8-rules.json`）。F01〜F05 と F10〜F14 が対象で、F06〜F09 は N/A のため分母から外す。
- 本体が空のテストは「対応あり」に数えない。「P1 対応 10」にも入れない。

## L0 で置いた解釈

interfaces.md に定めがなく、L0 が決めた点である。

- p1_contract の台本は `purpose: "P2P"`、`card: null` とした。
- 表全体にかかる指摘の位置は `start=end=0` とした。
- 日付でない `on` は `InvalidDate`、負・bool・int でない `period_days` は `InvalidPeriod`（`init_library` で送出）とした。
- 送出した `borrow` の bind は、後続の手順から参照しない。
- 資産の sha256 は、ファイルのバイト列に対して取る（`x_hash_basis: file-bytes`）。ルーブリックや問題集、テンプレートに浮動小数点数が含まれ、正準 JSON を通せないためである。G2 の `index.json` だけは正準 JSON で取る。
- G2 クイズ Q4 の配点は有理数 `{"num","den"}` で書く。正準 JSON は浮動小数点数を禁じている。
- `immutable_ref` は `path:materials/...` とする。L1 が `git:<commit>:...` に置き換える。
- Q2 の射影の定義と Q3 のプールは L0 の設計である。
- F 規則の判定パラメータ（F02 の 4/5、F08 の文の規則など）も L0 で定義した。
- dev の spec-3 には重複する AC がない。F13 は不正な参照（A4 が存在しない R9 を指す）と、参照されない R を検出する。

## `x_` 拡張フィールド

`x_mutant_steps`（変異版の台本）、`x_evidence`、`x_hash_basis`、`x_note`。

## 公開区分

公開してよいのは `library_contract.py`、`rules/`、`grading/rubric.json`、`fixtures/dev/`、`cases/p1_contract/`、この README である。それ以外は staff 専用である。

## 未解決

- 教師モデルと参照実装の出力が一致することは、Day 2 の隔離ワーカーが実測で確かめる。L0 はホストで参照実装を実行していない。
- 上の「L0 で置いた解釈」は、アセンブラの追認を待つ。
