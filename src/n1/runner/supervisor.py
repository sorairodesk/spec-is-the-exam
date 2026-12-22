"""ホスト監督。1 Run につき 1 つの破棄 container を起動し、結果を回収する（設計 §3.2）。

学生コードはここでは import も exec もしない。container の中のハーネスだけが動かす。
"""
from __future__ import annotations

import base64
import datetime
import json
import os
import subprocess
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from typing import Any

from . import limits as limits_mod
from ._types import CaseResult, RunMeta, RunResult, StepObservation

IMAGE = os.environ.get("N1_WORKER_IMAGE", "localhost/n1-worker:d1")
JST = datetime.timezone(datetime.timedelta(hours=9))


def data_dir() -> str:
    return os.environ.get("N1_DATA_DIR", os.path.expanduser("~/n1-data"))


def _now() -> tuple[str, str]:
    t = datetime.datetime.now(datetime.timezone.utc)
    return t.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z", t.astimezone(JST).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "+09:00"


def image_digest(image: str = IMAGE) -> str:
    out = subprocess.run(["podman", "image", "inspect", "--format", "{{.Id}}", image],
                         capture_output=True, text=True, timeout=30)
    if out.returncode != 0:
        raise RuntimeError("image inspect failed: " + out.stderr.strip())
    return "sha256:" + out.stdout.strip().removeprefix("sha256:")


@dataclass
class ContainerRecord:
    """監督記録（1 container 分）。JSON で保存する。"""
    run_id: str
    container_name: str
    image: str
    image_digest: str
    limits_id: str
    limits: dict
    podman_args: list
    started_utc: str
    started_jst: str
    ended_utc: str
    ended_jst: str
    wall_ms: int
    exit_code: int | None
    cause: str                 # none | wall | cpu | memory | output | infra
    killed_by_supervisor: bool
    oom_killed: bool
    reclaimed: bool            # 終了後に container が残っていない
    reclaim_detail: str
    stdout_bytes_read: int
    stderr_bytes_read: int
    stdout_truncated: bool
    stderr_truncated: bool
    note: str = ""


class _Reader(threading.Thread):
    """上限までストリーミングで読み、超えたら flag を立てて以後は捨てる。"""

    def __init__(self, stream, cap: int, on_exceed=None):
        super().__init__(daemon=True)
        self.stream, self.cap, self.on_exceed = stream, cap, on_exceed
        self.buf = bytearray()
        self.total = 0
        self.exceeded = False

    def run(self):
        while True:
            chunk = self.stream.read1(65536) if hasattr(self.stream, "read1") else self.stream.read(65536)
            if not chunk:
                return
            self.total += len(chunk)
            room = self.cap - len(self.buf)
            if room > 0:
                self.buf += chunk[:room]
            if self.total > self.cap and not self.exceeded:
                self.exceeded = True
                if self.on_exceed:
                    self.on_exceed()


def _podman(*args, timeout=30):
    return subprocess.run(["podman", *args], capture_output=True, text=True, timeout=timeout)


def _container_exists(name: str) -> bool:
    out = _podman("ps", "-a", "--filter", "name=^%s$" % name, "--format", "{{.Names}}")
    return out.returncode != 0 or bool(out.stdout.strip())


def _reclaim(name: str) -> tuple[bool, str]:
    detail = []
    for _ in range(25):
        if not _container_exists(name):
            return True, "; ".join(detail) or "gone (removed by --rm)"
        rm = _podman("rm", "-f", name)
        detail.append("rm -f rc=%d" % rm.returncode)
        time.sleep(0.2)
    return False, "; ".join(detail)


def podman_run_args(name: str, lim: limits_mod.Limits, image: str, command: list[str] | None,
                    entrypoint: str | None) -> list[str]:
    args = [
        "podman", "run", "--rm", "--name", name, "-i",
        "--network=none", "--read-only", "--cap-drop=ALL",
        "--security-opt=no-new-privileges", "--user", "10001:10001",
        "--memory=%d" % lim.container_mem_bytes, "--memory-swap=%d" % lim.container_mem_bytes,
        "--cpus=%s" % lim.cpus, "--pids-limit=%d" % lim.pids,
        "--ulimit", "cpu=%d:%d" % (lim.run_cpu_s, lim.run_cpu_s + 1),
        "--ulimit", "core=0", "--ulimit", "nofile=256",
        "--tmpfs", "/tmp:rw,size=%d,mode=1777,noexec,nosuid" % lim.tmpfs_bytes,
        "--preserve-fds=1",
    ]
    if entrypoint is not None:
        args += ["--entrypoint", entrypoint]
    args.append(image)
    if command:
        args += command
    return args


def run_container(*, run_id: str, lim: limits_mod.Limits, stdin_bytes: bytes, image: str | None = None,
                  entrypoint: str | None = None, command: list[str] | None = None,
                  wall_s: float | None = None, record_dir: str | None = None,
                  note: str = "", inspect_oom: bool = False) -> tuple[ContainerRecord, bytes, bytes, bytes]:
    """container を 1 つ起動して回収する。戻り値は (監督記録, stdout, stderr, 構造化チャネル)。"""
    image = image or IMAGE
    name = "n1-run-%s-%s" % (run_id, uuid.uuid4().hex[:8])
    wall_s = wall_s if wall_s is not None else lim.run_wall_s
    digest = image_digest(image)
    args = podman_run_args(name, lim, image, command, entrypoint)
    if inspect_oom:
        args.remove("--rm")  # 確認用。終了後に inspect してから監督が rm -f で回収する
    started_utc, started_jst = _now()
    t0 = time.monotonic()

    r3, w3 = os.pipe()
    try:
        proc = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            close_fds=False,  # Python の fd は既定で非継承。dup2 した fd 3 だけが podman に渡る
            preexec_fn=lambda: os.dup2(w3, 3) if w3 != 3 else os.set_inheritable(3, True))
    finally:
        os.close(w3)

    kill_reason: list[str] = []
    out_r = _Reader(proc.stdout, lim.stream_cap_bytes, lambda: kill_reason.append("output"))
    err_r = _Reader(proc.stderr, lim.stream_cap_bytes, lambda: kill_reason.append("output"))
    chan_f = os.fdopen(r3, "rb", buffering=0)
    chan_r = _Reader(chan_f, lim.channel_cap_bytes, lambda: kill_reason.append("output"))
    for r in (out_r, err_r, chan_r):
        r.start()

    def feed():
        try:
            proc.stdin.write(stdin_bytes)
            proc.stdin.close()
        except OSError:
            pass
    threading.Thread(target=feed, daemon=True).start()

    killed = False
    while proc.poll() is None:
        if kill_reason or time.monotonic() - t0 > wall_s:
            if not kill_reason:
                kill_reason.append("wall")
            _podman("kill", name)
            killed = True
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
            break
        time.sleep(0.02)
    code = proc.wait()
    for r in (out_r, err_r, chan_r):
        r.join(timeout=5)
    wall_ms = int((time.monotonic() - t0) * 1000)
    for f in (proc.stdout, proc.stderr, chan_f):
        try:
            f.close()
        except OSError:
            pass
    # podman の event（journald）はこのホストで読めないため、OOM は --rm なしの確認用 Run
    # （inspect_oom=True）でだけ State.OOMKilled を直接読む。通常の Run は終了コードから推定する。
    oom = False
    if inspect_oom:
        out = _podman("inspect", "--format", "{{.State.OOMKilled}}", name)
        oom = out.stdout.strip() == "true"

    reclaimed, rdetail = _reclaim(name)
    ended_utc, ended_jst = _now()

    if killed:
        cause = kill_reason[0]
    elif oom:
        cause = "memory"
    elif code == 152:
        cause = "cpu"            # SIGXCPU（RLIMIT_CPU のソフト上限）
    elif code == 137:
        # SIGKILL。監督は kill していない。RLIMIT_CPU のハード上限は CPU 秒 >= run_cpu_s のときだけ
        # 起きる（壁時計 >= CPU 秒）。それ未満で SIGKILL なら cgroup の OOM とみなす。
        cause = "cpu" if wall_ms >= lim.run_cpu_s * 1000 else "memory"
        note = (note + "; " if note else "") + "cause inferred from exit 137 and wall time"
    elif code in (125, 126, 127) or code is None:
        cause = "infra"
    else:
        cause = "none"

    rec = ContainerRecord(
        run_id=run_id, container_name=name, image=image, image_digest=digest, limits_id=lim.limits_id,
        limits=asdict(lim), podman_args=args, started_utc=started_utc, started_jst=started_jst,
        ended_utc=ended_utc, ended_jst=ended_jst, wall_ms=wall_ms, exit_code=code, cause=cause,
        killed_by_supervisor=killed, oom_killed=oom, reclaimed=reclaimed, reclaim_detail=rdetail,
        stdout_bytes_read=out_r.total, stderr_bytes_read=err_r.total,
        stdout_truncated=out_r.exceeded, stderr_truncated=err_r.exceeded, note=note)
    if record_dir:
        os.makedirs(record_dir, exist_ok=True)
        with open(os.path.join(record_dir, "supervisor.json"), "w") as f:
            json.dump(asdict(rec), f, ensure_ascii=False, indent=2, sort_keys=True)
    return rec, bytes(out_r.buf), bytes(err_r.buf), bytes(chan_r.buf)


def run_cases(*, code_files: dict[str, bytes], case_scripts: list[dict], limits_id: str,
              run_meta: RunMeta) -> RunResult:
    """worker 1 つ = Run 1 つ。ケースごとに worker 内で子プロセスを作る。"""
    lim = limits_mod.get(limits_id)
    run_id = run_meta.run_id
    rdir = os.path.join(data_dir(), "runs", run_id)
    nonces = {}
    cases_payload = []
    for s in case_scripts:
        n = uuid.uuid4().hex
        nonces[s["case_id"]] = n
        cases_payload.append({"request_nonce": n, "script": s})
    payload = json.dumps({
        "run_id": run_id,
        "code_files": {k: base64.b64encode(v).decode() for k, v in code_files.items()},
        "cases": cases_payload,
        "limits": {"case_wall_ms": lim.case_wall_ms, "case_mem_bytes": lim.case_mem_bytes,
                   "case_output_bytes": lim.case_output_bytes},
    }).encode()
    started = _now()[0]
    log_ref = os.path.join(rdir, "supervisor.json")
    try:
        rec, out, err, chan = run_container(run_id=run_id, lim=lim, stdin_bytes=payload, record_dir=rdir)
    except Exception as e:  # 起動失敗・ホスト障害・監督の異常
        return RunResult(run_id, "n1.run/v1", "infra_error", "supervisor: %r" % (e,), "", limits_id, (),
                         started, _now()[0], log_ref)

    infra = None
    if rec.cause in ("infra", "wall", "output", "memory", "cpu") or not rec.reclaimed:
        infra = "worker terminated: cause=%s exit=%s reclaimed=%s" % (rec.cause, rec.exit_code, rec.reclaimed)
    results: dict[str, CaseResult] = {}
    malformed: set[str] = set()
    for line in chan.splitlines():
        try:
            o = json.loads(line.decode())
            cid, nonce, r = o["case_id"], o["request_nonce"], o["result"]
        except Exception:
            continue
        if cid not in nonces or nonces[cid] != nonce or cid in results:
            malformed.add(cid)
            continue
        os.makedirs(rdir, exist_ok=True)
        refs = []
        for key in ("stdout_b64", "stderr_b64"):
            p = os.path.join(rdir, "%s.%s" % (cid, key[:6]))
            with open(p, "wb") as f:
                f.write(base64.b64decode(r.get(key, "")))
            refs.append(p)
        steps = tuple(StepObservation(s["index"], s["kind"], s.get("value"), s.get("exception"))
                      for s in r.get("steps", []))
        results[cid] = CaseResult(cid, nonce, r["outcome"], steps, refs[0], refs[1], int(r.get("wall_ms", 0)))
    cases = []
    for s in case_scripts:
        cid = s["case_id"]
        if cid in malformed:
            cases.append(CaseResult(cid, nonces[cid], "malformed", (), None, None, 0))
        elif cid in results:
            cases.append(results[cid])
        else:
            cases.append(CaseResult(cid, nonces[cid], "missing", (), None, None, 0))
    return RunResult(run_id, "n1.run/v1", "infra_error" if infra else "ok", infra, rec.image_digest,
                     limits_id, tuple(cases), rec.started_utc, rec.ended_utc, log_ref)
