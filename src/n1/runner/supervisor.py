"""ホスト監督。1 Run につき 1 つの破棄 container を起動し、結果を回収する（設計 §3.2）。

学生コードはここでは import も exec もしない。container の中のハーネスだけが動かす。

Day 2 の改訂（L-2026.12.22-2）：
- Run 全体の CPU は、container の cgroup（ホストの /sys/fs/cgroup/<CgroupPath>）の cpu.stat の
  usage_usec を監督が 50 ms ごとに読み、上限を超えたら worker 全体を強制終了する（P0-2）。
- 起動後のすべての経路を try/finally で囲み、強制終了・回収確認・監督記録を必ず試みる（P0-4）。
  強制終了は cgroup.kill への書き込み、podman kill、podman クライアントの kill の順に試す。
- 構造化結果は run_id・case_id・nonce を照合し、形を検査する。違反は malformed（P1-8、P1-9）。
- 監督記録の cause は、ハーネスの Run 終わりの要約（memory.events の oom_kill、CPU）か、監督が読んだ
  cgroup の値を根拠に書く。根拠が取れないときは cause_basis を "inferred" にする（interfaces §9.3）。
"""
from __future__ import annotations

import base64
import binascii
import datetime
import hashlib
import json
import os
import re
import subprocess
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from n1.contracts import CaseResult, RunResult, StepObservation

from . import limits as limits_mod

# d3：サブフォルダとパッケージの提出を import できるハーネス（interfaces §9.8）。ハーネスはイメージに焼き込む
IMAGE = os.environ.get("N1_WORKER_IMAGE", "localhost/n1-worker:d3")
# 公式の契約モジュール（interfaces §9.2）。run_cases は学生が出した library_contract.py を必ずこれで置き換える。
REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACT_PATH = REPO_ROOT / "materials" / "public" / "library_contract.py"
CONTRACT_NAME = "library_contract.py"
JST = datetime.timezone(datetime.timedelta(hours=9))
CGROUP_ROOT = "/sys/fs/cgroup"
SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
OUTCOMES = ("completed", "case_timeout", "case_memory", "case_output_limit", "malformed", "missing")
KINDS = ("state", "return", "raise")
RETRY_DIR = "retry1"  # 時間切れのケースの 2 回目の Run の監督記録とケース出力を置く場所（<run_id>/ の下）


@dataclass(frozen=True)
class RunMeta:
    """run_cases の呼び出し情報（interfaces §7 の L2）。n1.contracts に無いのでここに置く。

    code_role は変異の Run（purpose=mutation）で、コードが原版（"original"）か変異版（"mutant"）か。
    podman の実行には使わない。偽の実行器（FakeRunner）が返す観測を選ぶのにだけ使う。
    """
    run_id: str
    exam_version_id: str | None = None
    attempt_id: str | None = None
    snapshot_id: str | None = None
    code_role: str | None = None


DEFAULT_DATA_DIR = "~/n1-data"


def resolve_data_dir(preferred: str | os.PathLike | None = None) -> str:
    """監督記録を置くデータディレクトリ。環境変数 N1_DATA_DIR、preferred、~/n1-data の順に決める。

    preferred はアプリのデータディレクトリ（serve --data、Config.data_dir）。
    """
    env = os.environ.get("N1_DATA_DIR")
    if env:
        return env
    if preferred:
        return os.path.expanduser(os.fspath(preferred))
    return os.path.expanduser(DEFAULT_DATA_DIR)


def data_dir() -> str:
    return resolve_data_dir(None)


def _now() -> tuple[str, str]:
    t = datetime.datetime.now(datetime.timezone.utc)
    return t.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z", t.astimezone(JST).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "+09:00"


# ---------------------------------------------------------------- 識別子と保存先（P1-7）

def is_safe_id(s: Any) -> bool:
    return isinstance(s, str) and bool(SAFE_ID.match(s)) and ".." not in s and s != "."


def safe_join(base: str, *names: str) -> str:
    """base の中に収まるパスだけを返す。外へ出るなら ValueError。"""
    root = Path(base).resolve()
    p = root.joinpath(*names).resolve()
    if p != root and root not in p.parents:
        raise ValueError("path escapes %s" % base)
    return str(p)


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
    ended_utc: str = ""
    ended_jst: str = ""
    wall_ms: int = 0
    launched: bool = False
    exit_code: int | None = None
    cause: str = "infra"          # none | wall | cpu | memory | output | infra
    cause_basis: str = "inferred"  # supervisor | harness_summary | cgroup | exit_code | inferred
    killed_by_supervisor: bool = False
    kill_detail: list = field(default_factory=list)
    oom_killed: bool = False       # inspect_oom=True のときの State.OOMKilled（rootless では当てにならない）
    cgroup_path: str | None = None
    cgroup_cpu_usage_usec: int | None = None   # 監督が最後に読んだ値
    cgroup_oom_kill: int | None = None
    harness_summary: dict | None = None
    reclaimed: bool = False        # 終了後に container が残っていない
    reclaim_detail: str = ""
    stdout_bytes_read: int = 0
    stderr_bytes_read: int = 0
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    channel_truncated: bool = False
    error: str = ""
    note: str = ""
    cases: dict = field(default_factory=dict)
    # case_timeout のケースを別の Run で 1 回だけ再実行したときの記録（run_cases）。再実行がなければ None
    retry: dict | None = None


def _write_record(record_dir: str | None, rec: ContainerRecord) -> None:
    if not record_dir:
        return
    os.makedirs(record_dir, exist_ok=True)
    tmp = os.path.join(record_dir, "supervisor.json.tmp")
    with open(tmp, "w") as f:
        json.dump(asdict(rec), f, ensure_ascii=False, indent=2, sort_keys=True)
    os.replace(tmp, os.path.join(record_dir, "supervisor.json"))


class _Reader(threading.Thread):
    """上限までストリーミングで読み、超えたら flag を立てて以後は捨てる。"""

    def __init__(self, stream, cap: int, on_exceed=None):
        super().__init__(daemon=True)
        self.stream, self.cap, self.on_exceed = stream, cap, on_exceed
        self.buf = bytearray()
        self.total = 0
        self.exceeded = False

    def run(self):
        try:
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
        except (OSError, ValueError):
            return


def _read_kv(path: str) -> dict | None:
    try:
        with open(path) as f:
            return {k: int(v) for k, v in (line.split() for line in f if line.strip())}
    except (OSError, ValueError):
        return None


class _CgroupWatch(threading.Thread):
    """container の cgroup をホスト側から読む。Run 全体の累積 CPU が上限を超えたら on_cpu を呼ぶ。"""

    def __init__(self, name: str, proc: subprocess.Popen, cpu_limit_usec: int, on_cpu: Callable[[], None]):
        super().__init__(daemon=True)
        self.name, self.proc, self.limit, self.on_cpu = name, proc, cpu_limit_usec, on_cpu
        self.stop = threading.Event()
        self.path: str | None = None
        self.usage: int | None = None
        self.oom: int | None = None
        self.fired = False

    def _resolve(self) -> None:
        while not self.stop.is_set() and self.path is None and self.proc.poll() is None:
            try:
                out = _podman("inspect", "--format", "{{.State.CgroupPath}}", self.name, timeout=10)
                rel = out.stdout.strip() if out.returncode == 0 else ""
            except (subprocess.TimeoutExpired, OSError):
                rel = ""
            if rel:
                p = CGROUP_ROOT + rel
                if os.path.isdir(p):
                    self.path = p
                    return
            self.stop.wait(0.05)

    def run(self):
        self._resolve()
        while self.path and not self.stop.is_set():
            self.poll_once()
            self.stop.wait(0.05)

    def poll_once(self) -> bool:
        if not self.path:
            return False
        cpu = _read_kv(self.path + "/cpu.stat")
        ev = _read_kv(self.path + "/memory.events")
        if cpu and "usage_usec" in cpu:
            self.usage = cpu["usage_usec"]
            if self.usage >= self.limit and not self.fired:
                self.fired = True
                self.on_cpu()
        if ev and "oom_kill" in ev:
            self.oom = ev["oom_kill"]
        return cpu is not None

    def kill(self) -> str:
        if not self.path:
            return "cgroup.kill skipped (no cgroup path)"
        try:
            with open(self.path + "/cgroup.kill", "w") as f:
                f.write("1")
            return "cgroup.kill ok"
        except OSError as e:
            return "cgroup.kill failed: %s" % type(e).__name__


def _podman(*args, timeout=30):
    return subprocess.run(["podman", *args], capture_output=True, text=True, timeout=timeout)


def _container_exists(name: str) -> bool:
    out = _podman("ps", "-a", "--filter", "name=^%s$" % name, "--format", "{{.Names}}")
    return out.returncode != 0 or bool(out.stdout.strip())


def _reclaim(name: str) -> tuple[bool, str]:
    """container が残っていないことを確かめる。残っていれば rm -f する。例外を外へ出さない。"""
    detail = []
    for _ in range(25):
        try:
            if not _container_exists(name):
                return True, "; ".join(detail) or "gone (removed by --rm)"
            rm = _podman("rm", "-f", name)
            detail.append("rm -f rc=%d" % rm.returncode)
        except (subprocess.TimeoutExpired, OSError) as e:
            detail.append("podman failed: %s" % type(e).__name__)
        time.sleep(0.2)
    return False, "; ".join(detail) or "not confirmed"


def podman_run_args(name: str, lim: limits_mod.Limits, image: str, command: list[str] | None,
                    entrypoint: str | None) -> list[str]:
    args = [
        "podman", "run", "--rm", "--name", name, "-i",
        "--network=none", "--read-only", "--read-only-tmpfs=false", "--ipc=none", "--cap-drop=ALL",
        "--security-opt=no-new-privileges", "--user", "10001:10001",
        "--memory=%d" % lim.container_mem_bytes, "--memory-swap=%d" % lim.container_mem_bytes,
        "--cpus=%s" % lim.cpus, "--pids-limit=%d" % lim.pids,
        # プロセス単位の予備。Run 全体の CPU は cgroup の監視が先に止める
        "--ulimit", "cpu=%d:%d" % (lim.run_cpu_s + 1, lim.run_cpu_s + 2),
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


def _force_kill(name: str, proc: subprocess.Popen, watch: _CgroupWatch | None, detail: list) -> None:
    """worker 全体を止める。どれかが失敗しても次を試す。例外を外へ出さない。"""
    if watch is not None:
        detail.append(watch.kill())
    try:
        r = _podman("kill", name, timeout=15)
        detail.append("podman kill rc=%d" % r.returncode)
    except (subprocess.TimeoutExpired, OSError) as e:
        detail.append("podman kill failed: %s" % type(e).__name__)
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        detail.append("podman client killed")
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            detail.append("podman client did not exit")


def _classify(rec: ContainerRecord, kill_reason: list, exceeded: bool, lim: limits_mod.Limits) -> tuple[str, str]:
    """監督記録の cause と cause_basis。"""
    if not rec.launched or rec.error:
        return "infra", "supervisor"
    if rec.killed_by_supervisor and kill_reason:
        # cpu は監督が読んだ cgroup の usage_usec を根拠に kill した
        return kill_reason[0], ("cgroup" if kill_reason[0] == "cpu" else "supervisor")
    if exceeded:
        return "output", "supervisor"      # 次の確認の前に終わった出力超過（P1-11）
    s = rec.harness_summary or {}
    if rec.exit_code == 0:
        return "none", "harness_summary" if s else "exit_code"
    if s.get("oom_kill"):
        return "memory", "harness_summary"
    if rec.cgroup_oom_kill:
        return "memory", "cgroup"
    if rec.cgroup_cpu_usage_usec is not None and rec.cgroup_cpu_usage_usec >= lim.run_cpu_s * 1_000_000:
        return "cpu", "cgroup"
    if rec.exit_code == 152:
        return "cpu", "inferred"           # SIGXCPU（RLIMIT_CPU のソフト上限）
    if rec.exit_code == 137:
        # SIGKILL。監督は kill していない。RLIMIT_CPU のハード上限は CPU 秒 >= run_cpu_s のときだけ起きる。
        return ("cpu" if rec.wall_ms >= lim.run_cpu_s * 1000 else "memory"), "inferred"
    return "infra", "exit_code"            # 予期しない非ゼロ終了（P1-10）


def run_container(*, run_id: str, lim: limits_mod.Limits, stdin_bytes: bytes, image: str | None = None,
                  entrypoint: str | None = None, command: list[str] | None = None,
                  wall_s: float | None = None, record_dir: str | None = None,
                  note: str = "", inspect_oom: bool = False,
                  summary_parser: Callable[[bytes], dict | None] | None = None,
                  ) -> tuple[ContainerRecord, bytes, bytes, bytes]:
    """container を 1 つ起動して回収する。戻り値は (監督記録, stdout, stderr, 構造化チャネル)。

    例外を外へ出さない。起動できなければ cause="infra"・launched=False の記録を返す。
    """
    image = image or IMAGE
    name = "n1-run-%s-%s" % (run_id, uuid.uuid4().hex[:8])
    wall_s = wall_s if wall_s is not None else lim.run_wall_s
    args = podman_run_args(name, lim, image, command, entrypoint)
    if inspect_oom:
        args.remove("--rm")  # 確認用。終了後に inspect してから監督が rm -f で回収する
    started_utc, started_jst = _now()
    rec = ContainerRecord(run_id=run_id, container_name=name, image=image, image_digest="",
                          limits_id=lim.limits_id, limits=asdict(lim), podman_args=args,
                          started_utc=started_utc, started_jst=started_jst, note=note)
    t0 = time.monotonic()
    proc = None
    readers: list[_Reader] = []
    files = []
    watch = None
    kill_reason: list[str] = []
    out_r = err_r = chan_r = None
    try:
        rec.image_digest = image_digest(image)
        r3, w3 = os.pipe()
        try:
            proc = subprocess.Popen(
                args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                close_fds=False,  # Python の fd は既定で非継承。dup2 した fd 3 だけが podman に渡る
                preexec_fn=lambda: os.dup2(w3, 3) if w3 != 3 else os.set_inheritable(3, True))
        except BaseException:
            os.close(r3)
            raise
        finally:
            os.close(w3)
        rec.launched = True
        out_r = _Reader(proc.stdout, lim.stream_cap_bytes, lambda: kill_reason.append("output"))
        err_r = _Reader(proc.stderr, lim.stream_cap_bytes, lambda: kill_reason.append("output"))
        chan_f = os.fdopen(r3, "rb", buffering=0)
        files = [proc.stdin, proc.stdout, proc.stderr, chan_f]
        chan_r = _Reader(chan_f, lim.channel_cap_bytes, lambda: kill_reason.append("output"))
        readers = [out_r, err_r, chan_r]
        for r in readers:
            r.start()
        watch = _CgroupWatch(name, proc, lim.run_cpu_s * 1_000_000, lambda: kill_reason.append("cpu"))
        watch.start()

        def feed():
            try:
                proc.stdin.write(stdin_bytes)
                proc.stdin.close()
            except (OSError, ValueError):
                pass
        threading.Thread(target=feed, daemon=True).start()

        while proc.poll() is None:
            if kill_reason or time.monotonic() - t0 > wall_s:
                if not kill_reason:
                    kill_reason.append("wall")
                rec.killed_by_supervisor = True
                _force_kill(name, proc, watch, rec.kill_detail)
                break
            time.sleep(0.02)
    except Exception as e:  # 起動失敗・ホスト障害・監督の異常
        rec.error = "%s: %s" % (type(e).__name__, e)
    finally:
        def guarded(label, fn):
            """後始末の 1 段。失敗しても次の段へ進み、失敗は記録に残す。"""
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                rec.error = (rec.error + "; " if rec.error else "") + "%s: %s: %s" % (label, type(e).__name__, e)

        def stop_if_running():
            if proc is not None and proc.poll() is None:
                rec.killed_by_supervisor = True
                if not kill_reason:
                    kill_reason.append("infra")
                _force_kill(name, proc, watch, rec.kill_detail)

        def join_readers():
            for r in readers:
                if r.is_alive():
                    r.join(timeout=5)

        def join_watch():
            if watch is None:
                return
            watch.stop.set()
            if watch.is_alive():
                watch.join(timeout=5)
            rec.cgroup_path = watch.path
            rec.cgroup_cpu_usage_usec = watch.usage
            rec.cgroup_oom_kill = watch.oom

        def close_files():
            for f in files:
                try:
                    f.close()
                except OSError:
                    pass

        def inspect():
            if inspect_oom and rec.launched:
                out = _podman("inspect", "--format", "{{.State.OOMKilled}}", name)
                rec.oom_killed = out.stdout.strip() == "true"

        guarded("stop", stop_if_running)
        if proc is not None:
            rec.exit_code = proc.returncode
        guarded("readers", join_readers)
        guarded("cgroup watch", join_watch)
        rec.wall_ms = int((time.monotonic() - t0) * 1000)
        guarded("close", close_files)
        guarded("inspect", inspect)
        if rec.launched:
            rec.reclaimed, rec.reclaim_detail = _reclaim(name)
        else:
            rec.reclaimed, rec.reclaim_detail = True, "not launched"
        rec.ended_utc, rec.ended_jst = _now()
        out_b = bytes(out_r.buf) if out_r else b""
        err_b = bytes(err_r.buf) if err_r else b""
        chan_b = bytes(chan_r.buf) if chan_r else b""
        if out_r:
            rec.stdout_bytes_read, rec.stdout_truncated = out_r.total, out_r.exceeded
            rec.stderr_bytes_read, rec.stderr_truncated = err_r.total, err_r.exceeded
            rec.channel_truncated = chan_r.exceeded
        exceeded = bool(out_r and (out_r.exceeded or err_r.exceeded or chan_r.exceeded))
        if summary_parser is not None and rec.launched:
            try:
                rec.harness_summary = summary_parser(chan_b)
            except Exception:  # noqa: BLE001 監督は落ちない
                rec.harness_summary = None
        rec.cause, rec.cause_basis = _classify(rec, kill_reason, exceeded, lim)
        try:
            _write_record(record_dir, rec)
        except OSError as e:
            rec.error = (rec.error + "; " if rec.error else "") + "record write failed: %s" % type(e).__name__
    return rec, out_b, err_b, chan_b


# ---------------------------------------------------------------- 構造化結果の検査（P1-8、P1-9）

def _b64(s: Any) -> bytes | None:
    if not isinstance(s, str):
        return None
    try:
        return base64.b64decode(s, validate=True)
    except (binascii.Error, ValueError):
        return None


def _json_value_ok(v: Any, depth: int = 0) -> bool:
    if depth > 60:
        return False
    if v is None or type(v) in (bool, int, str):
        return True
    if type(v) is list:
        return all(_json_value_ok(x, depth + 1) for x in v)
    if type(v) is dict:
        return all(type(k) is str and _json_value_ok(x, depth + 1) for k, x in v.items())
    return False


def validate_case_result(r: Any) -> dict | None:
    """ハーネスが返した 1 ケースの結果を検査する。形が違えば None。"""
    if not isinstance(r, dict):
        return None
    outcome, steps, wall = r.get("outcome"), r.get("steps"), r.get("wall_ms")
    if outcome not in OUTCOMES or not isinstance(steps, list) or type(wall) is not int or wall < 0:
        return None
    out, err = _b64(r.get("stdout_b64")), _b64(r.get("stderr_b64"))
    if out is None or err is None:
        return None
    for k in r:
        if k not in ("outcome", "steps", "wall_ms", "stdout_b64", "stderr_b64") and not k.startswith("x_"):
            return None
    if outcome != "completed" and steps:
        return None
    obs = []
    for i, s in enumerate(steps):
        if not isinstance(s, dict) or set(s) != {"index", "kind", "value", "exception"}:
            return None
        if type(s["index"]) is not int or s["index"] != i or s["kind"] not in KINDS:
            return None
        if s["kind"] == "state" and (s["value"] is not None or s["exception"] is not None):
            return None
        if s["kind"] == "return" and (s["exception"] is not None or not _json_value_ok(s["value"])):
            return None
        if s["kind"] == "raise" and (s["value"] is not None or not isinstance(s["exception"], str)
                                     or not s["exception"]):
            return None
        obs.append(StepObservation(s["index"], s["kind"], s["value"], s["exception"]))
    return {"outcome": outcome, "steps": tuple(obs), "wall_ms": wall, "stdout": out, "stderr": err,
            "extra": {k: v for k, v in r.items() if k.startswith("x_")}}


def validate_summary(o: Any, run_id: str, run_nonce: str) -> dict | None:
    if not isinstance(o, dict) or o.get("type") != "summary":
        return None
    if o.get("run_id") != run_id or o.get("run_nonce") != run_nonce:
        return None
    for k in ("cases_run", "children_cpu_ms", "self_cpu_ms"):
        if type(o.get(k)) is not int:
            return None
    for k in ("oom_kill", "cgroup_cpu_usage_usec"):
        if o.get(k) is not None and type(o.get(k)) is not int:
            return None
    return {k: v for k, v in o.items() if k != "run_nonce"}


def parse_channel(chan: bytes, run_id: str, nonces: dict[str, str], run_nonce: str) -> dict:
    """構造化チャネルを読む。run_id・case_id・nonce のどれかが合わない結果、重複、形式違反は
    そのケースを malformed にする。例外を外へ出さない。"""
    results: dict[str, dict] = {}
    malformed: set[str] = set()
    problems: list[str] = []
    summary = None
    summary_seen = 0
    for line in chan.splitlines():
        try:
            o = json.loads(line.decode())
        except (ValueError, UnicodeDecodeError):
            problems.append("non-json line")
            continue
        if not isinstance(o, dict):
            problems.append("non-object line")
            continue
        if o.get("type") == "summary":
            summary_seen += 1
            summary = validate_summary(o, run_id, run_nonce)
            if summary is None:
                problems.append("bad summary")
            continue
        cid = o.get("case_id")
        if not isinstance(cid, str) or cid not in nonces:
            problems.append("unknown case_id")
            continue
        if o.get("type") != "case" or o.get("run_id") != run_id or o.get("request_nonce") != nonces[cid]:
            malformed.add(cid)
            problems.append("%s: id mismatch" % cid)
            continue
        if cid in results or cid in malformed:
            malformed.add(cid)
            results.pop(cid, None)
            problems.append("%s: duplicate" % cid)
            continue
        v = validate_case_result(o.get("result"))
        if v is None:
            malformed.add(cid)
            problems.append("%s: bad result shape" % cid)
            continue
        results[cid] = v
    if summary_seen != 1:
        summary = None
    return {"results": results, "malformed": malformed, "summary": summary, "problems": problems}


# ---------------------------------------------------------------- Run

def run_cases(*, code_files: dict[str, bytes], case_scripts: list[dict], limits_id: str,
              run_meta: RunMeta, contract: bytes | None = None, image: str | None = None,
              data_dir: str | os.PathLike | None = None, retry_timeouts: bool = True) -> RunResult:
    """worker 1 つ = Run 1 つ。ケースごとに worker 内で学生プロセスを作る。

    run_id・case_id は安全な識別子（^[A-Za-z0-9._-]{1,128}$、".." を含まない）でなければ ValueError。
    case_id の重複も ValueError。code_files の library_contract.py は、学生が出したものがあっても
    公式の契約で必ず置き換える。置き換えた契約の sha256 を監督記録に残す。
    契約は contract（承認済みマニフェストが指す実体）を使い、省略時は CONTRACT_PATH を読む。
    image は podman に渡すイメージ（タグか Image ID）。省略時は IMAGE。
    監督記録は <データディレクトリ>/runs/<run_id>/ に置く。データディレクトリは resolve_data_dir(data_dir)
    （環境変数 N1_DATA_DIR があればそれ、なければ data_dir、どちらもなければ ~/n1-data）。
    retry_timeouts=False なら時間切れのケースを再実行しない（検収用）。どちらでも初回の時間切れは監督記録の
    retry.first_outcomes に残る。再実行は run_id "<run_id>-retry1" の別の Run で、初回の Image ID に固定する。
    """
    if contract is None:
        contract = CONTRACT_PATH.read_bytes()
    code_files = dict(code_files)
    replaced = CONTRACT_NAME in code_files and code_files[CONTRACT_NAME] != contract
    code_files[CONTRACT_NAME] = contract
    lim = limits_mod.get(limits_id)
    run_id = run_meta.run_id
    if not is_safe_id(run_id):
        raise ValueError("unsafe run_id")
    ids = [s.get("case_id") if isinstance(s, dict) else None for s in case_scripts]
    if not all(is_safe_id(c) for c in ids) or len(set(ids)) != len(ids):
        raise ValueError("unsafe or duplicate case_id")
    runs_root = os.path.join(resolve_data_dir(data_dir), "runs")
    rdir = safe_join(runs_root, run_id)
    common = dict(code_files=code_files, lim=lim, limits_id=limits_id, run_id=run_id, contract=contract,
                  image=image, replaced=replaced)
    res, rec = _run_once(case_scripts=case_scripts, rdir=rdir, **common)
    if rec is None or res.status != "ok":
        return res  # 1 回目が infra_error なら再実行しない（再実行は合計 1 回）
    # 混雑で正しい答案の 1 ケースが case_wall_ms に当たることがある。時間切れのケースだけを、新しい
    # container の別の Run で 1 回だけ走らせ直す。2 回目も時間切れなら、従来どおり case_timeout のまま。
    timed_out = [c.case_id for c in res.cases if c.outcome == "case_timeout"]
    if not timed_out:
        return res
    first_outcomes = {c: "case_timeout" for c in timed_out}
    if not retry_timeouts:
        # 検収（G4 の隔離検収）用。再実行しない。初回の時間切れは結果のまま残り、監督記録にも出す
        rec.retry = {"enabled": False, "reason": "case_timeout", "cases": timed_out, "first_outcomes": first_outcomes}
        try:
            _write_record(rdir, rec)
        except OSError as e:
            return RunResult(run_id, "n1.run/v1", "infra_error", "supervisor record could not be saved: %s" % e,
                             res.image_digest, limits_id, res.cases, res.started_at_utc, res.ended_at_utc,
                             res.supervisor_log_ref)
        return res
    # 再実行は独立した run_id を持つ（1 Run につき 1 破棄 worker）。イメージは初回の Image ID に固定する
    retry_run_id = _retry_run_id(run_id)
    pinned = rec.image_digest.removeprefix("sha256:")
    retry_scripts = [s for s in case_scripts if s["case_id"] in timed_out]
    common2 = dict(common, run_id=retry_run_id, image=pinned)
    res2, rec2 = _run_once(case_scripts=retry_scripts, rdir=os.path.join(rdir, RETRY_DIR),
                           extra_note="retry of %s: %s" % (run_id, ",".join(timed_out)), **common2)
    rec.retry = {"enabled": True, "reason": "case_timeout", "cases": timed_out, "first_outcomes": first_outcomes,
                 "retry_run_id": retry_run_id, "first_run_id": run_id, "pinned_image": pinned,
                 "first_image_digest": rec.image_digest, "second_image_digest": res2.image_digest,
                 "record": "%s/supervisor.json" % RETRY_DIR, "second_status": res2.status,
                 "second_infra_reason": res2.infra_reason,
                 "second_outcomes": {c.case_id: c.outcome for c in res2.cases}}
    if res2.status == "ok" and res2.image_digest != rec.image_digest:
        res2 = RunResult(retry_run_id, "n1.run/v1", "infra_error",
                         "retry image digest %s differs from first run %s" % (res2.image_digest, rec.image_digest),
                         res2.image_digest, limits_id, res2.cases, res2.started_at_utc, res2.ended_at_utc,
                         res2.supervisor_log_ref)
        rec.retry["second_status"], rec.retry["second_infra_reason"] = res2.status, res2.infra_reason
    # 両方の監督記録（初回と再実行）を必ず保存する。保存できなければ対応を残せないので infra_error にする
    try:
        _write_record(os.path.join(rdir, RETRY_DIR), rec2)
        _write_record(rdir, rec)
    except OSError as e:
        return RunResult(run_id, "n1.run/v1", "infra_error",
                         "retry supervisor record could not be saved: %s" % e, res.image_digest, limits_id,
                         res.cases, res.started_at_utc, res2.ended_at_utc or res.ended_at_utc,
                         res.supervisor_log_ref)
    if res2.status != "ok":
        reason = "retry of case_timeout cases %s failed: %s" % (",".join(timed_out), res2.infra_reason)
        return RunResult(run_id, "n1.run/v1", "infra_error", reason, res.image_digest, limits_id, res.cases,
                         res.started_at_utc, res2.ended_at_utc or res.ended_at_utc, res.supervisor_log_ref)
    second = {c.case_id: c for c in res2.cases}
    merged = tuple(second.get(c.case_id, c) if c.case_id in timed_out else c for c in res.cases)
    return RunResult(run_id, "n1.run/v1", "ok", None, res.image_digest, limits_id, merged,
                     res.started_at_utc, res2.ended_at_utc, res.supervisor_log_ref)


def _retry_run_id(run_id: str) -> str:
    """再実行の run_id。初回と必ず別で、128 文字の上限の中に収める。長いときは元の ID のハッシュを入れる。"""
    plain = "%s-%s" % (run_id, RETRY_DIR)
    if len(plain) <= 128:
        return plain
    h = hashlib.sha256(run_id.encode()).hexdigest()[:16]
    return "%s-%s-%s" % (run_id[:90], h, RETRY_DIR)


def _run_once(*, code_files: dict[str, bytes], case_scripts: list[dict], lim: limits_mod.Limits, limits_id: str,
              run_id: str, rdir: str, contract: bytes, image: str | None, replaced: bool,
              extra_note: str = "") -> tuple[RunResult, ContainerRecord]:
    """container を 1 つ起動して 1 回の Run にする。rdir は監督記録とケースの出力を置く場所。

    出力か記録を保存できなければ、例外を出さず、受け取った結果を残した infra_error を返す。
    """
    nonces = {}
    cases_payload = []
    for s in case_scripts:
        n = uuid.uuid4().hex
        nonces[s["case_id"]] = n
        cases_payload.append({"request_nonce": n, "script": s})
    run_nonce = uuid.uuid4().hex
    payload = json.dumps({
        "run_id": run_id,
        "run_nonce": run_nonce,
        "code_files": {k: base64.b64encode(v).decode() for k, v in code_files.items()},
        "cases": cases_payload,
        "limits": {"case_wall_ms": lim.case_wall_ms, "case_mem_bytes": lim.case_mem_bytes,
                   "case_output_bytes": lim.case_output_bytes, "case_frame_bytes": lim.case_frame_bytes},
    }).encode()
    log_ref = os.path.join(rdir, "supervisor.json")
    parsed_box: dict = {}

    def summary_parser(chan: bytes) -> dict | None:
        parsed_box["p"] = parse_channel(chan, run_id, nonces, run_nonce)
        return parsed_box["p"]["summary"]

    note = "contract=%s sha256=%s%s" % (CONTRACT_NAME, hashlib.sha256(contract).hexdigest(),
                                         " (submitted copy replaced)" if replaced else "")
    if extra_note:
        note += "; " + extra_note
    rec, _out, _err, chan = run_container(run_id=run_id, lim=lim, stdin_bytes=payload, record_dir=rdir, image=image,
                                          summary_parser=summary_parser, note=note)
    if not rec.launched:
        return RunResult(run_id, "n1.run/v1", "infra_error", "supervisor: %s" % rec.error, rec.image_digest,
                         limits_id, (), rec.started_utc, rec.ended_utc, log_ref), rec
    parsed = parsed_box.get("p") or parse_channel(chan, run_id, nonces, run_nonce)

    reasons = []
    if rec.cause != "none":
        reasons.append("cause=%s(%s)" % (rec.cause, rec.cause_basis))
    if rec.exit_code != 0:
        reasons.append("exit=%s" % rec.exit_code)
    if not rec.reclaimed:
        reasons.append("reclaimed=false: %s" % rec.reclaim_detail)
    if parsed["summary"] is None:
        reasons.append("harness summary missing or invalid")
    if rec.error:
        reasons.append("supervisor: %s" % rec.error)
    cases = []
    save_errors = []
    for s in case_scripts:
        cid = s["case_id"]
        if cid in parsed["malformed"]:
            cases.append(CaseResult(cid, nonces[cid], "malformed", (), None, None, 0))
            continue
        v = parsed["results"].get(cid)
        if v is None:
            cases.append(CaseResult(cid, nonces[cid], "missing", (), None, None, 0))
            continue
        refs = []
        try:
            for suffix, data in (("stdout", v["stdout"]), ("stderr", v["stderr"])):
                p = safe_join(rdir, "%s.%s" % (cid, suffix))
                with open(p, "wb") as f:
                    f.write(data)
                refs.append(p)
        except OSError as e:
            save_errors.append("case output could not be saved (%s): %s" % (cid, e))
            refs = [None, None]
        rec.cases[cid] = {"outcome": v["outcome"], **v["extra"]}
        cases.append(CaseResult(cid, nonces[cid], v["outcome"], v["steps"], refs[0], refs[1], v["wall_ms"]))
    if parsed["problems"]:
        rec.note = (rec.note + "; " if rec.note else "") + "channel: " + ", ".join(parsed["problems"][:20])
    if save_errors:
        rec.error = "; ".join(([rec.error] if rec.error else []) + save_errors)
    try:
        _write_record(rdir, rec)
    except OSError as e:
        save_errors.append("supervisor record could not be saved: %s" % e)
    failures = (["worker terminated: " + "; ".join(reasons)] if reasons else []) + save_errors
    infra = "; ".join(failures) or None
    return RunResult(run_id, "n1.run/v1", "infra_error" if infra else "ok", infra, rec.image_digest,
                     limits_id, tuple(cases), rec.started_utc, rec.ended_utc, log_ref), rec
