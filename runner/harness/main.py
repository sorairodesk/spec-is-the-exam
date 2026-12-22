"""worker 内ハーネス（親）。1 Run = 1 container。container の PID 1 として動く。

stdin  : 監督が渡す JSON（コード・台本・上限・ケースごとの nonce・Run の nonce）
fd 3   : 構造化結果（1 行 1 JSON）。学生コードの stdout/stderr とは別のチャネル

ケースの進行（台本の解釈・"$X" 参照の解決・観測値の組み立て）はこのプロセスで行い、学生モジュールを
import する学生プロセス（student_host.py、ケースごとに 1 つ）とは 1 手順ずつの要求・応答だけでやり取りする
（設計 §3.2、P0-1）。学生プロセスから返るのは「JSON にした戻り値」か「例外のクラス名」だけで、各応答には
この手順のために発行した一回限りのトークンが付いていなければ受け付けない。

このプロセスを学生プロセスから守るもの：
- PID 1 は、同じ PID 名前空間の中から送られたシグナルのうち、ハンドラのないものを受け取らない。
  SIGINT もハンドラを外して無視する。
- PR_SET_DUMPABLE=0 にして、/proc/1/fd・/proc/1/mem などを同じ uid のプロセスから開けなくする
  （構造化チャネルの fd 3 と nonce に触れさせない）。

ケースの独立（P0-3、P1-5、P1-6）：
- 提出コードはファイルに置かず、学生プロセスがメモリ上で import する。書き換えられる提出ファイルがない。
- ケースごとに /tmp/case-<番号> を作業ディレクトリにし、ケースの後に /tmp・/dev/mqueue の中身と
  SysV IPC をすべて消す。
- ケースのメモリは、PID 1 以外の全プロセス（＝そのケースの学生プロセスと子孫）の RSS の合計で見る。
- ケースの後は、正常終了を含むすべての経路で PID 1 以外の全プロセスを SIGKILL して回収する。
  PID 1 なので、デーモン化して親から離れた孫も最後はこのプロセスの子になり、回収できる。
"""
import base64
import ctypes
import datetime
import json
import os
import re
import resource
import secrets
import select
import signal
import stat
import subprocess
import sys
import time

HOST = "/opt/harness/student_host.py"
WIPE_DIRS = ("/tmp", "/dev/mqueue")
CGROUP = "/sys/fs/cgroup"

IDENT = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
KWARG = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
REF_RE = re.compile(r"^\$([A-Za-z_][A-Za-z0-9_]*)(?:\.([A-Za-z][A-Za-z0-9_]*))?$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# 提出のパス。/ 区切りの相対パスで、フォルダもファイルも import できる名前（フォルダは 8 段まで）。
# 絶対パス・".."・空の要素はこの形に合わないので通らない（src/n1/runner/service.py の _CODE_FILE と同じ）
FILE_RE = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]{0,63}/){0,8}[A-Za-z_][A-Za-z0-9_]{0,63}\.py$")
EXC_RE = re.compile(r"^(OtherException:)?[A-Za-z_][A-Za-z0-9_]{0,127}$")
TYPED_ARGS = {"copies": "CopySpec", "initial_loans": "LoanRecord"}


# ---------------------------------------------------------------- 台本の解釈（学生プロセスの外）

class ScriptError(Exception):
    """台本の不正（未解決の参照、不正な日付など）。ケースは malformed。"""


def is_raw(v):
    return isinstance(v, dict) and set(v) == {"$raw"}


def enc(v, binds):
    """台本の値を、学生プロセスへ送る符号化した値にする。"""
    if is_raw(v):
        return ["v", v["$raw"]]
    if isinstance(v, dict):
        return ["dict", {k: enc(x, binds) for k, x in v.items()}]
    if isinstance(v, list):
        return ["list", [enc(x, binds) for x in v]]
    if isinstance(v, str):
        m = REF_RE.match(v)
        if m:
            name, attr = m.groups()
            if name not in binds:
                raise ScriptError("unresolved reference $%s" % name)
            return ["ref", binds[name], attr]
        if v.startswith("$"):
            raise ScriptError("bad reference %r" % v[:64])
        if DATE_RE.match(v):
            try:
                datetime.date.fromisoformat(v)
            except ValueError:
                raise ScriptError("bad date %r" % v) from None
            return ["date", v]
    return ["v", v]


def encode_step(step, binds):
    """1 手順を (呼び出し名, 符号化した引数, bind 名) にする。copies・initial_loans の要素は型へ
    変換するが、要素が {"$raw": ...} ならそのまま渡す（P1-14）。"""
    if not isinstance(step, dict):
        raise ScriptError("step is not an object")
    call, args, bind = step.get("call"), step.get("args", {}), step.get("bind")
    if not isinstance(call, str) or not IDENT.match(call):
        raise ScriptError("bad call")
    if not isinstance(args, dict):
        raise ScriptError("bad args")
    if bind is not None and (not isinstance(bind, str) or not KWARG.match(bind)):
        raise ScriptError("bad bind")
    wire = {}
    for key, val in args.items():
        if not KWARG.match(key):
            raise ScriptError("bad arg name")
        if is_raw(val):
            wire[key] = ["v", val["$raw"]]
        elif key in TYPED_ARGS and isinstance(val, list):
            items = []
            for e in val:
                if is_raw(e):
                    items.append(["v", e["$raw"]])
                elif isinstance(e, dict):
                    items.append(["new", TYPED_ARGS[key], {k: enc(x, binds) for k, x in e.items()}])
                else:
                    items.append(enc(e, binds))
            wire[key] = ["list", items]
        else:
            wire[key] = enc(val, binds)
    return call, wire, bind


class ProtocolError(Exception):
    pass


def _json_ok(v, depth=0):
    if depth > 60:
        return False
    if v is None or type(v) in (bool, int, str):
        return True
    if type(v) is list:
        return all(_json_ok(x, depth + 1) for x in v)
    if type(v) is dict:
        return all(type(k) is str and _json_ok(x, depth + 1) for k, x in v.items())
    return False  # float は正規 JSON に入れない


def observation(index, reply):
    """学生プロセスの応答を観測値にする。形が違えば ProtocolError。"""
    kind = reply.get("kind")
    exc = reply.get("exception")
    if set(reply) != {"t", "kind", "value", "exception"}:
        raise ProtocolError("reply keys")
    if kind == "state" and reply["value"] is None and exc is None:
        return {"index": index, "kind": "state", "value": None, "exception": None}
    if kind == "return" and exc is None and _json_ok(reply["value"]):
        return {"index": index, "kind": "return", "value": reply["value"], "exception": None}
    if kind == "raise" and reply["value"] is None and isinstance(exc, str) and EXC_RE.match(exc):
        return {"index": index, "kind": "raise", "value": None, "exception": exc}
    raise ProtocolError("reply shape")


# ---------------------------------------------------------------- プロセスと資源

def _libc():
    return ctypes.CDLL(None, use_errno=True)


def harden_self():
    """PID 1 を学生プロセスから守る。"""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    libc = _libc()
    libc.prctl(4, 0, 0, 0, 0)   # PR_SET_DUMPABLE = 0
    libc.prctl(36, 1, 0, 0, 0)  # PR_SET_CHILD_SUBREAPER（PID 1 なので本来不要。念のため）


def list_pids():
    me = os.getpid()
    out = []
    for n in os.listdir("/proc"):
        if n.isdigit() and int(n) != me:
            out.append(int(n))
    return out


def _rss(pid):
    try:
        with open("/proc/%d/status" % pid) as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def case_rss():
    """ケースに属する全プロセス（PID 1 以外）の RSS の合計（P1-5）。"""
    return sum(_rss(p) for p in list_pids())


def read_kv(path):
    try:
        with open(path) as f:
            return {k: int(v) for k, v in (line.split() for line in f if line.strip())}
    except (OSError, ValueError):
        return None


def oom_kills():
    ev = read_kv(CGROUP + "/memory.events")
    return None if ev is None else ev.get("oom_kill")


def reap_all():
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return


def kill_all_others(timeout=3.0):
    """PID 1 以外の全プロセスを SIGKILL して回収する。戻り値は (殺した数, 残りなし)。"""
    seen = set()
    end = time.monotonic() + timeout
    while True:
        pids = list_pids()
        if not pids:
            return len(seen), True
        for p in pids:
            seen.add(p)
            try:
                os.kill(p, signal.SIGKILL)
            except OSError:
                pass
        reap_all()
        if time.monotonic() > end:
            return len(seen), False
        time.sleep(0.002)


def _rm_tree(path):
    try:
        st = os.lstat(path)
    except OSError:
        return
    if stat.S_ISDIR(st.st_mode):
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
        try:
            names = os.listdir(path)
        except OSError:
            names = []
        for n in names:
            _rm_tree(os.path.join(path, n))
        try:
            os.rmdir(path)
        except OSError:
            pass
    else:
        try:
            os.unlink(path)
        except OSError:
            pass


def _wipe_sysv():
    libc = _libc()
    removed = 0
    for kind, rm in (("shm", lambda i: libc.shmctl(i, 0, None)),
                     ("msg", lambda i: libc.msgctl(i, 0, None)),
                     ("sem", lambda i: libc.semctl(i, 0, 0))):
        try:
            with open("/proc/sysvipc/" + kind) as f:
                lines = f.read().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            parts = line.split()
            if len(parts) > 1 and parts[1].isdigit():
                if rm(int(parts[1])) == 0:
                    removed += 1
    return removed


def wipe():
    """ケースの後に、書ける場所をすべて空にする。戻り値は空になったか。"""
    clean = True
    for d in WIPE_DIRS:
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            _rm_tree(os.path.join(d, n))
        try:
            if os.listdir(d):
                clean = False
        except OSError:
            pass
    _wipe_sysv()
    return clean


# ---------------------------------------------------------------- 1 ケースの実行

class CaseStop(Exception):
    def __init__(self, outcome, note=""):
        super().__init__(outcome)
        self.outcome, self.note = outcome, note


class StudentFault(Exception):
    """学生プロセス側の規約違反か、応答の前の終了。ケースは completed にし、全手順を
    raise "OtherException:<kind>" にする（fail になる）。

    以前は malformed・missing（invalid、分類は undetermined）にしていたが、それでは学生が自分のケースを
    わざと未判定にできた（例：回帰する手順で os._exit する、応答パイプに偽の応答を書く）。学生プロセスの
    中で起きたことは学生の観測値として扱う。途中までの観測も、偽の応答が混じっていないと言えないので使わない。
    kind は ProtocolViolation（トークン不一致・JSON でない・形が違う・余分な応答）か ProcessExit。
    """

    def __init__(self, kind, note=""):
        super().__init__(kind)
        self.kind, self.note = kind, note


class _Channel:
    """学生プロセスとの要求・応答と、stdout/stderr の読み取り、資源の監視。"""

    def __init__(self, proc, req_w, resp_r, limits, deadline, oom0):
        self.proc, self.req_w, self.resp_r = proc, req_w, resp_r
        self.out_fd, self.err_fd = proc.stdout.fileno(), proc.stderr.fileno()
        self.lim, self.deadline, self.oom0 = limits, deadline, oom0
        self.bufs = {self.out_fd: bytearray(), self.err_fd: bytearray()}
        self.out_total = 0
        self.resp = bytearray()
        self.resp_eof = False
        self.pending = bytearray()
        self.open = {self.out_fd, self.err_fd, self.resp_r}
        os.set_blocking(req_w, False)

    def send(self, obj):
        self.pending += (json.dumps(obj) + "\n").encode()

    def frame(self, tok):
        while True:
            nl = self.resp.find(b"\n")
            if nl >= 0:
                line = bytes(self.resp[:nl])
                del self.resp[:nl + 1]
                try:
                    obj = json.loads(line.decode())
                except (ValueError, UnicodeDecodeError):
                    raise StudentFault("ProtocolViolation", "reply is not JSON") from None
                if not isinstance(obj, dict) or obj.get("t") != tok:
                    raise StudentFault("ProtocolViolation", "reply token mismatch")
                if obj.get("fatal") == "memory":
                    raise CaseStop("case_memory", "MemoryError")
                return obj
            if self.resp_eof:
                outcome, note = self._death()
                if outcome is None:
                    raise StudentFault("ProcessExit", note)
                raise CaseStop(outcome, note)
            self.pump()

    def leftover(self):
        return bool(self.resp)

    def _take(self, fd, data):
        self.out_total += len(data)
        room = self.lim["case_output_bytes"] - len(self.bufs[fd])
        if room > 0:
            self.bufs[fd] += data[:room]

    def over(self):
        return self.out_total > self.lim["case_output_bytes"]

    def drain(self):
        """ケースの全プロセスを止めた後に、stdout/stderr の残りを EOF まで読む（P1-11）。
        応答の直前に書いて上限を超えた出力も、ここで数える。"""
        for fd in (self.out_fd, self.err_fd):
            if fd not in self.open:
                continue
            try:
                os.set_blocking(fd, False)
            except OSError:
                continue
            while True:
                try:
                    data = os.read(fd, 65536)
                except OSError:  # BlockingIOError を含む。書き手が残っていれば読み切れない
                    break
                if not data:
                    self.open.discard(fd)
                    break
                self._take(fd, data)
        return self.over()

    def pump(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise CaseStop("case_timeout")
        wfds = [self.req_w] if self.pending else []
        r, w, _ = select.select(list(self.open), wfds, [], min(0.01, remaining))
        if w:
            try:
                n = os.write(self.req_w, self.pending)
                del self.pending[:n]
            except BlockingIOError:
                pass
            except OSError:
                self.pending.clear()  # 学生プロセスが要求パイプを閉じた。応答の EOF で判定する
        for fd in r:
            try:
                data = os.read(fd, 65536)
            except OSError:
                data = b""
            if not data:
                self.open.discard(fd)
                if fd == self.resp_r:
                    self.resp_eof = True
                continue
            if fd == self.resp_r:
                self.resp += data
                if len(self.resp) > self.lim["case_frame_bytes"]:
                    raise CaseStop("case_output_limit", "reply frame too large")
            else:
                self._take(fd, data)
                if self.over():
                    raise CaseStop("case_output_limit")
        if case_rss() > self.lim["case_mem_bytes"]:
            raise CaseStop("case_memory", "rss of case processes")
        if self._oom_delta():
            raise CaseStop("case_memory", "cgroup oom_kill")

    def _oom_delta(self):
        now = oom_kills()
        return self.oom0 is not None and now is not None and now > self.oom0

    def _death(self):
        """学生プロセスが応答の前に応答パイプを閉じた（終了した）ときの outcome。
        資源の上限に当たったのでなければ (None, 説明) を返す（呼び出し側が ProcessExit にする）。"""
        try:
            rc = self.proc.wait(timeout=max(0.05, min(0.5, self.deadline - time.monotonic())))
        except subprocess.TimeoutExpired:
            rc = None
        if self._oom_delta():
            return "case_memory", "cgroup oom_kill"
        if rc == 97:
            return "case_memory", "MemoryError"
        if rc == -signal.SIGXCPU:
            return "case_timeout", "RLIMIT_CPU"
        return None, "student process ended without reply rc=%s" % rc


def run_case(script, files_b64, limits, idx):
    wall_s = limits["case_wall_ms"] / 1000.0
    mem_cap = limits["case_mem_bytes"]
    t0 = time.monotonic()
    deadline = t0 + wall_s
    casedir = "/tmp/case-%d" % idx
    os.mkdir(casedir, 0o700)
    oom0 = oom_kills()

    def _pre():
        cpu = int(limits["case_wall_ms"] / 1000) + 1
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
        resource.setrlimit(resource.RLIMIT_AS, (mem_cap * 4, mem_cap * 4))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    req_r, req_w = os.pipe()
    resp_r, resp_w = os.pipe()
    proc = None
    chan = None
    steps = []
    outcome, note = None, ""
    script_steps = script.get("steps") if isinstance(script, dict) else None
    try:
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": casedir, "TMPDIR": casedir,
               "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0"}
        proc = subprocess.Popen(
            [sys.executable, "-I", HOST, str(req_r), str(resp_w)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            pass_fds=(req_r, resp_w), preexec_fn=_pre, start_new_session=True, close_fds=True,
            cwd=casedir, env=env)
        os.close(req_r)
        req_r = None
        os.close(resp_w)
        resp_w = None
        chan = _Channel(proc, req_w, resp_r, limits, deadline, oom0)

        tok = secrets.token_hex(16)
        chan.send({"t": tok, "op": "load", "files": files_b64})
        first = chan.frame(tok)
        if not isinstance(script_steps, list):
            raise ScriptError("steps is not a list")
        if set(first) == {"t", "import_error"} and isinstance(first["import_error"], str) \
                and EXC_RE.match(first["import_error"]):
            # 学生モジュールの import が例外になった。どの手順も呼べず、同じ例外になる
            steps = [{"index": i, "kind": "raise", "value": None, "exception": first["import_error"]}
                     for i in range(len(script_steps))]
        elif first != {"t": tok, "ready": True}:
            raise StudentFault("ProtocolViolation", "bad load reply")
        else:
            binds = {}
            for i, step in enumerate(script_steps):
                call, wire, bind = encode_step(step, binds)
                handle = i if bind else None
                tok = secrets.token_hex(16)
                chan.send({"t": tok, "op": "call", "fn": call, "args": wire, "bind": handle})
                reply = chan.frame(tok)
                try:
                    obs = observation(i, reply)
                except ProtocolError as e:
                    raise StudentFault("ProtocolViolation", str(e)) from None
                if bind and obs["kind"] != "raise":
                    binds[bind] = handle
                elif bind:
                    binds.pop(bind, None)  # 例外になった手順の bind は参照させない（§9.2）
                steps.append(obs)
            # 終わりの往復。学生コードが応答を先回りして書いていれば、ここで古いトークンの応答が
            # 先に届いて ProtocolViolation になる（応答の数のずれを、読み取りの時機に関係なく検出する）。
            # ここで学生プロセスが終わっていても ProcessExit にする（偽の応答を書いてから終われば、
            # 本物の応答が届かないまま偽の観測が残るため）
            tok = secrets.token_hex(16)
            chan.send({"t": tok, "op": "end"})
            if chan.frame(tok) != {"t": tok, "end": True}:
                raise StudentFault("ProtocolViolation", "bad end reply")
        if chan.leftover():
            raise StudentFault("ProtocolViolation", "unexpected extra reply")
        outcome = "completed"
    except StudentFault as e:
        if isinstance(script_steps, list):
            outcome, note = "completed", "student fault %s at step %d: %s" % (e.kind, len(steps), e.note)
            steps = [{"index": i, "kind": "raise", "value": None, "exception": "OtherException:" + e.kind}
                     for i in range(len(script_steps))]
        else:
            outcome, note = "malformed", "script: steps is not a list"
    except CaseStop as e:
        outcome, note = e.outcome, e.note
    except ScriptError as e:
        outcome, note = "malformed", "script: %s" % e
    finally:
        wall_ms = int((time.monotonic() - t0) * 1000)
        killed, gone = kill_all_others()
        if proc is not None:
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
        reap_all()
        over = chan.drain() if chan is not None else False
        for fd in (req_r, req_w, resp_r, resp_w):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        if proc is not None:
            for f in (proc.stdout, proc.stderr):
                try:
                    f.close()
                except OSError:
                    pass
        wiped = wipe()

    if outcome == "completed" and over:
        outcome, note = "case_output_limit", "output found after the last reply"
    if outcome == "completed":
        now = oom_kills()
        if oom0 is not None and now is not None and now > oom0:
            outcome, note = "case_memory", "cgroup oom_kill"
    stdout = bytes(chan.bufs[chan.out_fd]) if chan else b""
    stderr = bytes(chan.bufs[chan.err_fd]) if chan else b""
    return {
        "outcome": outcome,
        "steps": steps if outcome == "completed" else [],
        "wall_ms": wall_ms,
        "stdout_b64": base64.b64encode(stdout).decode(),
        "stderr_b64": base64.b64encode(stderr).decode(),
        "x_note": note,
        "x_cleanup": {"killed": killed, "all_reaped": gone, "wiped": wiped},
    }


# ---------------------------------------------------------------- Run

def _cpu_ms(ru):
    return int((ru.ru_utime + ru.ru_stime) * 1000)


def main():
    if os.getpid() != 1:
        sys.stderr.write("harness must run as PID 1 of the worker container\n")
        sys.exit(2)
    harden_self()
    payload = json.loads(sys.stdin.buffer.read().decode())
    files_b64 = {}
    for name, b64 in payload["code_files"].items():
        if not FILE_RE.match(name):
            sys.stderr.write("bad file name\n")
            sys.exit(2)
        base64.b64decode(b64, validate=True)
        files_b64[name] = b64
    os.set_inheritable(3, False)
    chan = os.fdopen(3, "wb", buffering=0)
    run_id = payload["run_id"]
    n = 0
    for idx, case in enumerate(payload["cases"]):
        r = run_case(case["script"], files_b64, payload["limits"], idx)
        rec = {"type": "case", "run_id": run_id, "case_id": case["script"].get("case_id"),
               "request_nonce": case["request_nonce"], "result": r}
        chan.write((json.dumps(rec) + "\n").encode())
        n += 1
    cpu = read_kv(CGROUP + "/cpu.stat")
    summary = {
        "type": "summary", "run_id": run_id, "run_nonce": payload["run_nonce"], "cases_run": n,
        "oom_kill": oom_kills(),
        "cgroup_cpu_usage_usec": None if cpu is None else cpu.get("usage_usec"),
        "children_cpu_ms": _cpu_ms(resource.getrusage(resource.RUSAGE_CHILDREN)),
        "self_cpu_ms": _cpu_ms(resource.getrusage(resource.RUSAGE_SELF)),
    }
    chan.write((json.dumps(summary) + "\n").encode())
    chan.close()


if __name__ == "__main__":
    main()
