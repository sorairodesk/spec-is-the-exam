"""worker 内ハーネス（親）。1 Run = 1 container。ケースごとに子プロセスを作る（P2-2）。

stdin  : 監督が渡す JSON（コード・台本・上限・ケースごとの nonce）
fd 3   : 構造化結果（1 行 1 JSON）。学生コードの stdout/stderr とは別のチャネル
nonce  : 親だけが持ち、子（学生コードと同じプロセス）には渡さない
"""
import base64
import json
import os
import select
import signal
import subprocess
import sys
import time

CODE_DIR = "/tmp/code"
CHILD = "/opt/harness/child.py"


def _rss_bytes(pid):
    try:
        with open("/proc/%d/status" % pid) as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except OSError:
        pass
    return 0


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass


def run_case(script, limits):
    wall_s = limits["case_wall_ms"] / 1000.0
    mem_cap = limits["case_mem_bytes"]
    out_cap = limits["case_output_bytes"]
    res_r, res_w = os.pipe()

    def _pre():
        import resource
        # CPU 秒の保険（ケース壁時計と別）と、メモリの絶対上限（RSS 監視の取りこぼし対策）
        cpu = int(limits["case_wall_ms"] / 1000) + 1
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
        resource.setrlimit(resource.RLIMIT_AS, (mem_cap * 4, mem_cap * 4))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    t0 = time.monotonic()
    proc = subprocess.Popen(
        [sys.executable, "-I", CHILD, CODE_DIR, str(res_w)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        pass_fds=(res_w,), preexec_fn=_pre, start_new_session=True, close_fds=True)
    os.close(res_w)
    try:
        proc.stdin.write(json.dumps(script).encode())
        proc.stdin.close()
    except OSError:
        pass

    out_fd, err_fd = proc.stdout.fileno(), proc.stderr.fileno()
    bufs = {out_fd: bytearray(), err_fd: bytearray(), res_r: bytearray()}
    names = {out_fd: "stdout", err_fd: "stderr", res_r: "result"}
    open_fds = set(bufs)
    outcome = None
    out_total = 0
    while open_fds:
        remaining = wall_s - (time.monotonic() - t0)
        if remaining <= 0:
            outcome = "case_timeout"
            break
        r, _, _ = select.select(list(open_fds), [], [], min(0.01, remaining))
        for fd in r:
            data = os.read(fd, 65536)
            if not data:
                open_fds.discard(fd)
                continue
            if names[fd] == "result":
                if len(bufs[fd]) < 4 * 1024 * 1024:
                    bufs[fd] += data
            else:
                out_total += len(data)
                room = out_cap - len(bufs[fd])
                if room > 0:
                    bufs[fd] += data[:room]
                if out_total > out_cap:
                    outcome = "case_output_limit"
        if outcome:
            break
        if _rss_bytes(proc.pid) > mem_cap:
            outcome = "case_memory"
            break
    if outcome:
        _kill_group(proc)
    else:
        # 全 fd が閉じた＝子が終わりかけ。終了を待つ（残りの時間の範囲で）
        try:
            proc.wait(timeout=max(0.05, wall_s - (time.monotonic() - t0)))
        except subprocess.TimeoutExpired:
            outcome = "case_timeout"
            _kill_group(proc)
    proc.wait()
    wall_ms = int((time.monotonic() - t0) * 1000)
    os.close(res_r)

    stdout = bytes(bufs[out_fd])
    stderr = bytes(bufs[err_fd])
    if outcome is None and proc.returncode == 97:
        outcome = "case_memory"  # 子が MemoryError を捕まえた
    if outcome is None and proc.returncode in (-signal.SIGXCPU, -signal.SIGKILL):
        outcome = "case_timeout" if proc.returncode == -signal.SIGXCPU else "case_memory"
    steps = None
    if outcome is None:
        raw = bytes(bufs[res_r])
        try:
            obj = json.loads(raw.decode())
            steps = obj["steps"]
            if not isinstance(steps, list):
                raise ValueError
            outcome = "completed"
        except Exception:
            outcome = "missing" if not raw else "malformed"
    return {
        "outcome": outcome,
        "steps": steps if (outcome == "completed") else [],
        "wall_ms": wall_ms,
        "stdout_b64": base64.b64encode(stdout).decode(),
        "stderr_b64": base64.b64encode(stderr).decode(),
    }


def main():
    payload = json.loads(sys.stdin.buffer.read().decode())
    os.makedirs(CODE_DIR, exist_ok=True)
    for name, b64 in payload["code_files"].items():
        if "/" in name or name.startswith("."):
            raise SystemExit("bad file name")
        with open(os.path.join(CODE_DIR, name), "wb") as f:
            f.write(base64.b64decode(b64))
    chan = os.fdopen(3, "wb", buffering=0)
    for case in payload["cases"]:
        r = run_case(case["script"], payload["limits"])
        rec = {"run_id": payload["run_id"], "case_id": case["script"].get("case_id"),
               "request_nonce": case["request_nonce"], "result": r}
        chan.write((json.dumps(rec) + "\n").encode())
    chan.close()


if __name__ == "__main__":
    main()
