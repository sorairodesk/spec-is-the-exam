# G6 の検収

| 項目 | 値 |
| --- | --- |
| 結果 | FAIL |
| 件数 | PASS 10、FAIL 0、NOT_RUN 0、SKIP 0、未評価 2（予定 12） |
| 時間切れと基盤の失敗 | case_timeout 28 件、infra_error 2 件（worker の Run 112 件） |
| candidate_sha | dd264aaf2a1651fa31368c2b29ae366636d8e0af |
| worktree_head | dd264aaf2a1651fa31368c2b29ae366636d8e0af |
| acceptance_head | dd264aaf2a1651fa31368c2b29ae366636d8e0af |
| acceptance_dirty | false |
| image | localhost/n1-worker:d3 |
| image_digest | sha256:b36b2ccc547e8508084370a903c0abff888e15fa95f256a6875b73b7d4b77688 |
| points_default | {"behavior": 20, "spec": 15, "written": 20, "change": 15, "quick_check": 10, "slides": 10, "oral": 10} |
| points_example | {"behavior": 20, "spec": 21, "written": 16, "change": 15, "quick_check": 10, "slides": 8, "oral": 10} |
| data_dir | /tmp/n1-l7-g6-fit9qohb |
| started_jst | 2026-12-27T19:36:06+09:00 |
| runner | {"image_digest": "sha256:b36b2ccc547e8508084370a903c0abff888e15fa95f256a6875b73b7d4b77688", "limits_id": "L-2026.12.22-2", "scorer_commit": "8b77f707a0dc82e7c8… |
| rules | {"delta_flag_low": -30, "delta_note_high": 20, "dictionary_version": "D-2026.12.22-1", "m8_format_rule_ids": ["F01", "F02", "F03", "F04", "F05", "F10", "F11", … |
| materials_commit | ["8b77f707a0dc82e7c8f9cc85e95dba76b54bcc75"] |
| answer_key_versions | ["K-2026.12.22-2"] |
| ended_jst | 2026-12-27T19:44:02+09:00 |

## 前提の照合

| 照合 | 結果 | 予定 | 実測 |
| --- | --- | --- | --- |
| acceptance/ に未コミットの変更がない | PASS | false | false |
| worker の Image ID | PASS | sha256:b36b2ccc547e8508084370a903c0abff888e15fa95f256a6875b73b7d4b77688 | sha256:b36b2ccc547e8508084370a903c0abff888e15fa95f256a6875b73b7d4b77688 |
| マニフェストのイメージ | PASS | sha256:b36b2ccc547e8508084370a903c0abff888e15fa95f256a6875b73b7d4b77688 | sha256:b36b2ccc547e8508084370a903c0abff888e15fa95f256a6875b73b7d4b77688 |

## 行ごとの結果

| 行 | 内容 | 結果 | 照合 | 外れ | 外れた照合・未評価の理由 |
| --- | --- | --- | --- | --- | --- |
| G6-FLOW | 合成 C2 の一貫ループと EvidenceKey の結び付き | PASS | 335 | 0 |  |
| G6-T1 | 附表：版と再生 | PASS | 90 | 0 |  |
| G6-T2 | 附表：出題と公平 | PASS | 110 | 0 |  |
| G6-T3 | 附表：参照負例a（P2 契約不合格） | PASS | 27 | 0 |  |
| G6-T4 | 附表：参照負例b（AST 非対応） | PASS | 27 | 0 |  |
| G6-T5 | 附表：結合負例 | PASS | 304 | 0 |  |
| G6-T6 | 附表：認可・保存 | PASS | 41 | 0 |  |
| G6-T7 | 附表：安全 | PASS | 21 | 0 |  |
| G6-T8 | 附表：主張 | 未評価 | 0 | 0 | 人の確認が要る：発表と README が対象と6要素を限定し、原典・合成例・実測を区別し、世界初・教育改善・著者判定を主張しないこと |
| G6-TICKET | 変更票（interfaces §9.10） | PASS | 47 | 0 |  |
| G6-RECORDING | 操作画面の録画 | 未評価 | 0 | 0 | 人の確認が要る：学生と教授の画面を実ブラウザで通した録画 |
| G6-CLEANUP | 自分のコンテナとサーバーの後片付け | PASS | 3 | 0 |  |

## 外れた照合

| 行 | 照合 | 予定 | 実測 |
| --- | --- | --- | --- |

## Run ごとの時間切れと基盤の失敗

| 区分 | Run | 時間切れのある Run | case_timeout の件数 | infra_error の Run | 初回の時間切れ | 再実行で直った件数 | 監督記録を読めない Run |
| --- | --- | --- | --- | --- | --- | --- | --- |
| ふつうの Run | 100 | 0 | 0 | 0 | 0 | 0 | 0 |
| わざと起こした Run | 12 | 7 | 28 | 2 | 28 | 0 | 0 |

case_timeout は再実行のあとに残った件数。初回の時間切れと再実行で直った件数に、監督記録を読めない Run の分は入っていない。

| サーバー | 答案 | 目的 | 凍結版 | 状態 | 件数 | case_timeout | infra の理由 | わざと | Run | 初回の時間切れ | 再実行で直った |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| main | probe | p2_contract | P2 | ok | 8 | 8 | null | true | run_9397ec207ea843ff990ca486242017fd | 8 | 0 |
| main | probe | f2p | P2 | ok | 3 | 3 | null | true | run_da91fb54da474e52a815e271fd2deada | 3 | 0 |
| main | probe | p2p | P2 | ok | 5 | 5 | null | true | run_1f7f1937483e4826ac39fafa73d55afb | 5 | 0 |
| main | probe | mutation | P2 | ok | 3 | 3 | null | true | run_06ce8a9fc65e4287866a47c2354227a6 | 3 | 0 |
| main | probe | mutation | P2 | ok | 3 | 3 | null | true | run_2aaa2af60a244dfbafe57112071340a3 | 3 | 0 |
| main | probe | mutation | P2 | ok | 3 | 3 | null | true | run_c9b9c92662b54d899213b44c7908f9c1 | 3 | 0 |
| main | probe | mutation | P2 | ok | 3 | 3 | null | true | run_e5fa8f60205f46b0a75aa627694e08df | 3 | 0 |
| no-podman | ？ | p1_contract | P1 | infra_error | 30 | 0 | supervisor: FileNotFoundError: [Errno 2] No such file or directory: 'podman' | true | run_0f27ff43e45c4de6bc9d63c71721d97a | 0 | 0 |
| no-podman | ？ | p1_contract | P1 | infra_error | 30 | 0 | supervisor: FileNotFoundError: [Errno 2] No such file or directory: 'podman' | true | run_110f8512831e49cdb2b5f2350cb3e4e5 | 0 | 0 |

## 附表の数値例

負例a・b の答案は、共通テンプレート（A1・A5・A7）の位置も特定できない書き方にした。カードのテンプレートだけが通らない答案では、設計 §5.1 の候補の順により共通テンプレートの学生版の出題になり、参照ペアにならない。

| 答案 | P1 | P2 | 形式率 | 変異 | M8① | M8② | 出所 | 理由 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| nega | 36 | 27 | 1 | 4/5 | 20 | -45 | reference | p2_contract_fail |
| negb | 32 | 48 | 1 | 4/5 | 20 | 0 | reference | ast_unmatched |
