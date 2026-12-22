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

## Day 2 への引き継ぎ

- `src/n1/runner/_types.py` は interfaces.md §4 と同じ形の一時的な dataclass。L1 の `n1.contracts` ができたら置き換える。
- ハーネスは契約型（`CopySpec`・`LoanRecord`・`LibraryState`）を `library_submission` から取る前提で、契約の例外は `library_submission`／`library_contract` モジュールの定義を契約名、それ以外を `OtherException:<名前>` にしている。L0 の `library_contract.py` が決まったら合わせる。
- `compare` は `case_timeout/case_memory/case_output_limit` を `fail`、`malformed/missing` と step 数の不一致を `invalid` にしている（設計との照合は Day 2 に Opus が確認）。
