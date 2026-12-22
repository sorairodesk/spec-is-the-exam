# 隔離 PoC 報告（L2、2026-12-22 Day 1）

配備先：thinkpad-server（Ubuntu、podman 4.9.3、rootless、cgroup v2）。実行時刻は 2026-12-22 09:10〜09:11 JST（00:10〜00:11 UTC）。教材は使わず、採点対象外のダミー（`tests/l2/dummy/`）だけを使った。学生コード（ダミーを含む）はホストで import も exec もしていない。

## 判定の要約

| 受け入れ条件 | 判定 |
|---|---|
| 1 worker イメージ | PASS |
| 2 監督（1 Run 1 破棄 container、隔離フラグ、チャネル分離、出力上限） | PASS |
| 3 強制終了と回収（podman kill → 回収確認） | PASS |
| 4 ダミー隔離テスト 1 件 | PASS |
| 5 CPU 超過・メモリ超過・ネット遮断・読取り専用 | PASS（ただし CPU とメモリの原因は推定を含む。下記） |
| 6 ケース単位と infra_error の分離 | PASS |
| 7 上限 `L-2026.12.22-1` の固定 | PASS |
| 9 永続ディスク | PASS |

総合：この配備先で隔離 PoC は合格。設計 §9 の縮退（固定教材モード）には入らない。ただし下の「効かなかった・弱い点」を Day 2 以降の課題として残す。

## 手順

1. `podman build -t localhost/n1-worker:d1 -f runner/Containerfile runner`（ベースは `docker.io/library/python:3.12-slim`。取得済みのものを使用）。
2. `python3 -m unittest discover -s tests/l2 -t .`（20 件）。統合試験は監督 `n1.runner.supervisor` を通して container を起動し、記録を `~/n1-data/runs/poc-<時刻>-<名前>/supervisor.json` に残す。
3. 試験後に `podman ps -a` が空であることを確認（各試験の tearDown でも確認）。

イメージ digest（`podman image inspect` の Id）：
`sha256:8742017639728845d54fc9389d4e0a38fa127ac7ace4a761dd9a9b6aa84af522`
（Python 3.12、非 root `worker` uid 10001、ハーネス `/opt/harness`。`localhost/n1-worker:d1`）

## 監督が付ける container 設定（確認済み）

`--rm --network=none --read-only --cap-drop=ALL --security-opt=no-new-privileges --user 10001:10001 --memory=384MiB --memory-swap=384MiB（同値） --cpus=1 --pids-limit=64 --ulimit cpu=30:31 --tmpfs /tmp:rw,size=16MiB,noexec,nosuid --preserve-fds=1`。ボリューム・マウントは付けない（DB・鍵・期待値・作業領域は入らない）。コードと台本は stdin（JSON）で渡し、構造化結果は fd 3 で返す。学生の stdout/stderr は子プロセスのパイプに閉じ込め、ハーネスが 1 ケース 64 KiB で切る。監督は container の stdout/stderr を 64 KiB まで保持し、超えたら `podman kill` する。

container 内で実測した状態（`test_network_blocked_and_readonly`）：
`{"net": "blocked:OSError", "/etc/n1_probe": "denied", "/opt/harness/x": "denied", "/home/n1_probe": "denied", "tmp": "written", "uid": 10001, "CapEff": 0000000000000000, "NoNewPrivs": 1, "n1data が見える": false}`。

## 各試験の監督記録（最終実行 `poc-20261222T091050-*`、時刻は UTC / JST）

| 試験 | 原因 | 上限 | 開始（UTC / JST） | 終了コード | OOM | 回収 |
|---|---|---|---|---|---|---|
| ダミー隔離（dummy） | none | — | 00:11:03.560Z / 09:11:03.560 | 0 | なし | 済（`--rm`） |
| CPU 超過（cpu） | cpu | RLIMIT_CPU 2 秒（ハード 3 秒）、`--cpus=1` | 00:10:57.733Z / 09:10:57.733 | 137（3.37 秒） | なし | 済 |
| メモリ超過（memory） | memory | 96 MiB（swap 同値） | 00:11:04.785Z / 09:11:04.785 | 137（0.22 秒） | 下記 | 済 |
| 実時間超過（wall） | wall（監督が `podman kill`） | 3 秒 | 00:11:07.101Z / 09:11:07.101 | 137 | なし | 済 |
| 出力超過（output） | output（監督が `podman kill`） | 64 KiB | 00:11:06.463Z / 09:11:06.463 | 137 | なし | 済 |
| 永続ディスク（persist） | none | — | 00:11:06.818Z / 09:11:06.818 | 0 | なし | 済 |

全記録に image digest（上記）、上限値（`limits`）、`podman_args`、`reclaimed: true` が入っている。回収は終了後に `podman ps -a --filter name=^…$` で container が残っていないことを確かめて記録している。

## 効かなかった・弱い点（正直な記録）

1. **OOM の直接確認が podman 経由でできない（弱い）。** podman 4.9.3 rootless では、実際に cgroup の OOM kill が起きても `podman inspect` の `State.OOMKilled` が `false` のまま（`OOM_INSPECT State.OOMKilled = False`）。podman events は journald で、このホストでは読めなかった。代替として、(a) container 内で子を OOM させ `/sys/fs/cgroup/memory.events` の `oom_kill` が 1 になり子が -9 で死ぬことを確認した（`OOM_CGROUP {'child_rc': -9, 'oom_kill': 1}`）、(b) 通常の Run では「終了コード 137、監督は kill していない、壁時計が CPU 上限未満」を memory と推定する。監督記録の `note` に推定であることを残す。判定：メモリ上限の**強制は PASS**、**原因の記録は推定を含む**。Day 2 の案：ハーネスが Run 終了時に `memory.events` を構造化チャネルへ出す。
2. **CPU 超過の原因も推定を含む。** CPU の上限は `--cpus`（cgroup）と RLIMIT_CPU の併用。`--cpus=0.25` は実測で CPU 時間／壁時計 0.26 となり強制されていた（`CPUS_PROBE`）。ただし「上限に達して止まった」原因の判別は、終了コード 137/152 と壁時計から推定する。`podman info` は cpu controller を一覧に出さなかったが、実測では `--cpus` は効いた。
3. **監督が kill するまでに読む量。** 出力超過では `podman kill` が効くまでの間に約 4.9 MB を読んだ（保持は 64 KiB で打ち切り、残りは捨てる）。上限は「保持量」と「kill 発動」の両方で守っているが、読み取り量そのものは 64 KiB に収まらない。
4. **学生コードの自己申告について。** 子プロセスは構造化チャネル（fd 3 と nonce）に触れられない（nonce はハーネス親だけが持つ）。ただし観測値そのものは学生コードが作るため、同じ uid の子が偽の観測値を返すことは防げない（設計 §3.2 のとおり、識別子は正しさの証明ではない）。stdout に偽の結果を書いても無視されることは `test_forged_nonce_is_malformed` で確認した。

## 実測値と固定した上限 `L-2026.12.22-1`

実測：空の Python の VmHWM 約 14 MiB。ダミー Run は container 全体 約 0.5〜0.6 秒、1 ケース 約 0.15〜0.25 秒。無限ループは 3 秒で `case_timeout`、128 MiB 超の確保は 約 0.2〜0.7 秒で `case_memory`、無限出力は 約 0.6 秒で `case_output_limit`。

固定値（`src/n1/runner/limits.py`）：1 ケース 3 秒、128 MiB（RSS）、出力 64 KiB。Run 全体は実時間 60 秒、CPU 30 秒、container メモリ 384 MiB（swap 同値）、PID 64、`/tmp` 16 MiB。

## ケース単位の超過と infra_error（P2-6）

`test_case_level_limits`：学生コードの無限ループ・メモリ確保・無限出力は、それぞれ `case_timeout`・`case_memory`・`case_output_limit` になり、`RunResult.status` は `ok` のまま、後続のケースは完了した。`test_infra_error_on_missing_image`：イメージが無い（起動失敗）場合は `status=infra_error`、`cases=()`。worker 全体が実時間・出力・メモリ・CPU で強制終了された場合も `infra_error`。

## 永続ディスク

`~/n1-data`（`/dev/nvme0n1p2`、ルートと同じ SSD）に書いたファイル `persist-probe-<時刻>.txt` は、container の起動・破棄を挟んだ後も残っていた。container からは `/home/ubuntu/n1-data` も `/n1-data` も見えない。

## 改訂（Day 2、L-2026.12.22-2）

PR #2 の自動レビューの指摘（P0 の 1〜4、P1 の 5〜14、あわせて 15・16）を直した。上の Day 1 の節は当時の記録として残す。実測は 2026-12-22 11:58〜12:00 JST に thinkpad-server で行った。

イメージは `localhost/n1-worker:d2`、digest は `sha256:e04e987d69d7244339fae34eb5b63df60f29dbc7be7e14fe52819aca06dd37ad`。試験は `python3 -m unittest discover -s tests/l2 -t .` で 53 件、すべて成功した。うち `test_isolation.py` の統合試験は 29 件で、各試験の後に `podman ps -a` が空であることを確かめた。

### 構成の変更

- ハーネス親（`runner/harness/main.py`）は container の PID 1 として動く。台本の解釈、`$X` 参照の解決、観測値の組み立ては親が行う。学生モジュールを import するのは、ケースごとに作る学生プロセス（`runner/harness/student_host.py`）だけである。親は 1 手順ずつ「呼び出し名と符号化した引数」を送り、学生プロセスは「JSON にした戻り値」か「例外のクラス名」だけを返す。応答には、親が手順ごとに発行する一回限りのトークンを付けさせる。
- 提出コードはディスクに置かない。学生プロセスがメモリ上で import する。
- 監督は container の cgroup（ホスト側の `/sys/fs/cgroup/<CgroupPath>`）を 50 ms ごとに読む。`cpu.stat` の `usage_usec` が Run 全体の上限（30 秒）を超えたら、`cgroup.kill`、`podman kill`、podman クライアントの kill の順に止める。
- 監督の起動後の経路は try/finally で囲んだ。後始末の各段は失敗しても次の段へ進み、失敗は記録の `error` に残す。

### 指摘ごとの実測

| 番号 | 指摘 | 回帰試験（攻撃側の学生コード） | 実測の結果 |
|---|---|---|---|
| P0-1 | ケース進行を学生プロセスの外へ | `test_p0_1_student_cannot_reach_harness`。`/proc/1/fd/3`・`/proc/1/environ`・`/proc/1/mem` を開く、PID 1 へ SIGINT・SIGTERM・SIGKILL・SIGSTOP を送る、誤ったトークンで偽の応答を書く、呼び出し元のフレームから正しいトークンを盗んで偽の応答を書く | 開くのはどれも `PermissionError`、fd 3 は閉じている。シグナルを送っても PID 1 は止まらず、後続のケースは `completed`。偽の応答を書いたケースは 3 つとも `malformed` |
| P0-2 | Run 全体の CPU 時間の上限 | `test_p0_2_run_cpu_cumulative_cgroup`。1 ケース 2 秒 CPU を使う 20 ケース | 30.2 秒で停止した（13 ケース完了）。`cause: cpu`、`cause_basis: cgroup`、`cgroup_cpu_usage_usec: 30010868`、`kill_detail: ["cgroup.kill ok", "podman kill rc=125"]`、`reclaimed: true`、`status: infra_error` |
| P0-3 | 提出コードを読み取り専用、ケースごとの一時ディレクトリ | `test_p0_3_submission_readonly_and_case_dirs_wiped`。`__file__`・`/opt/harness/*.py`・見つけた `.py` を書き換える、`/tmp`・作業ディレクトリ・`/dev/mqueue`（`mq_open`）・SysV の共有メモリとメッセージキューに印を残す | 書き換えはどれも失敗した。次のケースでは `VERSION` が `orig` のまま、`/tmp` は `case-1` だけ、作業ディレクトリは空、mqueue は空、`shmget`・`msgget` は -1 |
| P0-4 | 全経路で kill・回収・記録 | `test_p0_4_podman_kill_timeout_still_reclaims`（`podman kill` をタイムアウトさせる）、`test_p0_4_exception_after_launch_still_reclaims`（起動直後に監督の中で例外を起こす）、`test_p0_4_unconfirmed_reclaim_is_recorded`（回収を確かめられない状況を作る） | 1 つ目は `kill_detail: ["cgroup.kill ok", "podman kill failed: TimeoutExpired"]` で回収済み。2 つ目は `kill_detail: ["cgroup.kill skipped (no cgroup path)", "podman kill rc=125", "podman client killed"]`、`reclaim_detail: "rm -f rc=0"` で回収済み、`error` に例外を記録。3 つ目は `reclaimed: false` と理由（`rm -f rc=0` の繰り返し）を記録し、`status: infra_error` |
| P1-5 | ケースのメモリを子孫込みに | `test_p1_5_grandchild_memory`。孫プロセスで 150 MiB を確保する | `case_memory`（`x_note: rss of case processes`）。孫と子の 2 つを kill して回収した。後続のケースは `completed` |
| P1-6 | 正常終了でも子孫を回収 | `test_p1_6_daemonized_grandchild_reaped`。二重 fork と `setsid` でデーモン化した孫を残して正常に返る | 次のケースから見えるプロセスは PID 1 と自分だけ。`x_cleanup: {"killed": 2, "all_reaped": true, "wiped": true}` |
| P1-7 | 安全な識別子 | `test_p1_7_unsafe_case_id_rejected`、`test_protocol.SafeIdTest`。`../../../etc/n1`、`../run`、`a/b`、重複 | 起動前に `ValueError`。保存先は `resolve()` の後に Run のディレクトリ内か確かめる |
| P1-8 | run_id・case_id・nonce の照合 | `test_protocol.ParseChannelTest`。別の run_id、別の nonce、重複、未知の case_id | どれも、そのケースが `malformed`（未知の case_id は無視して記録） |
| P1-9 | 構造化結果のスキーマ検証 | `ParseChannelTest.test_bad_shapes_are_malformed`（`steps: [{}]` など 13 通り）、`test_garbage_does_not_raise`、`test_p1_9_weird_return_values_do_not_break_supervisor`（5000 桁の int、float、自己参照のリスト、`__class__` を壊した例外、2 MiB の戻り値） | 形の違反は `malformed`。監督は例外で落ちない。学生の戻り値は `{"type": "unobservable:ValueError"}`・`{"type": "float"}` などの観測値になり、2 MiB の応答は `case_output_limit` |
| P1-10 | 予期しない非ゼロ終了は infra_error | `test_p1_10_unexpected_exit_is_infra`。ファイル名 `bad/name.py` を渡す、`sys.exit(3)` | `cause: infra`、`cause_basis: exit_code`、`exit_code: 2`、`status: infra_error` |
| P1-11 | 出力超過を読み取り後にも確かめる | `test_p1_11_burst_then_exit_is_output`（上限 + 1 バイトを書いてすぐ終わる。stdout と stderr の両方）、`test_p1_11_case_output_written_right_before_reply`（応答の直前に stdout と stderr へ合計で上限 + 1 バイト） | container は `cause: output`、ケースは `case_output_limit`。ハーネスはケースの全プロセスを止めた後に stdout/stderr を EOF まで読み、上限を確かめる |
| P1-12 | `$new` の衝突検査に既存 ID | `test_p1_12_student_reuses_initial_loan_id`（学生の `borrow` が初期貸出の ID `X1` を返す）、`test_compare` の 2 件 | `fail`、`reason: id_collision`。`compare` に省略可能な `script=` を足し、台本の `initial_loans` の ID も既存の ID に入れる |
| P1-13 | 学生定義の例外は契約例外ではない | `test_p1_13_student_defined_exception`。学生が定義した `ZeroPeriod`・`LibraryError`、契約の `ZeroPeriod` の派生、`__module__` を偽った `ZeroPeriod` | 契約の `ZeroPeriod` だけが `ZeroPeriod`。ほかは `OtherException:ZeroPeriod`・`OtherException:LibraryError` |
| P1-14 | 要素ごとの `$raw` を優先 | `test_p1_14_raw_element`、`test_protocol.EncodeStepTest`。`copies: [{"$raw": "bad"}, {...}, {"$raw": 5}]`、`initial_loans: [{"$raw": {...}}]` | 学生側で `str`・`CopySpec`・`int`・`dict` を受け取る |
| 15 | 要約に oom_kill と CPU、cause の根拠 | `test_summary_carries_oom_and_cpu`、`test_case_memory_oom_inside_case`（ケースの中で container の OOM を起こす） | 要約は `{"cases_run": 2, "oom_kill": 0, "cgroup_cpu_usage_usec": 575762, "children_cpu_ms": 433, "self_cpu_ms": 142}` の形。OOM の試験では要約の `oom_kill: 1`、ケースは `case_memory`（`x_note: cgroup oom_kill`）。監督記録の `cause_basis` は `harness_summary`・`cgroup`・`supervisor`・`exit_code`・`inferred` のどれか |
| 16 | 上限の版 | `limits.py` | `L-2026.12.22-2`。値は -1 と同じで、`run_cpu_s` の意味を cgroup の累積に改め、`case_frame_bytes`（1 MiB）を足した |

### 監督記録の例（ダミーの Run、`poc-20261222T115849-dummy`）

```json
{"cause": "none", "cause_basis": "harness_summary", "reclaimed": true,
 "reclaim_detail": "gone (removed by --rm)", "cgroup_cpu_usage_usec": 290936,
 "harness_summary": {"cases_run": 1, "cgroup_cpu_usage_usec": 331795, "children_cpu_ms": 196,
                     "oom_kill": 0, "self_cpu_ms": 135},
 "cases": {"DUMMY-01": {"outcome": "completed", "x_note": "",
                        "x_cleanup": {"killed": 1, "all_reaped": true, "wiped": true}}}}
```

### Day 1 の弱い点のその後

1. OOM の確認：ハーネスが Run の終わりに `memory.events` の `oom_kill` を要約へ出し、監督は cgroup の値もホスト側から読む。どちらも取れずに 137 で終わったときだけ、`cause_basis: inferred` にする。
2. CPU の原因：監督が cgroup の `usage_usec` を根拠に止める（`cause_basis: cgroup`）。RLIMIT_CPU は、プロセス単位の予備として上限 + 1 秒に置いた。
3. 監督が kill するまでに読む量は、Day 1 と変わらない。
4. 学生コードの自己申告：観測値は、今も学生プロセスが返す値である。ただし、ケースの進行、outcome、結果の行（run_id・case_id・nonce）は親が作るので、学生コードは手順の数や他のケースの結果を変えられない。

### 残る課題

- 学生プロセスが応答の前に終わると（`os._exit` など）、そのケースは `missing`（判定は invalid）になる。学生コードがわざと自分のケースを invalid にできる経路が残る。fail にするかどうかは採点の方針として決める必要がある。
- 戻り値の正規化は dict を扱わない（`{"type": "dict"}` になる）。契約の戻り値に dict が無い前提である。
- 契約モジュール `library_contract.py` は、呼び出し側が `code_files` に公式のものを入れる前提である。学生が同じ名前のファイルを出しても、上書きされるよう呼び出し側で揃える必要がある。

## Day 2 への引き継ぎ

- `src/n1/runner/_types.py` は interfaces.md §4 と同じ形の一時的な dataclass。L1 の `n1.contracts` ができたら置き換える。
- （Day 2 で改訂）契約型（`CopySpec`・`LoanRecord`・`LibraryState`）と契約の例外は `library_contract` から取る。例外は、`library_contract` で定義されたクラスそのものだけを契約名にし、それ以外を `OtherException:<名前>` にする。
- `compare` は `case_timeout/case_memory/case_output_limit` を `fail`、`malformed/missing` と step 数の不一致を `invalid` にしている（設計との照合は Day 2 に Opus が確認）。
