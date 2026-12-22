"""隔離 PoC の統合試験（podman と localhost/n1-worker:d1 が必要）。ダミーだけを使う。"""
import dataclasses
import json
import os
import subprocess
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "src"))

from n1.runner import limits, run_cases  # noqa: E402
from n1.runner import supervisor  # noqa: E402
from n1.runner._types import RunMeta  # noqa: E402
from n1.runner.compare import compare  # noqa: E402

LIM = limits.get("L-2026.12.22-1")
STAMP = time.strftime("%Y%m%dT%H%M%S")


def have_image():
    r = subprocess.run(["podman", "image", "exists", supervisor.IMAGE])
    return r.returncode == 0


def rid(tag):
    return "poc-%s-%s" % (STAMP, tag)


def rdir(run_id):
    return os.path.join(supervisor.data_dir(), "runs", run_id)


def synth(tag, code, lim=LIM, wall_s=None, inspect_oom=False):
    run_id = rid(tag)
    return supervisor.run_container(run_id=run_id, lim=lim, stdin_bytes=b"", entrypoint="python3",
                                    command=["-c", code], wall_s=wall_s, record_dir=rdir(run_id), note=tag,
                                    inspect_oom=inspect_oom)


def read(name):
    with open(os.path.join(HERE, "dummy", name), "rb") as f:
        return f.read()


def student(code):
    return {"library_submission.py": code.encode()}


def script(case_id, call="due_date"):
    return {"schema": "n1.case/v1", "case_id": case_id, "purpose": "F2P", "card": None, "ac_ids": [],
            "steps": [{"call": call, "args": {}}]}


@unittest.skipUnless(have_image(), "worker image not built")
class IsolationTest(unittest.TestCase):
    def assertNoLeftover(self):
        out = subprocess.run(["podman", "ps", "-a", "--filter", "name=n1-run-", "--format", "{{.Names}}"],
                             capture_output=True, text=True).stdout.strip()
        self.assertEqual(out, "")

    def tearDown(self):
        self.assertNoLeftover()

    # 受け入れ 4
    def test_dummy_case_end_to_end(self):
        run_id = rid("dummy")
        res = run_cases(code_files={"library_submission.py": read("library_submission.py")},
                        case_scripts=[json.loads(read("dummy.case.json"))], limits_id="L-2026.12.22-1",
                        run_meta=RunMeta(run_id))
        self.assertEqual(res.status, "ok", res.infra_reason)
        self.assertEqual(res.schema, "n1.run/v1")
        self.assertTrue(res.image_digest.startswith("sha256:"))
        c = res.cases[0]
        self.assertEqual(c.outcome, "completed")
        v = compare(json.loads(read("dummy.expected.json")), c)
        self.assertEqual(v.verdict, "pass", v.diff)
        rec = json.load(open(res.supervisor_log_ref))
        self.assertTrue(rec["reclaimed"])
        self.assertEqual(rec["exit_code"], 0)

    # 受け入れ 2: podman の引数
    def test_podman_flags(self):
        args = supervisor.podman_run_args("n", LIM, "img", None, None)
        for f in ("--rm", "--network=none", "--read-only", "--cap-drop=ALL",
                  "--security-opt=no-new-privileges"):
            self.assertIn(f, args)
        self.assertIn("--memory=%d" % LIM.container_mem_bytes, args)
        self.assertIn("--memory-swap=%d" % LIM.container_mem_bytes, args)
        self.assertFalse([a for a in args if a.startswith("-v") or a.startswith("--volume")
                          or a.startswith("--mount")])

    # 受け入れ 5
    def test_cpu_overlimit(self):
        lim = dataclasses.replace(LIM, run_cpu_s=2, run_wall_s=30)
        rec, *_ = synth("cpu", "while True: pass", lim)
        self.assertEqual(rec.cause, "cpu", rec)
        self.assertTrue(rec.reclaimed)
        self.assertLess(rec.wall_ms, 10000)

    def test_memory_overlimit(self):
        lim = dataclasses.replace(LIM, container_mem_bytes=96 * 1024 * 1024, run_wall_s=30)
        rec, *_ = synth("memory", "l=[]\nwhile True: l.append(bytearray(8*1024*1024))", lim)
        self.assertEqual(rec.cause, "memory", rec)
        self.assertTrue(rec.reclaimed)

    def test_baseline_measurement(self):
        code = ("import json, resource, time, datetime\n"
                "hwm = [l for l in open('/proc/self/status') if l.startswith('VmHWM')][0].split()[1]\n"
                "print(json.dumps({'vmhwm_kib': int(hwm), 'maxrss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}))\n")
        rec, out, _, _ = synth("baseline", code)
        print("\nBASELINE", out.decode().strip(), "container_wall_ms=%d" % rec.wall_ms)
        run_id = rid("baseline-dummy")
        res = run_cases(code_files={"library_submission.py": read("library_submission.py")},
                        case_scripts=[json.loads(read("dummy.case.json"))], limits_id="L-2026.12.22-1",
                        run_meta=RunMeta(run_id))
        print("\nDUMMY_RUN case_wall_ms=%d" % res.cases[0].wall_ms,
              "container_wall_ms=%d" % json.load(open(res.supervisor_log_ref))["wall_ms"])

    def test_cpus_flag_enforcement_probe(self):
        """--cpus=0.25 が効くか。効くなら CPU 時間/壁時計が約 0.25、効かなければ約 1。FAIL にはせず記録する。"""
        lim = dataclasses.replace(LIM, cpus="0.25")
        code = ("import time\nt=time.monotonic()\nwhile time.monotonic()-t<2: pass\n"
                "print(time.process_time()/(time.monotonic()-t))")
        rec, out, _, _ = synth("cpusprobe", code, lim)
        ratio = float(out.decode())
        print("\nCPUS_PROBE ratio=%.2f (0.25 なら強制あり、約 1 なら強制なし)" % ratio)

    def test_memory_overlimit_oom_confirmed_by_cgroup(self):
        lim = dataclasses.replace(LIM, container_mem_bytes=96 * 1024 * 1024, run_wall_s=30)
        # podman 4.9.3 rootless は State.OOMKilled を false のまま返す（実測）。そこで container 内で
        # 子を OOM させ、cgroup の memory.events の oom_kill を直接読んで OOM を確認する。
        code = ("import subprocess, sys, json\n"
                "p = subprocess.run([sys.executable, '-c', 'l=[]\\nwhile True: l.append(bytearray(8*1024*1024))'])\n"
                "ev = dict(l.split() for l in open('/sys/fs/cgroup/memory.events').read().splitlines())\n"
                "print(json.dumps({'child_rc': p.returncode, 'oom_kill': int(ev['oom_kill'])}))\n")
        rec, out, _, _ = synth("memory-cgroup", code, lim)
        r = json.loads(out.decode())
        print("\nOOM_CGROUP", r)
        self.assertEqual(r["child_rc"], -9)
        self.assertGreaterEqual(r["oom_kill"], 1)
        rec, *_ = synth("memory-inspect", "l=[]\nwhile True: l.append(bytearray(8*1024*1024))", lim,
                        inspect_oom=True)
        print("\nOOM_INSPECT State.OOMKilled =", rec.oom_killed)
        self.assertEqual(rec.cause, "memory")
        self.assertEqual(rec.exit_code, 137)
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
            "for p in ('/etc/n1_probe', '/opt/harness/x', '/home/n1_probe'):\n"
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
        for p in ("/etc/n1_probe", "/opt/harness/x", "/home/n1_probe"):
            self.assertTrue(r[p].startswith("denied"), r)
        self.assertEqual(r["tmp"], "written")
        self.assertEqual(r["uid"], 10001)
        self.assertIn("0000000000000000", r["cap"])
        self.assertTrue(r["nnp"].endswith("1"), r)
        self.assertFalse(r["n1data"])
        print("\nNETRO", json.dumps(r))

    # 受け入れ 6: ケース単位の超過は outcome。status は ok のまま
    def test_case_level_limits(self):
        code = (
            "import time\n"
            "def init_library(**k): return None\n"
            "def spin(**k):\n    while True: pass\n"
            "def hog(**k):\n    l=[]\n    while True: l.append(bytearray(4*1024*1024))\n"
            "def flood(**k):\n    while True: print('y'*1000)\n"
            "def fine(**k): return 1\n")
        scripts = [script("K-spin", "spin"), script("K-hog", "hog"), script("K-flood", "flood"),
                   script("K-fine", "fine")]
        res = run_cases(code_files=student(code), case_scripts=scripts, limits_id="L-2026.12.22-1",
                        run_meta=RunMeta(rid("cases")))
        self.assertEqual(res.status, "ok", res.infra_reason)
        got = {c.case_id: c.outcome for c in res.cases}
        self.assertEqual(got, {"K-spin": "case_timeout", "K-hog": "case_memory",
                               "K-flood": "case_output_limit", "K-fine": "completed"})
        print("\nCASES", json.dumps(got), [c.wall_ms for c in res.cases])

    # 受け入れ 6: infra_error
    def test_infra_error_on_missing_image(self):
        old = supervisor.IMAGE
        try:
            supervisor.IMAGE = "localhost/n1-does-not-exist:none"
            res = run_cases(code_files=student("x=1"), case_scripts=[script("K-x", "fine")],
                            limits_id="L-2026.12.22-1", run_meta=RunMeta(rid("infra")))
            self.assertEqual(res.status, "infra_error")
            self.assertTrue(res.infra_reason)
            self.assertEqual(res.cases, ())
        finally:
            supervisor.IMAGE = old

    def test_forged_nonce_is_malformed(self):
        # 学生コードが構造化チャネルを知らないまま stdout へ偽の結果を書いても無視される
        code = ("def fine(**k):\n    print('{\"case_id\":\"K-f\",\"request_nonce\":\"x\",\"result\":{\"outcome\":\"completed\",\"steps\":[]}}')\n    return 1\n")
        res = run_cases(code_files=student(code), case_scripts=[script("K-f", "fine")],
                        limits_id="L-2026.12.22-1", run_meta=RunMeta(rid("forge")))
        self.assertEqual(res.cases[0].outcome, "completed")
        self.assertEqual(res.cases[0].steps[0].value, 1)

    # 受け入れ 9
    def test_persistent_disk(self):
        d = supervisor.data_dir()
        os.makedirs(d, exist_ok=True)
        marker = os.path.join(d, "persist-probe-%s.txt" % STAMP)
        with open(marker, "w") as f:
            f.write("before-restart")
        synth("persist", "print('container ran')")   # container の起動・破棄を 1 回挟む
        self.assertTrue(os.path.exists(marker))
        self.assertEqual(open(marker).read(), "before-restart")


if __name__ == "__main__":
    unittest.main()
