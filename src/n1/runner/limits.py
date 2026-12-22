"""資源上限の版固定。Day 1 の実測（docs/reports/isolation-poc-2026-12-22.md）で決めた値。

実測（thinkpad-server、podman 4.9.3、rootless）：空の Python の VmHWM は約 14 MiB、通常 1 ケースは
約 0.15〜0.25 秒。128 MiB 超の確保は約 0.2〜0.7 秒で case_memory、無限出力は約 0.6 秒で
case_output_limit になる。目安（3 秒・128 MiB・64 KiB）に十分な余裕があるため、目安のまま固定した。
"""
from __future__ import annotations

from dataclasses import dataclass

MiB = 1024 * 1024


@dataclass(frozen=True)
class Limits:
    limits_id: str
    case_wall_ms: int          # 1 ケースの実時間
    case_mem_bytes: int        # 1 ケースの RSS 上限（harness が監視）
    case_output_bytes: int     # 1 ケースの stdout/stderr 上限
    run_wall_s: int            # Run 全体の実時間（超過で監督が podman kill）
    run_cpu_s: int             # Run 全体の CPU 秒（RLIMIT_CPU。rootless では cgroup の cpu が使えないため）
    container_mem_bytes: int   # --memory と --memory-swap（同値）
    pids: int                  # --pids-limit
    cpus: str                  # --cpus（rootless では強制されない。記録のため）
    tmpfs_bytes: int           # /tmp のサイズ
    stream_cap_bytes: int      # 監督が読む container の stdout/stderr 上限
    channel_cap_bytes: int     # 構造化チャネルの上限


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
}


def get(limits_id: str) -> Limits:
    try:
        return _LIMITS[limits_id]
    except KeyError:
        raise KeyError("unknown limits_id: %s" % limits_id) from None
