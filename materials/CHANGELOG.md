# 教材資産の変更履歴

鍵の版（`answer_key_version`）ごとに、足したファイル、置き換えた旧版、理由を書く。旧版のファイルは消さず、内容も変えない。旧版の sha256（ファイルのバイト列）は `MANIFEST-ASSETS.json` の `x_superseded` と、各訂正版の `x_supersedes` に記録している。

## K-2026.12.22-2（2026-12-22）

PR #4 の自動レビュー（codex）の指摘への訂正版である。生成器は `tools/build_v2.py` で、実行するとまず初版の生成器を走らせ、初版の資産が1バイトも変わらずに再現できることを確かめてから訂正版を足す。

### 足したファイルと置き換えた旧版

| 足したファイル | 置き換えた旧版（sha256 の先頭12桁） | 指摘 | 理由 |
| --- | --- | --- | --- |
| `cases/index.v2.json` | `cases/index.json`（ef1f91cfb439） | 1 | P1 契約の分母を公開4操作の22件にした。`init_library` の8件は前提検証として分子・分母の外に出した（設計 §2.1・§6） |
| `public/library_contract.py` | `library_contract.py`（e3af2bd9a10e） | 1・3 | `CONTRACT_TEST_IDS` を4操作の22件にし、`PRECONDITION_TEST_IDS`（8件）を足した。未公開のカードの内容（どのカードでどの例外が出るか）を docstring とコメントから消した。例外型の定義は残した |
| `public/rubric.json` | `grading/rubric.json`（20bcc4a03269） | 1・2・4 | 学生向けに、配点と採点軸だけを置いた。変異クイズの2問は中立な `quiz_slot_1`・`quiz_slot_2` と呼び、YES/NO の区別と Q4 の内部の部分名を出さない（設計 §5.1）。分母は22件。数は有理数 |
| `staff/rubric-internal.json` | `grading/rubric.json`（同上） | 1・2・4 | 教員用。変異クイズの内部構成（YES 1問・NO 1問、Q4 の部分名）を持つ |
| `mutation/q3-pool.v2.json` | `mutation/q3-pool.json`（d8c68b6361ee） | 5 | 選択肢 O9「現用一覧：一覧の件数（1件以下なら並びは一つに決まる）」を足した |
| `mutation/templates/MUT-SH-A5-01.v2.json` | `mutation/templates/MUT-SH-A5-01.json`（260fd33d8603） | 4・5 | NO 問題の Q3 の許容を O7・O8 から O7・O9 に直した。NO の入力は貸出中が1件だけで、並べ替えの向きと関係なく一覧が同じになる。利用者による絞り込み（O8）は根拠にならない。0.5 を有理数に直した |
| `mutation/templates/` の残り5件の `*.v2.json` | 各 `*.json`（MUT-C1-A3-01 6b7f18c9927a、MUT-C2-A2-01 9992c023fcc7、MUT-C6-A4-01 06eaa3bf893c、MUT-SH-A1-01 03eb4d8c1841、MUT-SH-A7-01 0cd2b65a5c97） | 4 | `q4_scale.levels` の 0.5 を有理数 `{"num":1,"den":2}` に直し、`pool_ref` を v2 のプールに向けた。台本・期待値・Q2 の鍵は同じ |
| `fixtures/quiz/quiz-1.v2.json`、`quiz-3.v2.json` | `quiz-1.json`（8c15ed04c811）、`quiz-3.json`（41302a3f63e7） | 4・6 | 0.5 を有理数に直した。Q4 の手動採点例は見直した結果そのまま（下の「Q4 の見直し」） |
| `fixtures/quiz/quiz-2.v2.json` | `quiz-2.json`（a006cac7c709） | 4・6 | Q4 の手動採点例を尺度に合わせた（下の「Q4 の見直し」） |
| `expected/g2/G2-Q1..Q4-quiz1..3.v2.json`（12件） | 各 `*.json`（G2-Q1-quiz1 8f7b0b6c95fd、G2-Q1-quiz2 fa4c289fe4b7、G2-Q1-quiz3 2e53ac5430d5、G2-Q2-quiz1 f1838585dcff、G2-Q2-quiz2 fe16a2db80a1、G2-Q2-quiz3 e969dfbb163c、G2-Q3-quiz1 0ffdd60e169a、G2-Q3-quiz2 30f52081a757、G2-Q3-quiz3 4375023c2531、G2-Q4-quiz1 d0a4167266c3、G2-Q4-quiz2 9ddea800cc80、G2-Q4-quiz3 49f980897b40） | 4・6 | v2 の fixture とテンプレートを参照するよう作り直した。Q1〜Q3 の期待点は初版と同じ（生成器が照合）。Q4 は quiz-2 だけ変わった |
| `expected/g2/index.v2.json` | `expected/g2/index.json`（04a38dafcefa） | 4・6 | 57件の最新版の一覧。ゲート規則42件と適格性3件は初版のファイル、クイズ12件は v2 のファイルを指す |
| `oral/oral-bank.v2.json` | `oral/oral-bank.json`（b3b9f5405fc4） | 4 | `levels` の 2.5 を有理数 `{"num":5,"den":2}` に直した。内容は同じ |
| `public/README.md` | なし | 2 | 学生に配る教材の一覧 |

### Q4 の見直し（指摘6）

設計 §5.1 の尺度は、Q4 の各部に 0（誤り・欠落）、1/2（関連するが因果が不十分）、1（具体的で整合）を付ける。固定クイズ3件の Q4 の手動採点例（6問・12部）をすべて見直した。

| クイズ | 問題 | 初版 | v2 | 判断 |
| --- | --- | --- | --- | --- |
| quiz-1 | YES | 1・1 | 1・1 | 機構（21日→14日）と効果（期限 12/15）がそろう |
| quiz-1 | NO | 1・1/2 | 1・1/2 | 不変の理由は正しい。対照は「標準期間の本」と条件だけで、結果を示していないので 1/2 |
| quiz-2 | NO | 1/2・1/2 | 1/2・0 | 不変の理由（期限当日は遅れていない）は関連するが、`>0` と `>1` のどちらでも分岐に入らない因果がないので 1/2。対照の入力を示していないので欠落で 0 |
| quiz-2 | YES | 1・0 | 0・0 | 「有料になる分岐に入る」は変異後の動き（`>1` では1日遅れは無料）と逆で、機構（`>0` が `>1` に変わった）も述べていない。誤りで 0 |
| quiz-3 | YES | 1/2・1 | 1/2・1 | 機構は「検査が何もしなくなった」までで、0日の拒否が消えたとは言っていないので 1/2。効果は正しい |
| quiz-3 | NO | 0・0 | 0・0 | 無回答 |

### 生成器と道具

| ファイル | 指摘 | 変更 |
| --- | --- | --- |
| `tools/build_assets.py` | 7 | 書き込みを `write_frozen` に通した。既にあるファイルと同じ内容なら何もせず、違えば `FrozenAssetError` で止まる |
| `tools/build_v2.py` | 1〜6 | 新規。この版の訂正版を足す |
| `tools/manifest.py` | 2・4 | JSON 資産は正準 JSON、それ以外はファイルのバイト列でハッシュを取り、各項目の `x_hash_basis` に書く（interfaces §9.2）。各項目に `visibility` と `x_visibility` を書く。現行の版だけを `entries` に載せ、旧版は `x_superseded` に記録する。G2 の `index.v2.json` の57件の sha256 がマニフェストと一致することを確かめる |
| `tools/gate_oracle.py` | 8 | F06 の NFKC を文字単位から文字列全体に改めた。正規化後の位置から原文の位置への対応を、NFKC が区間ごとに閉じる切れ目で取る。開発用の仕様3件では F06 の期待値は変わらない（生成器が初版と照合） |
| `tools/canonical.py` | 9 | 直列化の前に、文字列（辞書のキーを含む）の CRLF と CR を LF に直す（interfaces §9.2） |
| `MANIFEST-ASSETS.json` | 2・4 | manifest v2 に作り直した。前版は commit `dd250d7` にある |
| `README.md`、`mutation/README.md` | 2・5 | 教員用の README に改め、v2 の置き場所と公開区分を書いた |

### 変えていないもの

- `expected/` の既存ファイル、ゲート規則42件と適格性3件の期待値、G4 の5行（`expected/g4/g4.json`）。G4 は Q2 と YES の台本だけを使うので、指摘5・6の影響はない。
- 規則の版 F-2026.12.22-1 と辞書の版 D-2026.12.22-1。
- 台本と期待値（`cases/`、`expected/cases/`）。

## K-2026.12.22-1（2026-12-22）

Day 1 の初版。固定 commit は `dd250d73a7a84b8a0a4ddd775e3a6f2dfbb52100`。
