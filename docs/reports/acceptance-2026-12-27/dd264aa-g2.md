# G2 の検収

| 項目 | 値 |
| --- | --- |
| 結果 | PASS |
| 件数 | PASS 57、FAIL 0、NOT_RUN 0、SKIP 0、未評価 0（予定 57） |
| 時間切れと基盤の失敗 | case_timeout 0 件、infra_error 0 件（worker の Run 0 件） |
| candidate_sha | dd264aaf2a1651fa31368c2b29ae366636d8e0af |
| worktree_head | dd264aaf2a1651fa31368c2b29ae366636d8e0af |
| acceptance_head | dd264aaf2a1651fa31368c2b29ae366636d8e0af |
| acceptance_dirty | false |
| fixed_commit | 97bfbabc5d2a6eb9e5cd44d4cbfc8cf411cfd788 |
| answer_key_version | K-2026.12.22-2 |
| index | expected/g2/index.v2.json |
| index_sha256 | 8cc030671e0d85664bb2b9d7758d46d6e89a0c0aa3ef502b2d5d52c90c7c2da4 |
| image | 使わない（podman を起動しない） |
| started_jst | 2026-12-27T19:35:56+09:00 |
| ended_jst | 2026-12-27T19:35:57+09:00 |

## 前提の照合

| 照合 | 結果 | 予定 | 実測 |
| --- | --- | --- | --- |
| acceptance/ に未コミットの変更がない | PASS | false | false |
| 固定 commit からの materials/expected/ の差分 | PASS | [] | [] |
| 最初の固定から訂正版まで（追加だけ） | PASS | [] | [] |
| 訂正版で足したファイル数 | PASS | 13 | 13 |
| 索引の鍵の版 | PASS | K-2026.12.22-2 | K-2026.12.22-2 |
| 索引の件数 | PASS | 57 | 57 |
| 索引の内訳 | PASS | {"gate_rule": 42, "quiz_item": 12, "eligibility_change_set": 3} | {"eligibility_change_set": 3, "gate_rule": 42, "quiz_item": 12} |
| 索引の ID | PASS | ["G2-ELIG-C1", "G2-ELIG-C2", "G2-ELIG-C6", "G2-F01-dev1", "G2-F01-dev2", "G2-F01-dev3", "G2-F02-dev1", "G2-F02-dev2", "G2-F02-dev3", "G2-F03-dev1", "G2-F03-dev… | ["G2-ELIG-C1", "G2-ELIG-C2", "G2-ELIG-C6", "G2-F01-dev1", "G2-F01-dev2", "G2-F01-dev3", "G2-F02-dev1", "G2-F02-dev2", "G2-F02-dev3", "G2-F03-dev1", "G2-F03-dev… |
| 訂正前の索引のハッシュ | PASS | b1cce3f506bdb2f4ad44b2a5ef811803092af8c4205e9b0062fa1c2eaf0fcdde | b1cce3f506bdb2f4ad44b2a5ef811803092af8c4205e9b0062fa1c2eaf0fcdde |
| 索引のハッシュ（固定 commit の版と同じ） | PASS | 8cc030671e0d85664bb2b9d7758d46d6e89a0c0aa3ef502b2d5d52c90c7c2da4 | 8cc030671e0d85664bb2b9d7758d46d6e89a0c0aa3ef502b2d5d52c90c7c2da4 |

## 種別ごとの件数

| 種別 | 予定 | PASS | FAIL | skip | 未実行 |
| --- | --- | --- | --- | --- | --- |
| gate_rule | 42 | 42 | 0 | 0 | 0 |
| quiz_item | 12 | 12 | 0 | 0 | 0 |
| eligibility_change_set | 3 | 3 | 0 | 0 | 0 |

## 全件

| ID | 結果 | 照合の数 | 不一致 |
| --- | --- | --- | --- |
| G2-F01-dev1 | PASS | 7 | なし |
| G2-F01-dev2 | PASS | 7 | なし |
| G2-F01-dev3 | PASS | 7 | なし |
| G2-F02-dev1 | PASS | 7 | なし |
| G2-F02-dev2 | PASS | 7 | なし |
| G2-F02-dev3 | PASS | 7 | なし |
| G2-F03-dev1 | PASS | 7 | なし |
| G2-F03-dev2 | PASS | 7 | なし |
| G2-F03-dev3 | PASS | 7 | なし |
| G2-F04-dev1 | PASS | 7 | なし |
| G2-F04-dev2 | PASS | 7 | なし |
| G2-F04-dev3 | PASS | 7 | なし |
| G2-F05-dev1 | PASS | 7 | なし |
| G2-F05-dev2 | PASS | 7 | なし |
| G2-F05-dev3 | PASS | 7 | なし |
| G2-F06-dev1 | PASS | 7 | なし |
| G2-F06-dev2 | PASS | 7 | なし |
| G2-F06-dev3 | PASS | 7 | なし |
| G2-F07-dev1 | PASS | 7 | なし |
| G2-F07-dev2 | PASS | 7 | なし |
| G2-F07-dev3 | PASS | 7 | なし |
| G2-F08-dev1 | PASS | 7 | なし |
| G2-F08-dev2 | PASS | 7 | なし |
| G2-F08-dev3 | PASS | 7 | なし |
| G2-F09-dev1 | PASS | 7 | なし |
| G2-F09-dev2 | PASS | 7 | なし |
| G2-F09-dev3 | PASS | 7 | なし |
| G2-F10-dev1 | PASS | 7 | なし |
| G2-F10-dev2 | PASS | 7 | なし |
| G2-F10-dev3 | PASS | 7 | なし |
| G2-F11-dev1 | PASS | 7 | なし |
| G2-F11-dev2 | PASS | 7 | なし |
| G2-F11-dev3 | PASS | 7 | なし |
| G2-F12-dev1 | PASS | 7 | なし |
| G2-F12-dev2 | PASS | 7 | なし |
| G2-F12-dev3 | PASS | 7 | なし |
| G2-F13-dev1 | PASS | 7 | なし |
| G2-F13-dev2 | PASS | 7 | なし |
| G2-F13-dev3 | PASS | 7 | なし |
| G2-F14-dev1 | PASS | 7 | なし |
| G2-F14-dev2 | PASS | 7 | なし |
| G2-F14-dev3 | PASS | 7 | なし |
| G2-Q1-quiz1 | PASS | 13 | なし |
| G2-Q1-quiz2 | PASS | 13 | なし |
| G2-Q1-quiz3 | PASS | 13 | なし |
| G2-Q2-quiz1 | PASS | 13 | なし |
| G2-Q2-quiz2 | PASS | 13 | なし |
| G2-Q2-quiz3 | PASS | 13 | なし |
| G2-Q3-quiz1 | PASS | 13 | なし |
| G2-Q3-quiz2 | PASS | 13 | なし |
| G2-Q3-quiz3 | PASS | 13 | なし |
| G2-Q4-quiz1 | PASS | 17 | なし |
| G2-Q4-quiz2 | PASS | 17 | なし |
| G2-Q4-quiz3 | PASS | 17 | なし |
| G2-ELIG-C1 | PASS | 18 | なし |
| G2-ELIG-C2 | PASS | 18 | なし |
| G2-ELIG-C6 | PASS | 18 | なし |
