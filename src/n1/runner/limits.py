"""資源上限の版固定。実測は docs/reports/isolation-poc-2026-12-22.md。

L-2026.12.22-1（Day 1）：実測（thinkpad-server、podman 4.9.3、rootless）で、空の Python の VmHWM は
約 14 MiB、通常 1 ケースは約 0.15〜0.25 秒。目安（3 秒・128 MiB・64 KiB）のまま固定した。

L-2026.12.22-2（Day 2 改訂）：値は -1 と同じ。意味を次のとおり改めた。
- run_cpu_s は Run 全体（container の cgroup の cpu.stat usage_usec）の累積 CPU 秒。監督がホスト側から
  監視し、超えたら worker 全体を強制終了する（-1 では RLIMIT_CPU のプロセス単位だった）。
- case_mem_bytes はケースに属する全プロセス（子孫を含む）の RSS の合計。
- case_frame_bytes を足した。学生プロセスが返す 1 手順の応答（JSON）の上限。
"""
from __future__ import annotations

from dataclasses import dataclass

MiB = 1024 * 1024


@dataclass(frozen=True)
class Limits:
    limits_id: str
    case_wall_ms: int          # 1 ケースの実時間
    case_mem_bytes: int        # 1 ケースの RSS 上限（ハーネスが子孫込みで監視）
    case_output_bytes: int     # 1 ケースの stdout/stderr 上限
    run_wall_s: int            # Run 全体の実時間（超過で監督が強制終了）
    run_cpu_s: int             # Run 全体の CPU 秒（-2 から cgroup の累積。超過で監督が強制終了）
    container_mem_bytes: int   # --memory と --memory-swap（同値）
    pids: int                  # --pids-limit
    cpus: str                  # --cpus
    tmpfs_bytes: int           # /tmp のサイズ
    stream_cap_bytes: int      # 監督が読む container の stdout/stderr 上限
    channel_cap_bytes: int     # 構造化チャネルの上限
    case_frame_bytes: int = 1 * MiB  # 学生プロセスの 1 手順の応答の上限（-2 で追加）


_LIMITS = {
    "L-2026.12.22-1": Limits(
        limits_id="L-2026.12.22-1",
        case_wall_ms=3000,
        case_mem_bytes=128 * MiB,
        case_output_bytes=64 * 1024,
        run_wall_s=60,
        run_cpu_s=30,
        container_mem_bytes=384 * MiB,
        pids=64,
        cpus="1",
        tmpfs_bytes=16 * MiB,
        stream_cap_bytes=64 * 1024,
        channel_cap_bytes=4 * MiB,
    ),
    "L-2026.12.22-2": Limits(
        limits_id="L-2026.12.22-2",
        case_wall_ms=3000,
        case_mem_bytes=128 * MiB,
        case_output_bytes=64 * 1024,
        run_wall_s=60,
        run_cpu_s=30,
        container_mem_bytes=384 * MiB,
        pids=64,
        cpus="1",
        tmpfs_bytes=16 * MiB,
        stream_cap_bytes=64 * 1024,
        channel_cap_bytes=4 * MiB,
        case_frame_bytes=1 * MiB,
    ),
}

CURRENT = "L-2026.12.22-2"


def get(limits_id: str) -> Limits:
    try:
        return _LIMITS[limits_id]
    except KeyError:
        raise KeyError("unknown limits_id: %s" % limits_id) from None
