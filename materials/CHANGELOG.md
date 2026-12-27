# 教材資産の変更履歴

鍵の版（`answer_key_version`）ごとに、足したファイル、置き換えた旧版、理由を書く。旧版のファイルは消さず、内容も変えない。旧版の sha256（ファイルのバイト列）は `MANIFEST-ASSETS.json` の `x_superseded` と、各訂正版の `x_supersedes` に記録している。

## K-2026.12.27-1（2026-12-27）C7「延滞料の導入」の追補

生成器は `tools/build_v4.py` で、最初に `tools/build_v3.py` を走らせて固定資産が変わらないことを確かめる。`expected/` と C1・C2・C6 の資産は変えていない。

- 追加：`cards/C7.json`、`reference/c7/`、`cases/c7/`（14本）、`cases/mutation/MUT-C7-A3-01-*`（3本）、`c7/expected/`、`ledger/c7.json`、`mutation/q3-pool-c7.json`、`mutation/templates/MUT-C7-A3-01.json`、`fixtures/demo/spec-c7-p2.json`、`generation/replay/demo-c7-p2.json`、`tools/case_defs_c7.py`、`tools/build_v4.py`。
- 置き換え：`cases/index.v2.json` は `cases/index.v3.json` に置き換えた。口頭の問題集は置き換えず、追補 `oral/c7.json` を足した（C1・C2・C6 の成績に付く鍵の版を変えないため）。旧版は残す。
- 変更：`tools/teacher_model.py` に C7 の猶予・上限・初期貸出の扱いを足した（P1・C2・C1・C6 の結果は同じ）。`tools/manifest.py` の鍵の版を上げた。
- C7 は自動採択の列に入れない。G2 の57件とは別に数える。

## 表示用の英訳の追加（2026-12-22、鍵の版は変えない）

- 追加：`display/en-student.json`（103件）、`display/en-staff.json`（61件）、`tools/build_display.py`（検査用）。
- 原文は変えない。訳は原文の SHA-256 で引く表示専用で、採点と記録には使わない。
- 既存の教材、期待値、`MANIFEST-ASSETS.json` は変えていない。

## K-2026.12.22-3（2026-12-22）

Day 3 の追補である。生成器は `tools/build_v3.py` で、実行するとまず `tools/build_v2.py` を走らせ、K-2026.12.22-1 と K-2026.12.22-2 の資産が1バイトも変わらずに再現できることを確かめてから、新しいファイルを足す。`expected/` には何も足さず、何も変えていない。

### 足したファイルと置き換えた旧版

| 足したファイル | 置き換えた旧版 | 依頼 | 理由 |
| --- | --- | --- | --- |
| `mutation/templates/*.v3.json`（6件） | 各 `*.v2.json`（sha256 は各 v3 の `x_supersedes` に正準 JSON で記録） | 2 | `slot_order` を足した。YES と NO の問題を `quiz_slot_1`・`quiz_slot_2` のどちらに置くかを、テンプレートごとに固定する（設計 §5.1「表示順を Day 1 の資産で固定する」）。ほかの項目は v2 と同じで、生成器が項目ごとに照合している |
| `fixtures/demo/spec-c2-p2.json` | なし | 1 | デモの合成 C2 の P2 仕様。開発用の `fixtures/dev/spec-1.json` を C2 に合わせて改訂し、A2 を21日にして、確定済みの期限を変えない A8 を足した。`revision.parent_spec_sha` は spec-1 の正準 SHA |
| `generation/replay/default.json` | なし | 1 | 一致する仕様がないときの再生データ。P1 の参照実装と P1 の学生テスト |
| `generation/replay/dev1-p1.json` | なし | 1 | `fixtures/dev/spec-1.json` に一致する再生データ。中身は default と同じ |
| `generation/replay/demo-c2-p2.json` | なし | 1 | `fixtures/demo/spec-c2-p2.json` に一致する再生データ。C2 の参照実装と P2 の学生テスト |

### 枠の並び順（依頼2）

| テンプレート | `slot_order` | 決め方 |
| --- | --- | --- |
| MUT-C2-A2-01 | YES, NO | `fixtures/quiz/quiz-1.v2.json` の `order` |
| MUT-C1-A3-01 | NO, YES | `fixtures/quiz/quiz-2.v2.json` の `order` |
| MUT-C6-A4-01 | YES, NO | `fixtures/quiz/quiz-3.v2.json` の `order` |
| MUT-SH-A5-01 | NO, YES | この版で定義 |
| MUT-SH-A1-01 | YES, NO | この版で定義 |
| MUT-SH-A7-01 | NO, YES | この版で定義（予備） |

`slot_order[i]` の問題を `quiz_slot_{i+1}` に置く。学生版の組でも参照の組でも同じ順にする。枠1がいつも YES だと位置が正解の手がかりになるので、YES 先と NO 先を混ぜた。共通テンプレートの3件は優先順位（A5、A1、A7）の順に NO 先・YES 先・NO 先とした。

### 再生データ（依頼1）

- 形式は `n1.replay/v1`（interfaces §9.5）。`files` に `library_submission.py` を、`x_test_files` に `test_library_submission.py` を置く。
- コードは参照実装（`reference/p1`・`reference/c2`）のバイト列をそのまま写した。写した元のパスと sha256 は `x_source` にある。学生テストは教材担当が仕様の `trace` の `test_id` に合わせて書いた。
- `x_saved_artifact` に、保存済みの生成物であること、Claude API を呼んでいないこと、デモ専用であることを書いた。
- 学生テストは、隔離したコンテナ（`python:3.12-slim`、ネットワークなし）で参照実装に対して実行し、P1 は6件、P2 は7件がすべて通った。ホストでは import も実行もしていない。

### 鍵の版の読み方（依頼3）

各ファイルの `answer_key_version` は、そのファイルを出した版、または最後に中身を変えた版である。`expected/cases/*` と `expected/g4/g4.json` は K-2026.12.22-2 と K-2026.12.22-3 で中身を変えていないので、K-2026.12.22-1 のままが正しい。いま有効な鍵の版は `MANIFEST-ASSETS.json` のトップレベルの `answer_key_version` で決まる。照合では版の一致を求めず、ファイルの版がトップレベルの版以下であることと、sha256 がマニフェストと一致することを確かめる。マニフェストの各項目に、そのファイルが名乗る版を `x_issued_in_key` として足した。

### 生成器と道具

| ファイル | 変更 |
| --- | --- |
| `tools/build_v3.py` | 新規。この版のファイルを足す |
| `tools/manifest.py` | `X.vN.json` が1つ前の版を置き換える規則を、v3 以降にも広げた。各項目に `x_issued_in_key` を足し、トップレベルの版より新しくないことを確かめる。鍵の版を K-2026.12.22-3 にした |
| `MANIFEST-ASSETS.json` | 作り直した。前版は commit `3e45904` にある |

### 変えていないもの

- `expected/` の全ファイル。G2 の57件と G4 の5行の期待値は同じ。
- 台本、参照実装、カード、台帳、規則、辞書、固定クイズ。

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
