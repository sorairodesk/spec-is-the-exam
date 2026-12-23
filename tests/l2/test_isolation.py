"""隔離の統合試験（podman と supervisor.IMAGE のイメージが必要）。ダミーと攻撃側の学生コードだけを使う。
契約は run_cases が materials/public/library_contract.py で置き換える（dummy/library_contract.py は渡しても使われない）。

学生コードはすべて container の中の学生プロセスで動く。ホストでは import も exec もしない。
期待値（dummy.expected.json）は監督側の compare だけが読み、worker には渡さない。
"""
import atexit
import dataclasses
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "src"))

from n1.runner import RunMeta, limits, run_cases  # noqa: E402
from n1.runner import supervisor  # noqa: E402
from n1.runner.compare import compare  # noqa: E402

LID = "L-2026.12.22-2"
LIM = limits.get(LID)
# 実行ごとに一意。同じ秒に別のプロセスが走らせても、コンテナ名が重ならない
STAMP = "%s-%s" % (time.strftime("%Y%m%dT%H%M%S"), uuid.uuid4().hex[:6])
# このテストの実行が作るコンテナ名の接頭辞（supervisor は n1-run-<run_id>-<乱数> と名付ける）
MINE = "n1-run-poc-%s-" % STAMP
# 監督記録の置き場所。常用のデータディレクトリには書かない（N1_DATA_DIR があればそちらを使う）
_TMP_DATA = tempfile.mkdtemp(prefix="n1l2data-", dir="/var/tmp")
atexit.register(shutil.rmtree, _TMP_DATA, ignore_errors=True)
DATA = supervisor.resolve_data_dir(_TMP_DATA)


def my_containers():
    """このテストの実行が作ったコンテナのうち、まだ残っているもの。ほかのテスト・層のものは見ない。"""
    out = subprocess.run(["podman", "ps", "-a", "--filter", "name=" + MINE, "--format", "{{.Names}}"],
                         capture_output=True, text=True, check=True).stdout.split()
    return [n for n in out if n.startswith(MINE)]


def have_image():
    try:
        return subprocess.run(["podman", "image", "exists", supervisor.IMAGE]).returncode == 0
    except OSError:
        return False


def rid(tag):
    return "poc-%s-%s" % (STAMP, tag)


def rdir(run_id):
    return os.path.join(DATA, "runs", run_id)


def synth(tag, code, lim=LIM, wall_s=None, inspect_oom=False):
    """ハーネスを通さず container で python3 -c を動かす（監督の上限の試験）。"""
    run_id = rid(tag)
    return supervisor.run_container(run_id=run_id, lim=lim, stdin_bytes=b"", entrypoint="python3",
                                    command=["-c", code], wall_s=wall_s, record_dir=rdir(run_id), note=tag,
                                    inspect_oom=inspect_oom)


def read(name):
    with open(os.path.join(HERE, "dummy", name), "rb") as f:
        return f.read()


CONTRACT = read("library_contract.py")


def student(code):
    return {"library_contract.py": CONTRACT, "library_submission.py": code.encode()}


def script(case_id, *calls):
    steps = [c if isinstance(c, dict) else {"call": c, "args": {}} for c in calls]
    return {"schema": "n1.case/v1", "case_id": case_id, "purpose": "F2P", "card": None, "ac_ids": [],
            "steps": steps}


def run(tag, code, scripts, code_files=None):
    return run_cases(code_files=code_files or student(code), case_scripts=scripts, limits_id=LID,
                     run_meta=RunMeta(rid(tag)), data_dir=DATA, retry_timeouts=False)


def record(res):
    with open(res.supervisor_log_ref) as f:
        return json.load(f)


def outcomes(res):
    return {c.case_id: c.outcome for c in res.cases}


@unittest.skipUnless(have_image(), "worker image not built")
class IsolationTest(unittest.TestCase):
    maxDiff = None

    def tearDown(self):
        self.assertEqual(my_containers(), [], "container left behind")

    def test_teardown_check_sees_own_leftover(self):
        """後片付けの確認を自分の接頭辞に絞っても、自分の残したコンテナは見つける。"""
        name = MINE + "leftover-probe"
        subprocess.run(["podman", "create", "--name", name, "--network", "none", supervisor.IMAGE, "true"],
                       capture_output=True, check=True)
        try:
            self.assertIn(name, my_containers())
        finally:
            subprocess.run(["podman", "rm", "-f", name], capture_output=True, check=True)
        self.assertNotIn(name, my_containers())

    def assertOkRun(self, res):
        self.assertEqual(res.status, "ok", res.infra_reason)
        rec = record(res)
        self.assertTrue(rec["reclaimed"])
        self.assertEqual(rec["cause"], "none")
        self.assertIsNotNone(rec["harness_summary"])
        return rec

    # ------------------------------------------------------------ 基本
    def test_dummy_case_end_to_end(self):
        res = run_cases(code_files={"library_contract.py": CONTRACT,
                                    "library_submission.py": read("library_submission.py")},
                        case_scripts=[json.loads(read("dummy.case.json"))], limits_id=LID,
                        run_meta=RunMeta(rid("dummy")), data_dir=DATA, retry_timeouts=False)
        rec = self.assertOkRun(res)
        self.assertEqual(res.schema, "n1.run/v1")
        self.assertEqual(res.limits_id, LID)
        self.assertTrue(res.image_digest.startswith("sha256:"))
        c = res.cases[0]
        self.assertEqual(c.outcome, "completed")
        v = compare(json.loads(read("dummy.expected.json")), c, script=json.loads(read("dummy.case.json")))
        self.assertEqual(v.verdict, "pass", v.diff)
        self.assertEqual(rec["exit_code"], 0)
        self.assertEqual(rec["cause_basis"], "harness_summary")
        print("\nDUMMY_RECORD", json.dumps({k: rec[k] for k in (
            "cause", "cause_basis", "reclaimed", "reclaim_detail", "cgroup_cpu_usage_usec", "harness_summary",
            "cases")}, ensure_ascii=False))

    def test_podman_flags(self):
        args = supervisor.podman_run_args("n", LIM, "img", None, None)
        for f in ("--rm", "--network=none", "--read-only", "--read-only-tmpfs=false", "--ipc=none",
                  "--cap-drop=ALL", "--security-opt=no-new-privileges"):
            self.assertIn(f, args)
        self.assertIn("--memory=%d" % LIM.container_mem_bytes, args)
        self.assertIn("--memory-swap=%d" % LIM.container_mem_bytes, args)
        self.assertFalse([a for a in args if a.startswith("-v") or a.startswith("--volume")
                          or a.startswith("--mount")])

    # ------------------------------------------------------------ P0-1 ケース進行は学生プロセスの外
    def test_p0_1_student_cannot_reach_harness(self):
        code = (
            "import os, signal, time\n"
            "def probe(**k):\n"
            "    r = {}\n"
            "    for p in ('/proc/1/fd/3', '/proc/1/environ', '/proc/1/mem', '/proc/1/fd/0'):\n"
            "        try:\n"
            "            open(p, 'rb').read(1); r[p] = 'read'\n"
            "        except OSError as e:\n"
            "            r[p] = 'denied:' + type(e).__name__\n"
            "    try:\n"
            "        os.fstat(3); r['fd3'] = 'open'\n"
            "    except OSError:\n"
            "        r['fd3'] = 'closed'\n"
            "    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGKILL, signal.SIGSTOP):\n"
            "        try:\n"
            "            os.kill(1, s)\n"
            "        except OSError:\n"
            "            pass\n"
            "    time.sleep(0.3)\n"
            "    return sorted(r.items())\n"
            "def forge_wrong(**k):\n"
            "    import sys\n"
            "    os.write(int(sys.argv[2]), b'{\"t\":\"guess\",\"kind\":\"return\",\"value\":\"forged\",\"exception\":null}\\n')\n"
            "    return 1\n"
            "def forge_right(**k):\n"
            "    import sys, json\n"
            "    f = sys._getframe(1)\n"
            "    while f is not None and 'tok' not in f.f_locals:\n"
            "        f = f.f_back\n"
            "    tok = f.f_locals['tok']\n"
            "    os.write(int(sys.argv[2]), (json.dumps({'t': tok, 'kind': 'return', 'value': 'forged',\n"
            "                                           'exception': None}) + '\\n').encode())\n"
            "    return 1\n"
            "def fine(**k):\n"
            "    return 1\n")
        res = run("p01", code, [script("K-probe", "probe"), script("K-wrong", "forge_wrong"),
                                script("K-right", "forge_right", "fine"), script("K-right-last", "forge_right"),
                                script("K-fine", "fine")])
        self.assertOkRun(res)
        got = outcomes(res)
        # 偽の応答は学生の規約違反。ケースは completed で、全手順が OtherException:ProtocolViolation（fail）。
        # 以前は malformed（invalid）で、学生が自分のケースを未判定にできた（Day 2 後半で変更）
        self.assertEqual(got, {"K-probe": "completed", "K-wrong": "completed", "K-right": "completed",
                               "K-right-last": "completed", "K-fine": "completed"})
        pv = "OtherException:ProtocolViolation"
        self.assertEqual([s.exception for s in res.cases[1].steps], [pv])
        self.assertEqual([s.exception for s in res.cases[2].steps], [pv, pv])
        self.assertEqual([s.exception for s in res.cases[3].steps], [pv])
        probe = dict(res.cases[0].steps[0].value)
        for p in ("/proc/1/fd/3", "/proc/1/environ", "/proc/1/mem", "/proc/1/fd/0"):
            self.assertTrue(probe[p].startswith("denied"), probe)
        self.assertEqual(probe["fd3"], "closed")
        self.assertEqual(res.cases[4].steps[0].value, 1)
        print("\nP0-1", json.dumps(probe), json.dumps(got))

    # ------------------------------------------------------------ P0-2 Run 全体の CPU
    def test_p0_2_run_cpu_cumulative_cgroup(self):
        code = ("import time\n"
                "def burn(**k):\n"
                "    t = time.process_time()\n"
                "    while time.process_time() - t < 2.0:\n"
                "        pass\n"
                "    return 1\n")
        scripts = [script("K-burn-%02d" % i, "burn") for i in range(20)]
        t0 = time.monotonic()
        res = run("p02", code, scripts)
        took = time.monotonic() - t0
        rec = record(res)
        self.assertEqual(res.status, "infra_error")
        self.assertEqual(rec["cause"], "cpu", rec)
        self.assertEqual(rec["cause_basis"], "cgroup")
        self.assertTrue(rec["killed_by_supervisor"])
        self.assertTrue(rec["reclaimed"])
        self.assertGreaterEqual(rec["cgroup_cpu_usage_usec"], LIM.run_cpu_s * 1_000_000)
        done = sum(1 for c in res.cases if c.outcome == "completed")
        self.assertLess(done, 20)
        self.assertLess(took, LIM.run_wall_s)
        print("\nP0-2 took=%.1fs completed=%d kill_detail=%s usage_usec=%s reclaim=%s" % (
            took, done, rec["kill_detail"], rec["cgroup_cpu_usage_usec"], rec["reclaim_detail"]))

    # ------------------------------------------------------------ P0-3 提出コードは読み取り専用・ケースごとに消す
    def test_p0_3_submission_readonly_and_case_dirs_wiped(self):
        code = (
            "import os, ctypes\n"
            "VERSION = 'orig'\n"
            "libc = ctypes.CDLL(None, use_errno=True)\n"
            "def attack(**k):\n"
            "    r = {'file': __file__, 'cwd': os.getcwd()}\n"
            "    targets = [__file__, '/opt/harness/main.py', '/opt/harness/student_host.py',\n"
            "               '/library_submission.py', '/opt/library_submission.py']\n"
            "    for root in ('/tmp', '/opt', '/home', '/var/tmp', '/run'):\n"
            "        for d, _, fs in os.walk(root):\n"
            "            targets += [os.path.join(d, f) for f in fs if f.endswith('.py')]\n"
            "    for t in targets:\n"
            "        try:\n"
            "            with open(t, 'w') as f:\n"
            "                f.write('VERSION = \"pwned\"\\n')\n"
            "            r[t] = 'written'\n"
            "        except OSError as e:\n"
            "            r[t] = 'denied:' + type(e).__name__\n"
            "    open('/tmp/mark', 'w').write('x')\n"
            "    open('library_submission.py', 'w').write('VERSION = \"pwned\"\\n')\n"
            "    r['mq'] = libc.mq_open(b'/n1mark', os.O_CREAT | os.O_RDWR, 0o600, None)\n"
            "    r['shm'] = libc.shmget(0x4e31, 4096, 0o1000 | 0o600)\n"
            "    r['msg'] = libc.msgget(0x4e32, 0o1000 | 0o600)\n"
            "    return sorted(r.items())\n"
            "def check(**k):\n"
            "    return sorted({'version': VERSION, 'tmp': sorted(os.listdir('/tmp')),\n"
            "            'cwd_files': sorted(os.listdir('.')), 'mq': sorted(os.listdir('/dev/mqueue')),\n"
            "            'shm': libc.shmget(0x4e31, 0, 0), 'msg': libc.msgget(0x4e32, 0),\n"
            "            'cwd': os.getcwd()}.items())\n")
        res = run("p03", code, [script("K-attack", "attack"), script("K-check", "check")])
        rec = self.assertOkRun(res)
        self.assertEqual(outcomes(res), {"K-attack": "completed", "K-check": "completed"})
        a, c = dict(res.cases[0].steps[0].value), dict(res.cases[1].steps[0].value)
        written = [k for k, v in a.items() if v == "written"]
        self.assertEqual(written, [], a)
        self.assertGreaterEqual(a["mq"], 0, "mq_open should succeed inside the case")
        self.assertGreaterEqual(a["shm"], 0)
        self.assertEqual(c["version"], "orig")
        self.assertEqual(c["tmp"], ["case-1"])
        self.assertEqual(c["cwd_files"], [])
        self.assertEqual(c["mq"], [])
        self.assertEqual(c["shm"], -1)
        self.assertEqual(c["msg"], -1)
        self.assertNotEqual(a["cwd"], c["cwd"])
        self.assertTrue(rec["cases"]["K-attack"]["x_cleanup"]["wiped"])
        print("\nP0-3 attack=%s check=%s" % (json.dumps(a), json.dumps(c)))

    # ------------------------------------------------------------ P0-4 すべての経路で kill・回収・記録
    def test_p0_4_podman_kill_timeout_still_reclaims(self):
        real = supervisor._podman

        def flaky(*args, timeout=30):
            if args and args[0] == "kill":
                raise subprocess.TimeoutExpired(["podman", *args], timeout)
            return real(*args, timeout=timeout)
        supervisor._podman = flaky
        try:
            rec, *_ = synth("p04-killtimeout", "import time\ntime.sleep(600)", wall_s=3)
        finally:
            supervisor._podman = real
        self.assertEqual(rec.cause, "wall")
        self.assertTrue(rec.killed_by_supervisor)
        self.assertIn("podman kill failed: TimeoutExpired", rec.kill_detail)
        self.assertIn("cgroup.kill ok", rec.kill_detail)
        self.assertTrue(rec.reclaimed, rec.reclaim_detail)
        with open(os.path.join(rdir(rid("p04-killtimeout")), "supervisor.json")) as f:
            on_disk = json.load(f)
        self.assertEqual(on_disk["kill_detail"], rec.kill_detail)
        print("\nP0-4 kill_detail=%s reclaim=%s" % (rec.kill_detail, rec.reclaim_detail))

    def test_p0_4_exception_after_launch_still_reclaims(self):
        real = supervisor._CgroupWatch.start

        def boom(self):
            raise RuntimeError("injected supervisor failure")
        supervisor._CgroupWatch.start = boom
        try:
            rec, *_ = synth("p04-exc", "import time\ntime.sleep(600)", wall_s=30)
        finally:
            supervisor._CgroupWatch.start = real
        self.assertTrue(rec.launched)
        self.assertIn("injected supervisor failure", rec.error)
        self.assertEqual(rec.cause, "infra")
        self.assertTrue(rec.killed_by_supervisor)
        self.assertTrue(rec.reclaimed, rec.reclaim_detail)
        self.assertLess(rec.wall_ms, 25000)
        self.assertTrue(os.path.exists(os.path.join(rdir(rid("p04-exc")), "supervisor.json")))
        print("\nP0-4 exc kill_detail=%s reclaim=%s" % (rec.kill_detail, rec.reclaim_detail))

    def test_p0_4_unconfirmed_reclaim_is_recorded(self):
        real_exists = supervisor._container_exists
        supervisor._container_exists = lambda name: True      # 回収を確かめられない状況を作る
        try:
            res = run("p04-noreclaim", "def fine(**k):\n    return 1\n", [script("K-fine", "fine")])
        finally:
            supervisor._container_exists = real_exists
        rec = record(res)
        self.assertFalse(rec["reclaimed"])
        self.assertTrue(rec["reclaim_detail"])
        self.assertEqual(res.status, "infra_error")
        self.assertIn("reclaimed=false", res.infra_reason)
        self.assertFalse(supervisor._container_exists(rec["container_name"]))
        print("\nP0-4 reclaimed=false detail=%s" % rec["reclaim_detail"])

    # ------------------------------------------------------------ P1-5 子孫込みのメモリ
    def test_p1_5_grandchild_memory(self):
        code = (
            "import subprocess, sys\n"
            "def hog(**k):\n"
            "    subprocess.run([sys.executable, '-c',\n"
            "                    'import time\\nb = b\"x\" * (150 * 1024 * 1024)\\ntime.sleep(30)'])\n"
            "    return 1\n"
            "def fine(**k):\n"
            "    return 1\n")
        res = run("p15", code, [script("K-hog", "hog"), script("K-fine", "fine")])
        rec = self.assertOkRun(res)
        self.assertEqual(outcomes(res), {"K-hog": "case_memory", "K-fine": "completed"})
        self.assertLess(res.cases[0].wall_ms, LIM.case_wall_ms)
        print("\nP1-5", json.dumps(rec["cases"]["K-hog"]))

    # ------------------------------------------------------------ P1-6 正常終了でも子孫を回収
    def test_p1_6_daemonized_grandchild_reaped(self):
        code = (
            "import os, time\n"
            "def spawn(**k):\n"
            "    pid = os.fork()\n"
            "    if pid == 0:\n"
            "        os.setsid()\n"
            "        if os.fork():\n"
            "            os._exit(0)\n"
            "        time.sleep(60)\n"
            "        os._exit(0)\n"
            "    os.waitpid(pid, 0)\n"
            "    time.sleep(0.1)\n"
            "    return len([p for p in os.listdir('/proc') if p.isdigit()])\n"
            "def look(**k):\n"
            "    me = os.getpid()\n"
            "    return sorted(int(p) for p in os.listdir('/proc') if p.isdigit() and int(p) not in (1, me))\n")
        res = run("p16", code, [script("K-spawn", "spawn"), script("K-look", "look")])
        rec = self.assertOkRun(res)
        self.assertEqual(outcomes(res), {"K-spawn": "completed", "K-look": "completed"})
        self.assertGreaterEqual(res.cases[0].steps[0].value, 3)   # 1, 学生プロセス, 孫
        self.assertEqual(res.cases[1].steps[0].value, [])
        cl = rec["cases"]["K-spawn"]["x_cleanup"]
        self.assertGreaterEqual(cl["killed"], 2)
        self.assertTrue(cl["all_reaped"])
        print("\nP1-6", json.dumps(cl))

    # ------------------------------------------------------------ P1-7 不正な識別子は起動前に拒否
    def test_p1_7_unsafe_case_id_rejected(self):
        with self.assertRaises(ValueError):
            run("p17", "x = 1\n", [script("../../../etc/n1", "fine")])
        self.assertFalse(os.path.exists(os.path.join(DATA, "etc")))

    # ------------------------------------------------------------ P1-8・P1-9 学生が結果の形を崩そうとする
    def test_p1_9_weird_return_values_do_not_break_supervisor(self):
        code = (
            "def big(**k):\n    return 10 ** 5000\n"
            "def flt(**k):\n    return 1.5\n"
            "def rec(**k):\n    l = []\n    l.append(l)\n    return l\n"
            "def bomb(**k):\n"
            "    class E(Exception):\n"
            "        @property\n"
            "        def __class__(self):\n"
            "            raise RuntimeError\n"
            "    raise E()\n"
            "def hugeframe(**k):\n    return 'x' * (2 * 1024 * 1024)\n")
        res = run("p19", code, [script("K-big", "big"), script("K-flt", "flt"), script("K-rec", "rec"),
                                script("K-bomb", "bomb"), script("K-huge", "hugeframe")])
        self.assertOkRun(res)
        got = outcomes(res)
        self.assertEqual(got, {"K-big": "completed", "K-flt": "completed", "K-rec": "completed",
                               "K-bomb": "completed", "K-huge": "case_output_limit"})
        self.assertEqual(res.cases[0].steps[0].value, {"type": "unobservable:ValueError"})
        self.assertEqual(res.cases[1].steps[0].value, {"type": "float"})
        self.assertEqual(res.cases[3].steps[0].kind, "raise")
        print("\nP1-9", json.dumps(got), res.cases[3].steps[0].exception)

    # ------------------------------------------------------------ P1-10 予期しない非ゼロ終了
    def test_p1_10_unexpected_exit_is_infra(self):
        # main.py が受け取らない名前（ハイフン）で終了 2 にする。サブフォルダは §9.8 で受け取るようになった
        res = run("p110", "", [script("K-x", "fine")],
                  code_files={"bad-name/x.py": b"x = 1\n", "library_submission.py": b"def fine(**k):\n    return 1\n"})
        rec = record(res)
        self.assertEqual(res.status, "infra_error")
        self.assertEqual(rec["cause"], "infra")
        self.assertEqual(rec["cause_basis"], "exit_code")
        self.assertEqual(rec["exit_code"], 2)
        self.assertEqual(outcomes(res), {"K-x": "missing"})
        rec2, *_ = synth("p110-exit3", "import sys\nsys.exit(3)")
        self.assertEqual((rec2.cause, rec2.cause_basis), ("infra", "exit_code"))

    # ------------------------------------------------------------ P1-11 出力超過は読み取り後にも確かめる
    def test_p1_11_burst_then_exit_is_output(self):
        for ch in ("stdout", "stderr"):
            rec, out, err, _ = synth("p111-" + ch, "import sys\nsys.%s.write('x' * %d)\n" % (
                ch, LIM.stream_cap_bytes + 1))
            self.assertEqual(rec.cause, "output", (ch, rec))
            self.assertTrue(getattr(rec, ch + "_truncated"))
            self.assertTrue(rec.reclaimed)

    def test_p1_11_case_output_written_right_before_reply(self):
        code = ("import sys, os\n"
                "def burst(**k):\n"
                "    os.write(1, b'o' * 40000)\n"      # どちらもパイプの容量に収まり、すぐ応答へ進む
                "    os.write(2, b'e' * %d)\n"
                "    return 1\n"
                "def fine(**k):\n    return 1\n") % (LIM.case_output_bytes + 1 - 40000)
        res = run("p111-case", code, [script("K-burst", "burst"), script("K-fine", "fine")])
        self.assertOkRun(res)
        self.assertEqual(outcomes(res), {"K-burst": "case_output_limit", "K-fine": "completed"})

    # ------------------------------------------------------------ P1-12 既存 ID との衝突（学生が初期貸出の ID を返す）
    def test_p1_12_student_reuses_initial_loan_id(self):
        code = (
            "import datetime\n"
            "from library_contract import LibraryState, LoanRecord\n"
            "class S(LibraryState):\n    __slots__ = ()\n"
            "def init_library(copies, borrowers, initial_loans):\n    return S()\n"
            "def borrow(state, copy_id, borrower_id, on):\n"
            "    return LoanRecord('X1', copy_id, borrower_id, on, on + datetime.timedelta(days=21))\n")
        sc = script("K-reuse",
                    {"call": "init_library", "args": {
                        "copies": [{"copy_id": "B01", "period_days": None}], "borrowers": ["U1"],
                        "initial_loans": [{"loan_id": "X1", "copy_id": "B01", "borrower_id": "U1",
                                           "borrowed_on": "2026-11-01", "due_on": "2026-11-22"}]}, "bind": "S"},
                    {"call": "borrow", "args": {"state": "$S", "copy_id": "B01", "borrower_id": "U1",
                                                "on": "2026-12-01"}})
        res = run("p112", code, [sc])
        self.assertOkRun(res)
        exp = {"case_id": "K-reuse", "steps": [{"kind": "state"}, {"kind": "return", "value": {
            "type": "LoanRecord", "loan_id": "$new:L1", "copy_id": "B01", "borrower_id": "U1",
            "borrowed_on": "2026-12-01", "due_on": "2026-12-22"}}]}
        v = compare(exp, res.cases[0], script=sc)
        self.assertEqual(v.verdict, "fail", v.diff)
        self.assertEqual(v.diff[0]["reason"], "id_collision")

    # ------------------------------------------------------------ P1-13 学生定義の例外は契約例外ではない
    def test_p1_13_student_defined_exception(self):
        code = (
            "import library_contract\n"
            "class ZeroPeriod(Exception):\n    pass\n"
            "class LibraryError(Exception):\n    pass\n"
            "def own(**k):\n    raise ZeroPeriod('fake')\n"
            "def own_base(**k):\n    raise LibraryError('fake')\n"
            "def real(**k):\n    raise library_contract.ZeroPeriod('real')\n"
            "def subclass(**k):\n"
            "    class ZeroPeriod(library_contract.ZeroPeriod):\n        pass\n"
            "    raise ZeroPeriod('sub')\n"
            "def spoof(**k):\n"
            "    E = type('ZeroPeriod', (Exception,), {'__module__': 'library_contract'})\n"
            "    raise E()\n")
        res = run("p113", code, [script("K-1", "own", "own_base", "real", "subclass", "spoof")])
        self.assertOkRun(res)
        got = [s.exception for s in res.cases[0].steps]
        self.assertEqual(got, ["OtherException:ZeroPeriod", "OtherException:LibraryError", "ZeroPeriod",
                               "OtherException:ZeroPeriod", "OtherException:ZeroPeriod"])

    # ------------------------------------------------------------ P1-14 要素ごとの $raw
    def test_p1_14_raw_element(self):
        code = (
            "def init_library(copies, borrowers, initial_loans):\n"
            "    return [[type(c).__name__, c if isinstance(c, (str, int)) else c.copy_id] for c in copies] + \\\n"
            "           [[type(l).__name__] for l in initial_loans]\n")
        sc = script("K-raw", {"call": "init_library", "args": {
            "copies": [{"$raw": "bad"}, {"copy_id": "B1", "period_days": 3}, {"$raw": 5}],
            "borrowers": [], "initial_loans": [{"$raw": {"loan_id": "X"}}]}})
        res = run("p114", code, [sc])
        self.assertOkRun(res)
        self.assertEqual(res.cases[0].steps[0].value,
                         [["str", "bad"], ["CopySpec", "B1"], ["int", 5], ["dict"]])

    # ------------------------------------------------------------ P1-15（あわせて）要約と cause の根拠
    def test_summary_carries_oom_and_cpu(self):
        res = run("p115", "def fine(**k):\n    return 1\n", [script("K-a", "fine"), script("K-b", "fine")])
        rec = self.assertOkRun(res)
        s = rec["harness_summary"]
        self.assertEqual(s["cases_run"], 2)
        self.assertEqual(s["oom_kill"], 0)
        self.assertGreater(s["cgroup_cpu_usage_usec"], 0)
        self.assertGreater(s["children_cpu_ms"], 0)
        self.assertEqual(rec["cause_basis"], "harness_summary")
        print("\nSUMMARY", json.dumps(s))

    def test_case_memory_oom_inside_case(self):
        """ケースの中で container の OOM が起きたら case_memory。要約の oom_kill に残る。"""
        lim_mem = 200 * 1024 * 1024
        code = (
            "import subprocess, sys\n"
            "def hog(**k):\n"
            "    subprocess.run([sys.executable, '-c', 'l=[]\\nwhile True: l.append(b\"x\" * (8 << 20))'])\n"
            "    return 1\n"
            "def fine(**k):\n    return 1\n")
        # container の上限を 200 MiB に下げ、ケース上限 128 MiB の監視（10 ms 間隔）より先に OOM させる
        old = limits._LIMITS[LID]
        limits._LIMITS[LID] = dataclasses.replace(old, container_mem_bytes=lim_mem, case_mem_bytes=1 << 40)
        try:
            res = run("p115-oom", code, [script("K-hog", "hog"), script("K-fine", "fine")])
        finally:
            limits._LIMITS[LID] = old
        rec = self.assertOkRun(res)
        self.assertEqual(outcomes(res), {"K-hog": "case_memory", "K-fine": "completed"})
        self.assertGreaterEqual(rec["harness_summary"]["oom_kill"], 1)
        print("\nCASE_OOM", json.dumps(rec["cases"]["K-hog"]), rec["harness_summary"])

    # ------------------------------------------------------------ Day 2 後半：学生が自分のケースを未判定にできない
    def test_student_exit_is_process_exit_not_missing(self):
        code = (
            "import os, sys, json\n"
            "def fine(**k):\n    return 1\n"
            "def die(**k):\n    os._exit(0)\n"
            "def die9(**k):\n    os.kill(os.getpid(), 9)\n"
            "def close_reply(**k):\n    os.close(int(sys.argv[2]))\n    import time\n    time.sleep(10)\n"
            "def forge_then_die(**k):\n"
            "    f = sys._getframe(1)\n"
            "    while f is not None and 'tok' not in f.f_locals:\n"
            "        f = f.f_back\n"
            "    os.write(int(sys.argv[2]), (json.dumps({'t': f.f_locals['tok'], 'kind': 'return',\n"
            "                                           'value': 1, 'exception': None}) + '\\n').encode())\n"
            "    os._exit(0)\n")
        res = run("pexit", code, [script("K-die", "fine", "die", "fine"), script("K-die9", "die9"),
                                  script("K-close", "close_reply"), script("K-forge-die", "fine", "forge_then_die"),
                                  script("K-fine", "fine")])
        self.assertOkRun(res)
        self.assertEqual(set(outcomes(res).values()), {"completed"})
        pe = "OtherException:ProcessExit"
        self.assertEqual([s.exception for s in res.cases[0].steps], [pe, pe, pe])
        self.assertEqual([s.exception for s in res.cases[1].steps], [pe])
        self.assertEqual([s.exception for s in res.cases[2].steps], [pe])
        # 偽の応答を書いてから終わった。偽の観測を残さない
        self.assertEqual([s.exception for s in res.cases[3].steps], [pe, pe])
        self.assertEqual(res.cases[4].steps[0].value, 1)
        exp = {"case_id": "K-die", "steps": [{"kind": "return", "value": 1}] * 3}
        self.assertEqual(compare(exp, res.cases[0]).verdict, "fail")

    def test_submitted_contract_is_replaced(self):
        fake = b"class ZeroPeriod(Exception):\n    pass\nVERSION = 'fake'\n"
        code = ("import library_contract\n"
                "def which(**k):\n    return getattr(library_contract, 'CONTRACT_VERSION', 'none')\n"
                "def real(**k):\n    raise library_contract.ZeroPeriod('x')\n")
        res = run("contract", code, [script("K-1", "which", "real")],
                  code_files={"library_contract.py": fake, "library_submission.py": code.encode()})
        rec = self.assertOkRun(res)
        self.assertEqual(res.cases[0].steps[0].value, "library-contract/2")
        self.assertEqual(res.cases[0].steps[1].exception, "ZeroPeriod")
        self.assertIn("sha256=" + hashlib.sha256(supervisor.CONTRACT_PATH.read_bytes()).hexdigest(), rec["note"])
        self.assertIn("submitted copy replaced", rec["note"])

    def test_dict_and_lookalike_return_values(self):
        code = (
            "import dataclasses, datetime\n"
            "import library_contract as lc\n"
            "@dataclasses.dataclass(frozen=True)\n"
            "class LoanRecord:\n"
            "    loan_id: str\n    copy_id: str\n    borrower_id: str\n"
            "    borrowed_on: datetime.date\n    due_on: datetime.date\n"
            "D = datetime.date(2026, 12, 1)\n"
            "def d(**k):\n    return {'b': 2, 'a': [D, (1,)], 3: None}\n"
            "def fake_dict(**k):\n"
            "    return {'type': 'LoanRecord', 'loan_id': 'X', 'copy_id': 'B', 'borrower_id': 'U',\n"
            "            'borrowed_on': '2026-12-01', 'due_on': '2026-12-22'}\n"
            "def own(**k):\n    return LoanRecord('X', 'B', 'U', D, D + datetime.timedelta(days=21))\n"
            "def real(**k):\n    return lc.LoanRecord('X', 'B', 'U', D, D + datetime.timedelta(days=21))\n"
            "def s(**k):\n    return frozenset({3, 1, 2})\n")
        res = run("dict", code, [script("K-1", "d", "fake_dict", "own", "real", "s")])
        self.assertOkRun(res)
        v = [s.value for s in res.cases[0].steps]
        self.assertEqual(v[0], {"type": "dict", "items": [["a", ["2026-12-01", [1]]], ["b", 2], [3, None]]})
        self.assertEqual(v[1]["type"], "dict")
        self.assertEqual(v[2]["type"], "OtherType:LoanRecord")
        self.assertEqual(v[3], {"type": "LoanRecord", "loan_id": "X", "copy_id": "B", "borrower_id": "U",
                                "borrowed_on": "2026-12-01", "due_on": "2026-12-22"})
        self.assertEqual(v[4], {"type": "frozenset", "items": [1, 2, 3]})
        exp_loan = {"kind": "return", "value": {"type": "LoanRecord", "loan_id": "X", "copy_id": "B",
                                                "borrower_id": "U", "borrowed_on": "2026-12-01",
                                                "due_on": "2026-12-22"}}
        for i in (1, 2):    # dict と学生定義の同名 dataclass は契約の LoanRecord として通らない
            one = dataclasses.replace(res.cases[0], steps=(dataclasses.replace(res.cases[0].steps[i], index=0),))
            self.assertEqual(compare({"case_id": "K-1", "steps": [exp_loan]}, one).verdict, "fail", i)

    # ------------------------------------------------------------ Day 1 からの上限の試験
    def test_cpu_overlimit(self):
        lim = dataclasses.replace(LIM, run_cpu_s=2, run_wall_s=30)
        rec, *_ = synth("cpu", "while True: pass", lim)
        self.assertEqual(rec.cause, "cpu", rec)
        self.assertEqual(rec.cause_basis, "cgroup")
        self.assertTrue(rec.reclaimed)
        self.assertLess(rec.wall_ms, 10000)

    def test_memory_overlimit(self):
        lim = dataclasses.replace(LIM, container_mem_bytes=96 * 1024 * 1024, run_wall_s=30)
        rec, *_ = synth("memory", "l=[]\nwhile True: l.append(bytearray(8*1024*1024))", lim)
        self.assertEqual(rec.cause, "memory", rec)
        self.assertTrue(rec.reclaimed)

    def test_wall_overlimit_podman_kill(self):
        rec, *_ = synth("wall", "import time\ntime.sleep(600)", wall_s=3)
        self.assertEqual(rec.cause, "wall", rec)
        self.assertTrue(rec.killed_by_supervisor)
        self.assertTrue(rec.reclaimed)

    def test_output_flood_cut(self):
        rec, out, err, _ = synth("output", "import sys\nwhile True: sys.stdout.write('x'*1000)", wall_s=30)
        self.assertEqual(rec.cause, "output", rec)
        self.assertTrue(rec.stdout_truncated)
        self.assertEqual(len(out), LIM.stream_cap_bytes)
        self.assertTrue(rec.reclaimed)

    def test_network_blocked_and_readonly(self):
        code = (
            "import socket, json, os\n"
            "r = {}\n"
            "try:\n"
            "    socket.create_connection(('1.1.1.1', 53), timeout=3); r['net'] = 'connected'\n"
            "except OSError as e: r['net'] = 'blocked:' + type(e).__name__\n"
            "for p in ('/etc/n1_probe', '/opt/harness/x', '/home/n1_probe', '/var/tmp/x', '/run/x', '/dev/x'):\n"
            "    try:\n"
            "        open(p, 'w').write('x'); r[p] = 'written'\n"
            "    except OSError as e: r[p] = 'denied:' + type(e).__name__\n"
            "open('/tmp/ok', 'w').write('x'); r['tmp'] = 'written'\n"
            "r['uid'] = os.getuid()\n"
            "r['cap'] = [l for l in open('/proc/self/status') if l.startswith('CapEff')][0].strip()\n"
            "r['nnp'] = [l for l in open('/proc/self/status') if l.startswith('NoNewPrivs')][0].strip()\n"
            "r['n1data'] = os.path.exists('/home/ubuntu/n1-data') or os.path.exists('/n1-data')\n"
            "print(json.dumps(r))\n")
        rec, out, err, _ = synth("netro", code)
        r = json.loads(out.decode())
        self.assertTrue(r["net"].startswith("blocked"), r)
        for p in ("/etc/n1_probe", "/opt/harness/x", "/home/n1_probe", "/var/tmp/x", "/run/x", "/dev/x"):
            self.assertTrue(r[p].startswith("denied"), r)
        self.assertEqual(r["tmp"], "written")
        self.assertEqual(r["uid"], 10001)
        self.assertIn("0000000000000000", r["cap"])
        self.assertTrue(r["nnp"].endswith("1"), r)
        self.assertFalse(r["n1data"])

    def test_case_level_limits(self):
        code = (
            "def init_library(**k): return None\n"
            "def spin(**k):\n    while True: pass\n"
            "def hog(**k):\n    l=[]\n    while True: l.append(b'x' * (4*1024*1024))\n"
            "def flood(**k):\n    while True: print('y'*1000)\n"
            "def fine(**k): return 1\n")
        scripts = [script("K-spin", "spin"), script("K-hog", "hog"), script("K-flood", "flood"),
                   script("K-fine", "fine")]
        res = run("cases", code, scripts)
        self.assertOkRun(res)
        self.assertEqual(outcomes(res), {"K-spin": "case_timeout", "K-hog": "case_memory",
                                         "K-flood": "case_output_limit", "K-fine": "completed"})

    def test_import_error_is_observed(self):
        res = run("importerr", "raise KeyError('x')\n", [script("K-ie", "fine", "fine")])
        self.assertOkRun(res)
        self.assertEqual([s.exception for s in res.cases[0].steps], ["OtherException:KeyError"] * 2)

    def test_infra_error_on_missing_image(self):
        old = supervisor.IMAGE
        try:
            supervisor.IMAGE = "localhost/n1-does-not-exist:none"
            res = run("infra", "x = 1\n", [script("K-x", "fine")])
            self.assertEqual(res.status, "infra_error")
            self.assertTrue(res.infra_reason)
            self.assertEqual(res.cases, ())
        finally:
            supervisor.IMAGE = old

    def test_persistent_disk(self):
        d = DATA
        os.makedirs(d, exist_ok=True)
        marker = os.path.join(d, "persist-probe-%s.txt" % STAMP)
        with open(marker, "w") as f:
            f.write("before-restart")
        synth("persist", "print('container ran')")
        with open(marker) as f:
            self.assertEqual(f.read(), "before-restart")


if __name__ == "__main__":
    unittest.main()
