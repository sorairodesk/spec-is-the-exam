"""独立検収の直前に、この PC の CPU の状態を確かめる（interfaces §9.23）。ゲートの合否ではない。

  python3 acceptance/preflight.py [--runs 5] [--max-median 15] [--image-digest sha256:<64桁>]

参照実装の P1 契約の Run を、実 podman で続けて動かす。起動の仕方は G6 と同じで、1本ごとに新しい合成の答案を作る。
同じ版を凍結し直すと前の ok の Run が使い回されるため。記録は /tmp/n1-l7-preflight-*/ に置き、消さずに残す。
CPU 秒の中央値が上限を超える、case_timeout か infra_error が1件でもある、CPU の値が読めない、Run が予定の本数に
ならない、のどれかで終了コード 1。case_timeout は、再実行で直った初回の分も数える。
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import g6  # noqa: E402


def judge(cpu_usec: list, case_timeout: int, infra_error: int, *, runs: int, max_median: float) -> tuple[dict, list[str]]:
    """Run ごとの CPU 使用量（μs。読めなければ None）と件数から、CPU 秒の最小・中央・最大と、不合格の理由を返す。"""
    seconds = [v / 1_000_000 for v in cpu_usec if v is not None]
    stats = {k: f(seconds) if seconds else None for k, f in (("min", min), ("median", statistics.median), ("max", max))}
    reasons = []
    if len(cpu_usec) != runs:
        reasons.append(f"Run が {len(cpu_usec)} 本で、予定の {runs} 本と違う")
    if len(seconds) != len(cpu_usec) or not seconds:
        reasons.append(f"CPU の値が読めない Run が {len(cpu_usec) - len(seconds)} 本ある" if cpu_usec else "CPU の値がない")
    if seconds and stats["median"] > max_median:
        reasons.append(f"CPU 秒の中央値 {stats['median']:.2f} が {max_median:g} 秒を超える")
    if case_timeout:
        reasons.append(f"case_timeout が {case_timeout} 件ある")
    if infra_error:
        reasons.append(f"infra_error が {infra_error} 件ある")
    return stats, reasons


def cpu_usec(path: Path, run_id: str) -> int | None:
    """監督記録の cgroup_cpu_usage_usec。読めない記録、別の Run の記録、値がない記録は None。"""
    try:
        doc = json.loads(path.read_text("utf-8"))
        value = doc["cgroup_cpu_usage_usec"]
        return value if doc["run_id"] == run_id and type(value) is int and value >= 0 else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--src", type=Path, default=Path(__file__).resolve().parents[1], help="候補の作業ツリー")
    ap.add_argument("--runs", type=int, default=5, help="続けて動かす本数")
    ap.add_argument("--max-median", type=float, default=15.0, help="CPU 秒の中央値の目安")
    ap.add_argument("--image", default="localhost/n1-worker:d3", help="worker のイメージの名前")
    ap.add_argument("--image-digest", help="固定した worker の Image ID。渡すと、名前がこの ID を指すことを確かめる")
    args = ap.parse_args()
    if args.runs < 1:
        ap.error("--runs は1以上")
    args.src = args.src.resolve()
    image = g6.fixed_image(args.image, args.image_digest) if args.image_digest else common.image_id(args.image)
    if image is None:
        raise common.Refuse(f"イメージがない: {args.image}")
    tmp = Path(tempfile.mkdtemp(prefix="n1-l7-preflight-", dir="/tmp"))
    head = common.git(args.src, "rev-parse", "HEAD").strip()
    print(f"# preflight {common.now_jst()}\ncommit {head}\nimage {image}\ndata {tmp}")
    print("load average（開始） %.2f %.2f %.2f、CPU %d 個" % (*os.getloadavg(), os.cpu_count()), flush=True)

    student = g6.Student(args.src)
    errors, drives = [], {}
    srv = g6.Server(args.src, tmp / "main", image.removeprefix("sha256:"))
    try:
        for i in range(1, args.runs + 1):
            name = f"run{i}"
            try:
                drives[name] = d = g6.Drive(srv, student, name, None)
                d.author()
                state = d.freeze("P1", "p1").get("state")
                if state != "FROZEN":
                    errors.append(f"{name}: P1 凍結のあとの状態が {state}")
            except Exception as exc:  # noqa: BLE001  1本の失敗で、残りの本の数値を失わない
                errors.append(f"{name}: {type(exc).__name__}: {common.cell(str(exc), 400)}")
            print(common.now_jst(), name, flush=True)
    finally:
        srv.stop()

    # 同じ Run が使い回されていれば、ここで本数が足りなくなる
    rows = [r for r in g6.run_troubles([srv], drives) if r["purpose"] == "p1_contract"]
    cpu = [cpu_usec(srv.data / "runner" / "runs" / r["run_id"] / "supervisor.json", r["run_id"]) for r in rows]
    timeouts = [r["case_timeout"] if r["first_timeout"] is None else r["first_timeout"] for r in rows]
    infra = sum(r["status"] == "infra_error" for r in rows)
    stats, reasons = judge(cpu, sum(timeouts), infra, runs=args.runs, max_median=args.max_median)
    reasons += errors + [f"{r['drive']}: 監督記録と DB の時間切れを照合できない（{r['record_error']}）" for r in rows if r["record_error"]]

    print()
    print("\n".join(common.table(
        ["答案", "Run", "状態", "件数", "CPU 秒", "case_timeout（初回）", "infra の理由"],
        [[r["drive"], r["run_id"], r["status"], r["cases"], "読めない" if v is None else f"{v / 1_000_000:.2f}", n,
          r["infra_reason"] or ""] for r, v, n in zip(rows, cpu, timeouts)])))
    print()
    print("CPU 秒 " + "、".join(f"{label} {'なし' if stats[k] is None else format(stats[k], '.2f')}"
                              for k, label in (("min", "最小"), ("median", "中央"), ("max", "最大"))))
    print(f"Run {len(rows)} 本、case_timeout {sum(timeouts)} 件、infra_error {infra} 件")
    print("load average（終了） %.2f %.2f %.2f" % os.getloadavg())
    print("結果: " + (f"不合格（中央値の上限 {args.max_median:g} 秒）\n" + "\n".join(f"- {x}" for x in reasons)
                    if reasons else f"合格（中央値の上限 {args.max_median:g} 秒）"))
    return 1 if reasons else 0


if __name__ == "__main__":
    sys.exit(main())
