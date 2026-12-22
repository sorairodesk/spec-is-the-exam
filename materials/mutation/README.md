# 変異テンプレートの決まり（P2-1 の確定）

Opus 最終レビューの P2-1（YES/NO ペアの構成とフォールバック単位）を、次のとおり確定する。

## 単位

- 1テンプレートは1つの変異を持つ。テンプレート ID は `MUT-<カード or SH>-<AC>-<nn>`。
- 1テンプレートに台本は3本ある。YES、NO、witness（変異を見分ける別の入力）。ケース ID は `<テンプレート ID>-YES`、`-NO`、`-WITNESS`。
- YES と NO は同じ変異を2つの入力で見る1組である。この組が採用とフォールバックの1単位になる。
- 学生版の自動検証が `p2_contract_fail`、`ast_unmatched`、`witness_fail` のいずれかで失敗したら、組全体を承認済み参照問題（`reference_pair`）に切り替える。片方だけ学生版にして混ぜない。
- 参照の組も成り立たないときは、設計 §5.1 のとおり出題と成績を保留する。

## AST 変換の種類

`boundary`（比較の境界）、`initial_value`（定数・既定値）、`order`（並べ替えの向き）、`exception`（例外の送出を成功に）の4種だけ。LLM は使わない。

## テンプレートの項目

| 項目 | 内容 |
|---|---|
| `ast_transform` | 種類、変換前の文字列 `from`、変換後 `to` |
| `position_match` | 位置を一意に特定する文字列（`anchor`）。参照すべてで1回だけ現れる |
| `scripts` | YES・NO・witness の台本と期待値ファイルの場所 |
| `expectations` | 3本それぞれの元版・変異版の期待値（例外型と状態を含む）を埋め込む |
| `q2` | 変異版の出力を正規化する射影、YES と NO の正解 |
| `q3` | 条件 ID と、YES・NO それぞれの許容する選択肢（v2 は `q3-pool.v2.json` の O1〜O9、v1 は `q3-pool.json` の O1〜O8） |
| `q4_scale` | 0、1/2、1 の2部（YES は機構と効果、NO は不変の理由と対照入力）。v2 は 1/2 を `{"num":1,"den":2}` で書く |
| `priority` | 小さいほど先に使う |
| `reference_pair` | 参照実装の基底、置換前後、変異版の SHA-256 |
| `slot_order` | v3 から。YES と NO の問題を `quiz_slot_1`・`quiz_slot_2` のどちらに置くか（下の「枠の並び順」） |

期待値は台本とは別ファイルにある。台本は `materials/cases/mutation/`、期待値は `materials/expected/cases/mutation/`。期待値ファイルは、元版の `steps` と、変異版の `x_mutant_steps`（教材独自の追加項目）を持つ。

## テンプレート一覧

| ID | AC | 種類 | 変異 |
|---|---|---|---|
| `MUT-C2-A2-01` | A2 | `initial_value` | 標準期間 21日 → 14日 |
| `MUT-C1-A3-01` | A3 | `boundary` | `overdue > 0` → `overdue > 1` |
| `MUT-C6-A4-01` | A4 | `exception` | `raise ZeroPeriod` → `pass` |
| `MUT-SH-A5-01` | A5 | `order` | 昇順 → `reverse=True` |
| `MUT-SH-A1-01` | A1 | `exception` | `raise AlreadyLoaned` → `pass` |
| `MUT-SH-A7-01` | A7 | `boundary` | `on < borrowed_on` → `on <= borrowed_on`（予備） |

このうち先頭5本が G4 の5行に対応する（`expected/g4/g4.json`）。

## 枠の並び順

設計 §5.1 は、実際に出す組と表示順を Day 1 の資産で固定するよう求める。v3 の `slot_order.order` がその順で、`order[i]` の問題（YES は `scripts.yes`、NO は `scripts.no`）を `quiz_slot_{i+1}` に置く。学生版の組でも参照の組でも同じ順にする。

| ID | `slot_order.order` | 決め方 |
|---|---|---|
| `MUT-C2-A2-01` | YES, NO | 固定クイズ quiz-1 の `order` |
| `MUT-C1-A3-01` | NO, YES | 固定クイズ quiz-2 の `order` |
| `MUT-C6-A4-01` | YES, NO | 固定クイズ quiz-3 の `order` |
| `MUT-SH-A5-01` | NO, YES | K-2026.12.22-3 で定義 |
| `MUT-SH-A1-01` | YES, NO | K-2026.12.22-3 で定義 |
| `MUT-SH-A7-01` | NO, YES | K-2026.12.22-3 で定義（予備） |

枠1がいつも YES だと、位置が正解の手がかりになる。そこで YES 先と NO 先を混ぜた。フォールバックでテンプレートを差し替えるときも、差し替えた先のテンプレートの順を使う。学生には YES/NO の区別もこの順も見せない。

## 鍵の版

現行は K-2026.12.22-3 の `templates/<ID>.v3.json` と `q3-pool.v2.json` である。v3 は v2 に `slot_order` を足しただけで、ほかの項目は v2 と同じである。K-2026.12.22-2 の `templates/<ID>.v2.json` も固定の記録として残し、内容を変えない。

K-2026.12.22-1 の `templates/<ID>.json` と `q3-pool.json` は固定の記録として残し、内容を変えない。v2 で変えたのは次の2点だけで、台本・期待値・Q2 の鍵・変異の中身は v1 と同じである。

- `q4_scale.levels` の 0.5 を有理数 `{"num":1,"den":2}` に直した（正準 JSON は浮動小数点数を禁じる）。
- MUT-SH-A5-01 の NO 問題の Q3 の許容を O7・O8 から O7・O9 に直した。NO の入力は貸出中が1件だけで、並べ替えの向きを変えても一覧は変わらない。不変の根拠は「件数が1件以下なら並びは一つに決まる」（O9）であり、利用者による絞り込み（O8）は関係しない。

変更の一覧と理由は `materials/CHANGELOG.md` にある。
