# G4 の検収

| 項目 | 値 |
| --- | --- |
| 結果 | PASS |
| 件数 | PASS 5、FAIL 0、NOT_RUN 0、SKIP 0、未評価 0（予定 5） |
| 時間切れと基盤の失敗 | case_timeout 0 件、infra_error 0 件（worker の Run 10 件） |
| candidate_sha | dd264aaf2a1651fa31368c2b29ae366636d8e0af |
| worktree_head | dd264aaf2a1651fa31368c2b29ae366636d8e0af |
| acceptance_head | dd264aaf2a1651fa31368c2b29ae366636d8e0af |
| acceptance_dirty | false |
| fixed_commit | 97bfbabc5d2a6eb9e5cd44d4cbfc8cf411cfd788 |
| answer_key_version | K-2026.12.22-1 |
| image | sha256:b36b2ccc547e8508084370a903c0abff888e15fa95f256a6875b73b7d4b77688 |
| g4_sha256 | cf632e3a25bad00c0052b1a85a3ef69ee88a4cae3370228f61675220c6b319a2 |
| run_prefix | l7g4-1227193556 |
| started_jst | 2026-12-27T19:35:56+09:00 |
| ended_jst | 2026-12-27T19:36:03+09:00 |

## 前提の照合

| 照合 | 結果 | 予定 | 実測 |
| --- | --- | --- | --- |
| acceptance/ に未コミットの変更がない | PASS | false | false |
| 固定 commit からの materials/expected/ の差分 | PASS | [] | [] |
| 行の ID | PASS | ["G4-1", "G4-2", "G4-3", "G4-4", "G4-5"] | ["G4-1", "G4-2", "G4-3", "G4-4", "G4-5"] |
| イメージが手元にある | PASS | sha256:b36b2ccc547e8508084370a903c0abff888e15fa95f256a6875b73b7d4b77688 | sha256:b36b2ccc547e8508084370a903c0abff888e15fa95f256a6875b73b7d4b77688 |
| 残ったコンテナ | PASS | [] | [] |

## 予定と実測

| 行 | AC | 元版 予定 | 元版 実測 | 変異版 予定 | 変異版 実測 | 模擬回答 | 点 予定 | 点 実測 | 結果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| G4-1 | A2 | ["2026-12-22"] | ["2026-12-22"] | ["2026-12-15"] | ["2026-12-15"] | ["2026-12-15"] | 1 | 1 | PASS |
| G4-2 | A3 | [100] | [100] | [0] | [0] | [100] | 0 | 0 | PASS |
| G4-3 | A4 | ["ZeroPeriod", 0] | ["ZeroPeriod", 0] | ["success", 1] | ["success", 1] | ["success", 1] | 1 | 1 | PASS |
| G4-4 | A5 | ["B01", "B02"] | ["B01", "B02"] | ["B02", "B01"] | ["B02", "B01"] | ["B02", "B01"] | 1 | 1 | PASS |
| G4-5 | A1 | ["AlreadyLoaned"] | ["AlreadyLoaned"] | ["success"] | ["success"] | ["AlreadyLoaned"] | 0 | 0 | PASS |

## Run ごとの時間切れと基盤の失敗

| 行 | Run | 状態 | infra の理由 | case_timeout |
| --- | --- | --- | --- | --- |
| G4-1 | l7g4-1227193556-1-MUT-C2-A2-01-orig | ok | null | 0 |
| G4-1 | l7g4-1227193556-1-MUT-C2-A2-01-mut | ok | null | 0 |
| G4-2 | l7g4-1227193556-2-MUT-C1-A3-01-orig | ok | null | 0 |
| G4-2 | l7g4-1227193556-2-MUT-C1-A3-01-mut | ok | null | 0 |
| G4-3 | l7g4-1227193556-3-MUT-C6-A4-01-orig | ok | null | 0 |
| G4-3 | l7g4-1227193556-3-MUT-C6-A4-01-mut | ok | null | 0 |
| G4-4 | l7g4-1227193556-4-MUT-SH-A5-01-orig | ok | null | 0 |
| G4-4 | l7g4-1227193556-4-MUT-SH-A5-01-mut | ok | null | 0 |
| G4-5 | l7g4-1227193556-5-MUT-SH-A1-01-orig | ok | null | 0 |
| G4-5 | l7g4-1227193556-5-MUT-SH-A1-01-mut | ok | null | 0 |

## 版

| 行 | 元版 | 変異版 | Run（元版） | Run（変異版） | 秒 |
| --- | --- | --- | --- | --- | --- |
| G4-1 | 7197c185c02b91905ba286979e014d99fec412e21867c7870c330c2ac3e75b2b | 37ec13537f15850305e91d1f8ab4d883e0ca5693fb0b254bde58489cd1eec570 | l7g4-1227193556-1-MUT-C2-A2-01-orig | l7g4-1227193556-1-MUT-C2-A2-01-mut | 1.4 |
| G4-2 | 2960bd5478d69def3043bef36cab0c545e5b534be828ac50d8edc61e86303218 | 095e97aa8696327be5434339e362501ed116511a4629c09cb17bd9cfb691c77a | l7g4-1227193556-2-MUT-C1-A3-01-orig | l7g4-1227193556-2-MUT-C1-A3-01-mut | 1.3 |
| G4-3 | 294be918913363268dba58e02e0344f7541e506bcbb7a79e998cbab006e42c51 | 4771f662de420e8d63ed9d147ed2a674aeb748f09b3f002c5c35b79d6993a087 | l7g4-1227193556-3-MUT-C6-A4-01-orig | l7g4-1227193556-3-MUT-C6-A4-01-mut | 1.3 |
| G4-4 | 7197c185c02b91905ba286979e014d99fec412e21867c7870c330c2ac3e75b2b | ca3dc9144b5874e5b3f77b5b9b1dd4f7fd8f58ed26d52cbf6622847a24b62f13 | l7g4-1227193556-4-MUT-SH-A5-01-orig | l7g4-1227193556-4-MUT-SH-A5-01-mut | 1.2 |
| G4-5 | 7197c185c02b91905ba286979e014d99fec412e21867c7870c330c2ac3e75b2b | e8ae5ed3a94457207bc0cf1a514f9a4ae785cd6fcce4be75751e73880ddde017 | l7g4-1227193556-5-MUT-SH-A1-01-orig | l7g4-1227193556-5-MUT-SH-A1-01-mut | 1.4 |
