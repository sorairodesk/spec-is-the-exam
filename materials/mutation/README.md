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
| `q3` | 条件 ID と、YES・NO それぞれの許容する選択肢（`q3-pool.json` の O1〜O8） |
| `q4_scale` | 0 / 0.5 / 1 の2部（YES は機構と効果、NO は不変の理由と対照入力） |
| `priority` | 小さいほど先に使う |
| `reference_pair` | 参照実装の基底、置換前後、変異版の SHA-256 |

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
