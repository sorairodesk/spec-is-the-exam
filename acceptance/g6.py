"""G6：合成 C2 の DRAFT→FINAL を、学生と教授の2役で HTTP と podman から通す（L7）。

    python3 -B acceptance/g6.py --candidate <40桁> --mode trial --image-digest sha256:... --out /tmp/x/g6.json

行は 12。流れ（FLOW）、附表の8行（T1〜T8）、変更票（TICKET）、録画（RECORDING）、後片付け（CLEANUP）。
- 行の中の照合が1つでも外れれば FAIL。照合できていない観測が残れば「未評価」とし、何が残るかを書く。
- 期待する点は、設計書の附表と、このファイルに書いた配点と操作から計算する。製品の採点関数は呼ばない。
- 附表の数値例（P1 40・P2 60）は、公開前の配点変更で v2 の試験の上に再現する。点の内訳は PLAN に書いた。
- 学生コードは文字列として HTTP で渡すだけで、ホストでは import も実行もしない。
- DB は読み取り専用で開く。後続の M9 バッチだけは、/tmp に写した DB に対して関数で確かめる。
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from fractions import Fraction as F
from itertools import count
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
from common import FAIL, JST, PASS, UNEVALUATED, Checks, canonical_sha, frac  # noqa: E402

ROWS = {
    "G6-FLOW": "合成 C2 の一貫ループと EvidenceKey の結び付き",
    "G6-T1": "附表：版と再生",
    "G6-T2": "附表：出題と公平",
    "G6-T3": "附表：参照負例a（P2 契約不合格）",
    "G6-T4": "附表：参照負例b（AST 非対応）",
    "G6-T5": "附表：結合負例",
    "G6-T6": "附表：認可・保存",
    "G6-T7": "附表：安全",
    "G6-T8": "附表：主張",
    "G6-TICKET": "変更票（interfaces §9.10）",
    "G6-RECORDING": "操作画面の録画",
    "G6-CLEANUP": "自分のコンテナとサーバーの後片付け",
}
DEFAULT_POINTS = {"behavior": 20, "spec": 15, "written": 20, "change": 15, "quick_check": 10, "slides": 10, "oral": 10}
# 附表の例を割り切れる点で作るための配点。P1 = 10 + 14 + 16 = 40、P2 = 10 + 7 + 15 + 10 + 8 + 10 = 60。
EXAMPLE_POINTS = {"behavior": 20, "spec": 21, "written": 16, "change": 15, "quick_check": 10, "slides": 8, "oral": 10}
FULL, HALF, ZERO = F(1), F(1, 2), F(0)
C2_KEYS = {"change": ["R3", "A2"], "keep": ["A8", "A9"]}  # 設計 §2.2・教員台帳（K-2026.12.22-1 から同じ）

# 教授が付ける割合と、期待する機械の割合。割合に配点を掛けた和が期待点になる。
PLAN = {
    # 全部正解。予測だけ A1 を余分に選ぶ（5 × 2/3）。
    "base": {"points": None, "written": (FULL, FULL), "spec_revision": FULL, "turn": FULL, "craft": FULL,
             "delivery": FULL, "oral": (FULL, FULL), "q4b": 1, "over": ["A1"], "f2p": FULL,
             "code": "c2", "source": "student_revision", "reason": None},
    # P1 36 = 10+14+8+4。P2 27 = f2p 0 + p2p 5 + 予測10 + 変異8 + 工夫4。
    "nega": {"points": EXAMPLE_POINTS, "written": (FULL, HALF), "spec_revision": ZERO, "turn": ZERO, "craft": FULL,
             "delivery": ZERO, "oral": (ZERO, ZERO), "q4b": 0, "over": [], "f2p": ZERO,
             "code": "p1-no-shared", "source": "reference", "reason": "p2_contract_fail"},
    # P1 32 = 10+14+8+0。P2 48 = f2p 5 + p2p 5 + 予測10 + 変異8 + 仕様3.5 + 変更判断2.5 + 工夫4 + 口頭10。
    "negb": {"points": EXAMPLE_POINTS, "written": (FULL, ZERO), "spec_revision": HALF, "turn": HALF, "craft": FULL,
             "delivery": ZERO, "oral": (FULL, FULL), "q4b": 0, "over": [], "f2p": FULL,
             "code": "c2-unmatched", "source": "reference", "reason": "ast_unmatched"},
}
PLAN["base2"] = dict(PLAN["base"])


def expected_points(plan: dict) -> dict:
    """配点と割合から期待点を出す（設計 §6.2 と amendment の表。製品のコードは使わない）。"""
    p = plan["points"] or DEFAULT_POINTS
    n = len(plan["over"])
    change = F(len(C2_KEYS["change"]), len(C2_KEYS["change"]) + n)  # 5·|S∩K|/|S∪K|
    p1 = {"P1-CONTRACT": F(p["behavior"], 2), "P1-TRACE": F(p["spec"] * 2, 3),
          "P1-JUDGMENT": F(p["written"], 2) * sum(plan["written"])}
    p2 = {"P2-PREDICT": F(p["change"], 3) * (change + 1),
          "P2-REVISION": F(p["behavior"], 4) * (plan["f2p"] + 1) + F(p["spec"], 3) * plan["spec_revision"],
          "P2-MUTATION": F(p["quick_check"], 10) * (2 * (3 + 1 + plan["q4b"])),
          "P2-TURN-DECISION": F(p["change"], 3) * plan["turn"],
          "P2-PRESENTATION": F(p["slides"], 2) * (plan["craft"] + plan["delivery"]),
          "P2-ORAL": F(p["oral"], 2) * sum(plan["oral"])}
    a, b = sum(p1.values()), sum(p2.values())
    return {"slots": {**p1, **p2}, "p1": a, "p2": b, "total": a + b}


def ratio(v) -> str:
    return None if v is None else str(v)


def val(score):
    """応答の点を Fraction にする。未判定は None。"""
    return None if not isinstance(score, dict) or "num" not in score else F(score["num"], score["den"])


def pt(share: F, full: int = 5):
    """教授の入力。rubric の既定の満点の尺度で渡す。"""
    v = share * full
    return v.numerator if v.denominator == 1 else {"num": v.numerator, "den": v.denominator}


# ---------------------------------------------------------------- HTTP

class Client:
    """cookie は記録しない。"""

    _n = count(1)

    def __init__(self, port: int, log: list):
        self.port, self.log, self._cookie = port, log, None

    def twin(self) -> "Client":
        other = Client(self.port, self.log)
        other._cookie = self._cookie
        return other

    def req(self, method, path, body=None, *, rev=None, rid=None, form=None, raw=None, ctype=None, timeout=900):
        rid = rid or f"g6-{next(self._n)}-{uuid.uuid4().hex}"
        headers = {"X-Request-Id": rid}
        if self._cookie:
            headers["Cookie"] = f"n1_session={self._cookie}"
        data = None
        if form is not None:
            data, headers["Content-Type"] = urllib.parse.urlencode(form).encode(), "application/x-www-form-urlencoded"
        elif raw is not None:
            data, headers["Content-Type"] = raw, ctype
        elif body is not None:
            data, headers["Content-Type"] = json.dumps(body, ensure_ascii=False).encode(), "application/json"
        if rev is not None:
            headers["If-Match"] = f'"{rev}"'
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, headers=headers, method=method)
        t0 = time.monotonic()
        try:
            resp = urllib.request.urlopen(r, timeout=timeout)
        except urllib.error.HTTPError as e:
            resp = e
        text = resp.read()
        for k, v in resp.headers.items():
            if k.lower() == "set-cookie" and v.startswith("n1_session="):
                self._cookie = v.split(";", 1)[0].split("=", 1)[1] or None
        try:
            out = json.loads(text)
        except ValueError:
            out = text.decode("utf-8", "replace")
        entry = {"method": method, "path": path, "status": resp.status, "seconds": round(time.monotonic() - t0, 2)}
        if resp.status >= 400:
            entry["detail"] = common.cell(out, 300)
        self.log.append(entry)
        return resp.status, out

    def get(self, path, **kw):
        return self.req("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.req("POST", path, body, **kw)


class Stop(Exception):
    pass


class Server:
    def __init__(self, src: Path, data: Path, image: str, *, path_env: str | None = None):
        self.src, self.data, self.log = src, data, []
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        data.mkdir(parents=True)
        env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "N1_RUNNER_SOCKET")}
        env.update(PYTHONPATH=str(src / "src"), PYTHONDONTWRITEBYTECODE="1", N1_DATA_DIR=str(data / "runner"),
                   N1_WORKER_IMAGE=image)
        if path_env is not None:
            env["PATH"] = path_env
        self.out = open(data.parent / (data.name + "-server.log"), "wb")
        self.proc = subprocess.Popen(
            [sys.executable, "-B", "-m", "n1.api.serve", "--data", str(data), "--host", "127.0.0.1",
             "--port", str(self.port), "--runner", "podman"], cwd=str(data.parent), env=env, stdout=self.out,
            stderr=subprocess.STDOUT)
        for _ in range(180):
            if self.proc.poll() is not None:
                break
            try:
                if Client(self.port, []).get("/healthz", timeout=5)[0] == 200:
                    return
            except OSError:
                time.sleep(0.5)
        self.stop()
        raise Stop(f"サーバーが起動しない（ログ {self.out.name}）")

    def client(self) -> Client:
        return Client(self.port, self.log)

    def stop(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(20)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.out.close()

    def q(self, sql: str, *params) -> list[dict]:
        conn = sqlite3.connect(f"file:{self.data / 'n1.sqlite3'}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(sql, params)]
        finally:
            conn.close()

    def n(self, table: str, where: str = "1=1", *params) -> int:
        return self.q(f"SELECT COUNT(*) AS n FROM {table} WHERE {where}", *params)[0]["n"]


# ---------------------------------------------------------------- 合成の学生データ

TEST_EXTRA = '''
    def test_T_borrow_unknown(self):
        state = _state("B01")
        with self.assertRaises(UnknownCopy):
            lib.borrow(state, "B99", "U1", on=date(2026, 12, 1))

    def test_T_return_twice(self):
        state = _state("B01")
        record = lib.borrow(state, "B01", "U1", on=date(2026, 12, 1))
        lib.return_book(state, record.loan_id, on=record.due_on)
        with self.assertRaises(AlreadyReturned):
            lib.return_book(state, record.loan_id, on=record.due_on)

    def test_T_due_fixed(self):
        state = _state("B01")
        record = lib.borrow(state, "B01", "U1", on=date(2026, 12, 1))
        self.assertEqual(lib.due_date(state, record.loan_id), record.due_on)

'''


# 設計 §5.1 は、カードのテンプレートが使えなくても、共通テンプレートが採用できればそれで学生版の出題にする。
# 参照ペアになるのは候補が1つも通らないときだけなので、負例では共通テンプレートの位置も特定できない書き方にする。
# どれも動作は変えない（is_open は bool を返す）。
SHARED_REWRITES = (
    ("if state.register.is_open(copy_id):", "if state.register.is_open(copy_id) is True:"),
    ("key=lambda l: (l.copy_id, l.loan_id)", "key=lambda row: (row.copy_id, row.loan_id)"),
    ("if on < loan.borrowed_on:", "if loan.borrowed_on > on:"),
)
NEGATIVE_PREMISE = ("負例a・b の答案は、共通テンプレート（A1・A5・A7）の位置も特定できない書き方にした。カードのテンプレートだけが"
                    "通らない答案では、設計 §5.1 の候補の順により共通テンプレートの学生版の出題になり、参照ペアにならない")


def no_shared_match(code: str) -> str:
    for old, new in SHARED_REWRITES:
        if code.count(old) != 1:
            raise ValueError(f"参照実装に「{old}」がちょうど1か所ない")
        code = code.replace(old, new)
    return code


class Student:
    """教員台帳の9組をすべて満たす P1 の答案と、P2 の答案3種。"""

    def __init__(self, src: Path):
        mat = src / "materials"

        def rj(rel):
            return json.loads((mat / rel).read_text("utf-8"))

        spec = rj("fixtures/dev/spec-1.json")
        old = spec["acceptance_criteria"].pop()  # 元の A6 は「初期化の独立」なので A9 に移す
        assert old["id"] == "A6"

        def ac(i, r, text, op, io, tag, given, inp, exp):
            return {"id": i, "requirements": [r], "text": text, "form": "ears", "op": op, "io_ref": io,
                    "error_tag": tag, "given": given, "input": inp, "expected": exp}

        spec["acceptance_criteria"] += [
            ac("A6", "R1", "IF 未知の蔵書を指定する THE SYSTEM SHALL UnknownCopy を送出する", "borrow", "IO-borrow",
               "UnknownCopy", {"copies": ["B01"]}, {"copy": "B99"}, {"raises": "UnknownCopy"}),
            ac("A7", "R4", "IF 返却済みの貸出を返却する THE SYSTEM SHALL AlreadyReturned を送出する", "return_book",
               "IO-return", "AlreadyReturned", {"returned": True}, {"returned_on": "12-15"},
               {"raises": "AlreadyReturned"}),
            ac("A8", "R5", "WHEN 期限を照会する THE SYSTEM SHALL 貸出時に確定した期限を返す", "due_date", "IO-due",
               None, {"due": "12-15"}, {"loan": "L1"}, {"due": "12-15"}),
            {**old, "id": "A9"}]
        spec["trace"] = [
            {"requirement": r, "ac": a, "symbol": f"library_submission.{s}", "test_id": t} for r, a, s, t in (
                ("R1", "A1", "borrow", "T_borrow_dup"), ("R1", "A6", "borrow", "T_borrow_unknown"),
                ("R2", "A9", "init_library", "T_init_independent"), ("R3", "A2", "due_date", "T_due_new"),
                ("R3", "A4", "init_library", "T_init_negative"), ("R4", "A3", "return_book", "T_return_ontime"),
                ("R4", "A7", "return_book", "T_return_twice"), ("R5", "A5", "active_loans", "T_active_order"),
                ("R5", "A8", "due_date", "T_due_fixed"))]
        self.spec1 = spec
        self.spec2 = rj("fixtures/demo/spec-c2-p2.json")
        name, text = next(iter(rj("generation/replay/dev1-p1.json")["x_test_files"].items()))
        text = text.replace("import AlreadyLoaned, CopySpec, InvalidPeriod, LoanRecord",
                            "import AlreadyLoaned, AlreadyReturned, CopySpec, InvalidPeriod, LoanRecord, UnknownCopy")
        head, tail = text.split('\nif __name__ == "__main__":')
        self.tests1 = {name: head.rstrip() + "\n" + TEST_EXTRA + '\nif __name__ == "__main__":' + tail}
        self.tests2 = dict(rj("generation/replay/demo-c2-p2.json")["x_test_files"])
        p1 = (mat / "reference/p1/library_submission.py").read_text("utf-8")
        c2 = (mat / "reference/c2/library_submission.py").read_text("utf-8")
        assert c2.count("STANDARD_DAYS = 21") == 1
        self.code = {"p1": p1, "c2": c2, "p1-no-shared": no_shared_match(p1),
                     "c2-unmatched": no_shared_match(c2.replace("STANDARD_DAYS = 21", "STANDARD_DAYS = 3 * 7")),
                     "loop": "while True:\n    pass\n"}
        self.stack = (mat / "fixtures/dev/stack-rationale-1.txt").read_text("utf-8")
        self.decision = {"reason": "R3 の期限は貸出時に確定して保存する",
                         "rejected_alternative": "返却時に現在の規則で期限を再計算する案",
                         "cost": "既存の貸出の期限を後から直せない"}
        self.draft = {"schema": "n1.spec/v1", "fields": {"purpose": "図書館の貸出を管理する", "io": "",
                                                         "classes": "", "acceptance": "", "tradeoffs": ""}}

    def body(self, phase: str, code: str) -> dict:
        spec, tests = (self.spec1, self.tests1) if phase == "P1" else (self.spec2, self.tests2)
        return {"spec": spec, "code_files": {"library_submission.py": self.code[code]}, "test_files": tests}


TINY_PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
            b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\n"
            b"trailer<</Root 1 0 R>>\n%%EOF\n")


# ---------------------------------------------------------------- 1本の答案

class Drive:
    def __init__(self, server: Server, student: Student, name: str, points: dict | None):
        self.s, self.data, self.name, self.points = server, student, name, points
        self.stu = server.client()
        st, p = self.stu.get("/demo/login?role=student")
        if st != 200:
            raise Stop(f"{name}: login HTTP {st}")
        self.att = p["attempt_id"]
        self.prof = self.stu.twin()
        st, p = self.prof.get("/demo/switch?role=professor")
        if st != 200 or p.get("role") != "professor":
            raise Stop(f"{name}: 教授へ切り替えられない")
        self.states = []
        self.ev = self.view()["exam_version_id"]
        self.facts: dict = {"attempt_id": self.att, "exam_version_id": self.ev}

    def view(self) -> dict:
        st, p = self.stu.get(f"/attempts/{self.att}")
        if st != 200:
            raise Stop(f"{self.name}: attempt HTTP {st}")
        a = p["attempt"]
        if not self.states or self.states[-1] != a["state"]:
            self.states.append(a["state"])
        return a

    @property
    def rev(self) -> int:
        return self.view()["revision"]

    @property
    def state(self) -> str:
        return self.view()["state"]

    def do(self, who: Client, path: str, body=None, *, ok=(200, 201), rev="auto", **kw):
        st, p = who.post(path, body, rev=self.rev if rev == "auto" else rev, **kw)
        if st not in ok:
            raise Stop(f"{self.name}: POST {path} HTTP {st} {common.cell(p, 400)}")
        self.view()
        return p

    def a(self, tail: str) -> str:
        return f"/attempts/{self.att}/{tail}"

    def grade(self) -> dict:
        st, p = self.prof.get(self.a("grade"))
        if st != 200:
            raise Stop(f"{self.name}: grade HTTP {st}")
        return p

    def slots(self, part: str | None = None) -> dict:
        """枠ごとの点。part は成績の JSON と同じ小文字（p1・p2）。空どうしの比較で合格にしないよう、0件なら止める。"""
        out = {s["slot_id"]: val(s["value"]) for s in self.grade()["current"]["slots"] if part in (None, s["part"])}
        if not out:
            raise Stop(f"{self.name}: 成績に {part} の枠がない")
        return out

    # ---- 段階

    def set_points(self) -> None:
        st, p = self.prof.req("PUT", f"/exam-versions/{self.ev}/points", self.points, rev=0)
        if st not in (200, 201):
            raise Stop(f"{self.name}: 配点の保存 HTTP {st} {common.cell(p, 300)}")

    def author(self, spec=None) -> None:
        self.do(self.stu, self.a("draft"), self.data.draft)
        self.do(self.stu, self.a("spec"), {"spec": spec or self.data.spec1})
        self.do(self.stu, self.a("decisions"), self.data.decision)
        self.do(self.stu, self.a("written/stack_rationale"), {"body": self.data.stack})

    def freeze(self, phase: str, code: str, spec=None) -> dict:
        body = self.data.body(phase, code)
        if spec is not None:
            body["spec"] = spec
        rid = f"g6-freeze-{uuid.uuid4().hex}"
        rev = self.rev
        out = self.do(self.stu, self.a("freeze"), body, ok=(200, 202), rev=rev, rid=rid)
        self.last_freeze = (body, rev, rid)
        self.facts[f"{phase}_freeze"] = {k: out.get(k) for k in ("state", "contracts", "quiz", "snapshot_id")}
        return out

    def release(self) -> dict:
        return self.do(self.prof, f"/exam_versions/{self.ev}/change_release", {}, rev=0)

    def predict(self, change: list, keep: list) -> dict:
        body = {"change_set": change, "keep_set": keep, "reasons": {i: "台帳の対応から選んだ" for i in change + keep}}
        rev, rid = self.rev, f"g6-pred-{uuid.uuid4().hex}"
        out = self.do(self.stu, self.a("prediction"), body, rev=rev, rid=rid)
        self.last_prediction = (body, rev, rid)
        return out

    def slides(self) -> None:
        b = "g6boundary"
        raw = (f'--{b}\r\nContent-Disposition: form-data; name="slides"; filename="slides.pdf"\r\n'
               f"Content-Type: application/pdf\r\n\r\n").encode() + TINY_PDF + f"\r\n--{b}--\r\n".encode()
        self.do(self.stu, self.a("slides"), raw=raw, ctype=f"multipart/form-data; boundary={b}")

    def answer(self) -> list[dict]:
        st, p = self.prof.get(self.a("quizzes"))
        if st != 200 or not p.get("quizzes"):
            raise Stop(f"{self.name}: 教授の quizzes HTTP {st}")
        out = []
        for q in p["quizzes"]:
            k = q["answer_key"]
            q3 = k["q3"]
            out.append({"quiz_id": q["quiz_id"], "q1": k["q1"], "q2": k["q2"] if isinstance(k["q2"], list) else [k["q2"]],
                        "q3": q3[0] if isinstance(q3, list) else q3, "q4": "期限の計算に使う日数が変わるため。"})
        self.do(self.stu, self.a("quiz_answers"), {"answers": out})
        return p["quizzes"]

    def oral_body(self, qid: str, share: F) -> dict:
        st, o = self.prof.get(self.a("orals"))
        if st != 200:
            raise Stop(f"{self.name}: orals HTTP {st}")
        t = o["target"]
        self.oral_card = o
        return {"question_id": qid, "clause_id": o["clause_id"], "question_variant_id": o["variants"][qid][0]["id"],
                "target_spec_sha": t["spec_sha"], "target_code_sha": t["code_sha"],
                "target_student_test_sha": t["student_test_sha"], "parts": {"score": pt(share)}, "memo": "検収",
                "mode": "in_person"}

    def batch(self, *, wait: bool = True) -> tuple[int, dict]:
        if wait:
            time.sleep(2.5)
        cutoff = (dt.datetime.now(JST) - dt.timedelta(seconds=1)).replace(microsecond=0).isoformat()
        time.sleep(1.1)
        self.view()
        return self.prof.post(f"/exam_versions/{self.ev}/m9/batches", {"cutoff_jst": cutoff}, rev=0)


# ---------------------------------------------------------------- 検収の本体

class Book:
    """行ごとの照合と、照合できていない観測。"""

    def __init__(self):
        self.c = {r: Checks() for r in ROWS}
        self.open: dict[str, list[str]] = {r: [] for r in ROWS}

    def denied(self, row: str, label: str, got: int, allowed: tuple) -> None:
        self.c[row].true(f"{label}（HTTP {'/'.join(map(str, allowed))} を期待）", got in allowed, f"HTTP {got}")

    def finish(self, res: common.Result) -> None:
        for r, title in ROWS.items():
            c = self.c[r]
            status = c.status()
            if status != FAIL and self.open[r]:
                status = UNEVALUATED
            note = "、".join(i["check"] for i in c.failed) if status == FAIL else "／".join(self.open[r])
            res.row(r, status, title=title, note=note, checks_total=len(c.items), checks_failed=len(c.failed),
                    unevaluated=self.open[r], failed=c.failed, checks=c.items)


def frozen_facts(d: Drive) -> dict:
    s = d.s
    snaps = {r["phase"]: r for r in s.q("SELECT * FROM snapshots WHERE attempt_id=?", d.att)}
    rel = s.q("SELECT * FROM change_releases WHERE exam_version_id=?", d.ev)
    ev = s.q("SELECT course_id, manifest_sha256 FROM exam_versions WHERE exam_version_id=?", d.ev)[0]
    key = {"course_id": ev["course_id"], "exam_version_id": d.ev, "manifest_sha": ev["manifest_sha256"],
           "attempt_id": d.att, "p1_snapshot_id": snaps["P1"]["snapshot_id"],
           "p2_snapshot_id": snaps["P2"]["snapshot_id"], "change_release_id": rel[0]["change_release_id"]}
    return {"snaps": snaps, "releases": rel, "key": key,
            "runs": s.q("SELECT run_id, snapshot_id, exam_version_id, purpose, status, image_digest FROM runs"
                        " WHERE attempt_id=? ORDER BY rowid", d.att),
            "orals": s.q("SELECT * FROM orals WHERE json_extract(evidence_key_json,'$.attempt_id')=?", d.att),
            "grades": s.q("SELECT * FROM grades WHERE attempt_id=? ORDER BY rowid", d.att)}


def linkage(c: Checks, d: Drive, image: str) -> None:
    """同じ EvidenceKey でゲート・実行・口頭・成績が結び付くこと。DB の行を直接読む。"""
    f = frozen_facts(d)
    n, snaps, key = d.name, f["snaps"], f["key"]
    c.eq(f"{n}: P2 の親は同じ答案の P1", snaps["P1"]["snapshot_id"], snaps["P2"]["parent_snapshot_id"])
    c.eq(f"{n}: P1 の仕様の SHA は出した仕様の正規 JSON", canonical_sha(d.data.spec1), snaps["P1"]["spec_sha"])
    c.eq(f"{n}: P2 の仕様の SHA は出した仕様の正規 JSON", canonical_sha(d.data.spec2), snaps["P2"]["spec_sha"])
    gates = d.s.q("SELECT snapshot_id FROM gate_runs WHERE attempt_id=?", d.att)
    c.true(f"{n}: ゲートの記録が P1 の凍結版に付く", snaps["P1"]["snapshot_id"] in {g["snapshot_id"] for g in gates})
    want = {"p1_contract": "P1", "p2_contract": "P2", "f2p": "P2", "p2p": "P2"}
    for purpose, phase in want.items():
        rows = [r for r in f["runs"] if r["purpose"] == purpose and r["status"] == "ok"]
        c.true(f"{n}: {purpose} の Run が {phase} の凍結版・固定イメージで ok",
               rows and all(r["snapshot_id"] == snaps[phase]["snapshot_id"] and r["exam_version_id"] == d.ev
                            and r["image_digest"] == image for r in rows), rows or "なし")
    c.eq(f"{n}: 口頭は q1・q2 の2件", ["q1", "q2"], sorted(o["question_id"] for o in f["orals"]))
    for o in f["orals"]:
        c.eq(f"{n}: 口頭 {o['question_id']} の EvidenceKey", key, json.loads(o["evidence_key_json"]))
        c.eq(f"{n}: 口頭 {o['question_id']} の対象 SHA", [snaps["P2"][k] for k in ("spec_sha", "code_sha", "student_test_sha")],
             [o[k] for k in ("target_spec_sha", "target_code_sha", "target_student_test_sha")])
        c.eq(f"{n}: 口頭 {o['question_id']} の条項と質問版",
             [d.oral_card["clause_id"], d.oral_card["variants"][o["question_id"]][0]["id"]],
             [o["clause_id"], o["question_variant_id"]])
    runs = {r["run_id"]: r for r in f["runs"]}
    c.true(f"{n}: READY の成績の行がある", any(g["state"] == "ready" for g in f["grades"]), [g["state"] for g in f["grades"]])
    for g in f["grades"]:
        c.eq(f"{n}: 成績（{g['state']}）の EvidenceKey", key, json.loads(g["evidence_key_json"]))
        if g["state"] == "scoring":  # 教授の枠の入力だけを残す行。点も Run もまだ持たない
            continue
        ids = json.loads(g["components_json"]).get("run_ids") or {}
        c.eq(f"{n}: 成績（{g['state']}）が指す P1・F2P・P2P の Run の凍結版",
             [snaps["P1"]["snapshot_id"], snaps["P2"]["snapshot_id"], snaps["P2"]["snapshot_id"]],
             [runs.get(ids.get(x), {}).get("snapshot_id") for x in ("p1", "f2p", "p2p")])
        same = ids.get("f2p") if ids.get("f2p") == ids.get("p2p") else None
        c.eq(f"{n}: 成績（{g['state']}）の Run の列", [ids.get("p1"), same], [g["p1_run_id"], g["p2_run_id"]])


def check_points(c: Checks, d: Drive, plan: dict, components: dict) -> None:
    want = expected_points(plan)
    got = {s["slot_id"]: val(s["value"]) for s in components["slots"]}
    for slot, v in want["slots"].items():
        c.eq(f"{d.name}: {slot}", ratio(v), ratio(got.get(slot)))
    for k in ("p1", "p2", "total"):
        c.eq(f"{d.name}: {k}", ratio(want[k]), ratio(val(components[k])))


def m8_of(d: Drive) -> dict:
    r = d.s.q("SELECT * FROM m8_results WHERE attempt_id=? ORDER BY rowid DESC LIMIT 1", d.att)
    if not r:
        return {}
    gap, delta = json.loads(r[0]["format_gap_json"]), json.loads(r[0]["delta_json"])
    return {"gap": val(gap.get("value")), "gap_status": gap.get("status"), "format_rate": val(gap.get("format_rate")),
            "mutation_rate": val(gap.get("mutation_rate")), "delta": val(delta.get("value")),
            "delta_status": delta.get("status"), "source": r[0]["source"], "reason": r[0]["fallback_reason"],
            "raw": {"format_gap": gap, "delta": delta}}


def grade_drive(b: Book, d: Drive, plan: dict, *, probe: bool) -> None:
    """口頭から成績の枠まで。probe のときは、途中の拒否も確かめる。"""
    for item, share in zip(("stack_rationale", "design_intent"), plan["written"]):
        d.do(d.prof, d.a(f"written/{item}/decision"), {"choice": {FULL: "right", HALF: "partly", ZERO: "wrong"}[share]})
    p1_before = d.slots("p1")
    if probe:
        cur = d.grade()["current"]
        waiting = {s["slot_id"]: s["value"] for s in cur["slots"] if s["slot_id"] in ("P2-ORAL", "P2-TURN-DECISION")}
        b.c["G6-T2"].true("未採点の枠は未判定のままで、0 にしない",
                          len(waiting) == 2 and all(v.get("pending") and "num" not in v for v in waiting.values()), waiting)
        b.c["G6-T2"].true("未採点があれば総点も未判定", val(cur["total"]) is None, cur["total"])
        reject_orals(b, d)
    d.do(d.prof, d.a("orals"), d.oral_body("q1", plan["oral"][0]))
    if probe:
        rev = d.rev
        st, _ = d.prof.post(d.a("ready"), rev=rev)
        b.denied("G6-T5", "口頭 q2 が欠けたまま READY にする", st, (409,))
        st, _ = d.prof.post(d.a("finalize"), rev=rev)
        b.denied("G6-T5", "口頭 q2 が欠けたまま FINAL にする", st, (409,))
        b.c["G6-T5"].eq("口頭が欠けた答案の状態", "ORAL_PENDING", d.state)
    d.do(d.prof, d.a("orals"), d.oral_body("q2", plan["oral"][1]))
    for q in d.quizzes:
        d.do(d.prof, f"/quizzes/{q['quiz_id']}/q4", {"q4_a": 1, "q4_b": plan["q4b"]})
    d.do(d.prof, d.a("presentation"), {"craft": pt(plan["craft"]), "delivery": pt(plan["delivery"])})
    d.do(d.prof, d.a("grade/professor_inputs"),
         {"p2_revision.spec_revision": pt(plan["spec_revision"]), "p2_turn_decision": pt(plan["turn"])})
    if probe:
        b.c["G6-T2"].eq("P2 と口頭を採点しても P1 の点は変わらない", {k: ratio(v) for k, v in p1_before.items()},
                        {k: ratio(v) for k, v in d.slots("p1").items()})


def reject_orals(b: Book, d: Drive) -> None:
    good = d.oral_body("q1", FULL)
    before = d.s.n("orals")
    other = "0" * 64
    for name in ("target_spec_sha", "target_code_sha", "target_student_test_sha"):
        st, _ = d.prof.post(d.a("orals"), {**good, name: other}, rev=d.rev)
        b.denied("G6-T5", f"口頭の {name} が P2 と違う", st, (409, 422))
    st, _ = d.prof.post(d.a("orals"), {**good, "target_spec_sha": canonical_sha(d.data.spec1)}, rev=d.rev)
    b.denied("G6-T5", "口頭の対象に P1 の仕様を指す", st, (409, 422))
    st, _ = d.prof.post(d.a("orals"), {**good, "clause_id": "C1-CLAUSE-OTHER"}, rev=d.rev)
    b.denied("G6-T5", "口頭の条項が違う", st, (409, 422))
    q2_id = d.oral_card["variants"]["q2"][0]["id"]
    st, _ = d.prof.post(d.a("orals"), {**good, "question_variant_id": q2_id}, rev=d.rev)
    b.denied("G6-T5", "口頭の質問版が別の問いのもの", st, (409, 422))
    b.c["G6-T5"].eq("拒否した口頭は1件も残らない", before, d.s.n("orals"))


def run_until_oral(b: Book, d: Drive, plan: dict, *, probe: bool) -> None:
    """DRAFT から ORAL_PENDING まで。"""
    t6 = b.c["G6-T6"]
    if d.points:
        d.set_points()
    if probe:
        st, _ = d.stu.post(d.a("generate"), {"spec": d.data.spec1}, rev=d.rev)
        b.denied("G6-T6", "初稿の前に生成する", st, (403, 409))
        st, _ = d.stu.get(d.a("change"))
        b.denied("G6-T6", "公開前の変更カードを学生が読む", st, (403, 404, 409))
        st, _ = d.stu.get(f"/exam_versions/{d.ev}/change_release")
        b.denied("G6-T6", "公開の口を学生が読む", st, (403, 404))
        st, _ = d.stu.post(f"/exam_versions/{d.ev}/change_release", {}, rev=0)
        b.denied("G6-T6", "学生が変更を公開する", st, (403,))
        t6.eq("拒否した生成は保存されない", 0, d.s.n("generation_artifacts", "attempt_id=?", d.att))
    d.author()
    if probe:
        st, g = d.stu.post(d.a("generate"), {"spec": json.loads((d.s.src / "materials/fixtures/dev/spec-1.json").read_text("utf-8"))},
                           rev=d.rev)
        art = d.s.q("SELECT is_replay FROM generation_artifacts WHERE attempt_id=?", d.att)
        b.c["G6-FLOW"].true("P1 の生成は保存済みの生成物の再生と区別して返る",
                            st in (200, 201) and g.get("is_replay") is True and art and art[-1]["is_replay"] == 1,
                            {"http": st, "is_replay": g.get("is_replay") if isinstance(g, dict) else None, "db": art})
        st, page = d.stu.get(f"/ui/attempts/{d.att}")
        b.c["G6-FLOW"].true("学生の画面が開く", st == 200, f"HTTP {st}")
    out = d.freeze("P1", "p1")
    b.c["G6-FLOW"].eq(f"{d.name}: P1 凍結のあとの状態", "FROZEN", out.get("state"))
    if probe:
        resend(t6, d, "P1 凍結", d.a("freeze"), *d.last_freeze)
        st, m = d.stu.get(d.a("matrix?phase=P1"))
        t6.true("行列を開ける", st == 200, f"HTTP {st}")
        st, src = d.stu.get(d.a("matrix/source?phase=P1&path=code/library_submission.py"))
        text = src if isinstance(src, str) else json.dumps(src, ensure_ascii=False)
        t6.true("要件の根拠から P1 の凍結版のコードを開ける", st == 200 and "STANDARD_DAYS = 14" in text, f"HTTP {st}")
    d.release()
    if probe:
        d.prof.post(f"/exam_versions/{d.ev}/change_release", {}, rev=0)
        t6.eq("公開を送り直しても1件", 1, d.s.n("change_releases", "exam_version_id=?", d.ev))
        b.c["G6-FLOW"].eq("公開のあとの状態", "CHANGE_OPEN", d.state)
    st, ch = d.stu.get(d.a("change"))
    if st != 200:
        raise Stop(f"{d.name}: 変更カード HTTP {st}")
    d.card = ch["card"]
    if probe:
        st, ch2 = d.stu.get(d.a("change"))
        t6.eq("カードを開き直しても最初の閲覧時刻は同じ", ch["first_viewed_at_utc"], ch2["first_viewed_at_utc"])
        t6.eq("カードの閲覧の記録は1件", 1, d.s.n("change_views", "attempt_id=?", d.att))
        before = d.s.n("generation_artifacts", "attempt_id=?", d.att)
        st, _ = d.stu.post(d.a("generate"), {"spec": d.data.spec2}, rev=d.rev)
        b.denied("G6-T6", "予測を固定する前に生成する", st, (403, 409))
        t6.eq("予測の前に拒否した生成は保存されない", before, d.s.n("generation_artifacts", "attempt_id=?", d.att))
        st, _ = d.stu.post(d.a("freeze"), d.data.body("P2", "c2"), rev=d.rev)
        b.denied("G6-FLOW", "予測を飛ばして P2 を凍結する", st, (409,))
        d.early_ticket, _ = d.stu.post(d.a("change-ticket"), GOOD_TICKET, rev=d.rev)
    d.predict(C2_KEYS["change"] + plan["over"], C2_KEYS["keep"])
    if probe:
        resend(t6, d, "影響予測", d.a("prediction"), *d.last_prediction)
        t6.eq("予測の記録は1件", 1, d.s.n("predictions", "attempt_id=?", d.att))
    b.c["G6-FLOW"].eq(f"{d.name}: 予測のあとの状態", "REVISING", d.state)
    ticket(b, d, probe=probe)
    d.slides()
    out = d.freeze("P2", plan["code"])
    for _ in range(2):
        if out.get("state") == "PREDICTING":
            break
        out = d.freeze("P2", plan["code"])
    b.c["G6-FLOW"].eq(f"{d.name}: P2 凍結と出題のあとの状態", "PREDICTING", out.get("state"))
    if probe:
        resend(t6, d, "P2 凍結", d.a("freeze"), *d.last_freeze)
        st, q = d.stu.get(d.a("quizzes"))
        b.c["G6-FLOW"].true("学生の出題の表示に正解がない", st == 200 and "answer_key" not in json.dumps(q), f"HTTP {st}")
        st, _ = d.prof.post(d.a("orals"), {}, rev=d.rev)
        b.denied("G6-FLOW", "回答を飛ばして口頭を記録する", st, (409, 422))
    d.quizzes = d.answer()
    b.c["G6-FLOW"].eq(f"{d.name}: 回答のあとの状態", "ORAL_PENDING", d.state)


def resend(c: Checks, d: Drive, label: str, path: str, body, rev: int, rid: str) -> None:
    """同じ X-Request-Id で送り直しても、版・記録・締切が変わらないこと。"""
    tables = ("snapshots", "runs", "predictions", "quizzes", "change_views", "change_releases")

    def shot():
        a = d.view()
        dl = d.s.q("SELECT deadline_utc FROM attempts WHERE attempt_id=?", d.att)[0]["deadline_utc"]
        return {"state": a["state"], "revision": a["revision"], "deadline": dl, **{t: d.s.n(t) for t in tables}}

    before = shot()
    st, _ = d.stu.post(path, body, rev=rev, rid=rid)
    c.true(f"{label}の再送は 200 台", 200 <= st < 300, f"HTTP {st}")
    c.eq(f"{label}の再送で状態・締切・記録の数が変わらない", before, shot())


GOOD_TICKET = {
    "variant": "標準の貸出期間を21日にする", "invariant": "改訂前に確定した貸出の期限は変えない（検収）",
    "affected": ["R3", "A2"],
    "options": [{"title": "標準日数の定数を1か所で変える", "cost": "新旧の貸出で期限の長さが分かれる"},
                {"title": "照会のたびに期限を計算し直す", "cost": "確定した期限が後から動く"},
                {"title": "貸出ごとに日数を引数で渡す", "cost": "公開 API が変わる"}],
    "recommendation": 1, "reason": "R3 の標準日数だけを変え、確定した期限は残すため（検収）",
    "cost": "新旧の貸出で期限の長さが分かれることを受け入れる"}


def card_options(d: Drive):
    """学生に見えている対応案。見えなければ None。"""
    st, p = d.stu.get(d.a("change"))
    return (p.get("card") or {}).get("options") if st == 200 and isinstance(p, dict) else None


def ticket(b: Book, d: Drive, *, probe: bool) -> None:
    """変更票（§9.10）を P2 の凍結の前に出す。口がない候補では「未評価」とし、これまでの decisions で先へ進む。"""
    path, c = d.a("change-ticket"), b.c["G6-TICKET"]
    st, p = d.stu.post(path, {}, rev=d.rev)
    if st in (404, 405):
        note = f"候補に POST /attempts/{{id}}/change-ticket の口がない（HTTP {st}）"
        if note not in b.open["G6-TICKET"]:
            b.open["G6-TICKET"].append(note)
        d.do(d.stu, d.a("decisions"), {**d.data.decision, "reason": "R3 の標準日数を変え、既存の貸出の期限は変えない"})
        return
    d.has_ticket = True
    rows = lambda: [d.s.n("change_tickets", "attempt_id=?", d.att),  # noqa: E731
                    d.s.n("decisions", "attempt_id=? AND phase='P2'", d.att)]
    if probe:
        b.denied("G6-TICKET", "空の変更票", st, (422,))
        b.denied("G6-TICKET", "REVISING の前（変更カードの公開後）に変更票を出す", d.early_ticket, (409,))
        # 422 の確認は、正しい変更票を確定する前に行う。確定のあとは 409 になる
        opts = GOOD_TICKET["options"]
        bad = [("対応案が2件", {"options": opts[:2]}), ("対応案が4件", {"options": [*opts, {"title": "案4", "cost": "代償4"}]}),
               ("対応案の代償が空", {"options": [*opts[:2], {"title": opts[2]["title"], "cost": ""}]}),
               ("理由に R の ID がない", {"reason": "標準日数を変えるため"}), ("affected に台帳にない ID", {"affected": ["R3", "R99"]}),
               ("affected が空", {"affected": []})]
        bad += [(f"{k} が{n}", {k: v}) for k in ("variant", "invariant", "cost") for n, v in (("空欄", " "), ("「なし」", "なし"))]
        for label, change in bad:
            st, _ = d.stu.post(path, {**GOOD_TICKET, **change}, rev=d.rev)
            b.denied("G6-TICKET", label, st, (422,))
        st, _ = d.prof.post(path, GOOD_TICKET, rev=d.rev)
        b.denied("G6-TICKET", "教授が学生の変更票を書く", st, (403,))
        c.eq("拒否した変更票は残らない（変更票・P2 の判断）", [0, 0], rows())
        c.true("変更票の前は、対応案が学生に見えない", not card_options(d), card_options(d))
        before = [d.s.n("snapshots"), d.s.n("runs"), d.state]
        st, _ = d.stu.post(d.a("freeze"), d.data.body("P2", "c2"), rev=d.rev)
        b.denied("G6-TICKET", "変更票なしで P2 を凍結する", st, (409,))
        c.eq("変更票なしの凍結で、版・Run・状態が変わらない", before, [d.s.n("snapshots"), d.s.n("runs"), d.state])
    rev, rid = d.rev, f"g6-ticket-{uuid.uuid4().hex}"
    st, p = d.stu.post(path, GOOD_TICKET, rev=rev, rid=rid)
    c.true(f"{d.name}: 変更票を確定できる", st in (200, 201), f"HTTP {st} {common.cell(p, 200)}")
    if st not in (200, 201):
        raise Stop(f"{d.name}: 変更票 HTTP {st} {common.cell(p, 300)}")
    if not probe:
        return
    st, _ = d.stu.post(path, GOOD_TICKET, rev=rev, rid=rid)
    c.true("同じ要求の再送は 200 台", 200 <= st < 300, f"HTTP {st}")
    st, _ = d.stu.post(path, {**GOOD_TICKET, "variant": "別の変更点にする"}, rev=d.rev)
    b.denied("G6-TICKET", "確定のあとに別の内容を出す", st, (409,))
    c.eq("変更票と P2 の判断は1件ずつ", [1, 1], rows())
    st, p = d.stu.get(path)
    text = json.dumps(p, ensure_ascii=False)
    c.true("本人が変更票を読める", st == 200 and GOOD_TICKET["invariant"] in text and GOOD_TICKET["reason"] in text, f"HTTP {st}")
    row = d.s.q("SELECT * FROM change_tickets WHERE attempt_id=?", d.att)[0]
    p1 = d.s.q("SELECT * FROM snapshots WHERE attempt_id=? AND phase='P1'", d.att)[0]
    rel = d.s.q("SELECT change_release_id FROM change_releases WHERE exam_version_id=?", d.ev)[0]["change_release_id"]
    c.eq("変更票が公開した変更を指す", rel, row["change_release_id"])
    c.true("変更票の parent_p1_sha が P1 の凍結版を指す",
           row["parent_p1_sha"] and row["parent_p1_sha"] in (p1["git_ref"], p1["spec_sha"], p1["code_sha"]), row["parent_p1_sha"])
    dec = d.s.q("SELECT * FROM decisions WHERE attempt_id=? AND phase='P2'", d.att)[0]
    c.eq("P2 の判断の理由と代償は変更票の値", [GOOD_TICKET["reason"], GOOD_TICKET["cost"]], [dec["reason"], dec["cost"]])
    c.eq("P2 の判断の却下案は、選ばなかった2案の題", [False, True, True],
         [o["title"] in (dec["rejected_alternative"] or "") for o in GOOD_TICKET["options"]])
    seen = card_options(d) or []
    c.true("変更票のあとは、対応案3件（題・代償・推奨）が学生に見える",
           len(seen) == 3 and all({"title", "cost", "recommended"} <= set(o) for o in seen), seen)


def ticket_views(b: Book, base: Drive, other: Drive) -> None:
    """変更票を読める人と、教授の画面・トレーサビリティへの表示。"""
    if not getattr(base, "has_ticket", False):
        return
    c, path = b.c["G6-TICKET"], base.a("change-ticket")
    for who, label in ((other.stu, "別の学生"), (other.prof, "別の授業の教授")):
        st, _ = who.get(path)
        b.denied("G6-TICKET", f"{label}が変更票を読む", st, (403,))
    st, _ = other.stu.post(path, GOOD_TICKET, rev=0)
    b.denied("G6-TICKET", "別の学生が変更票を書く", st, (403,))
    st, _ = base.stu.post(path, {**GOOD_TICKET, "variant": "凍結のあとの変更点"}, rev=base.rev)
    b.denied("G6-TICKET", "P2 の凍結のあとに変更票を出す", st, (409,))
    for who, label, p, want in ((base.prof, "教授が変更票を読める", path, "invariant"),
                                (base.prof, "教授の1人分の画面に変更票が出る", f"/ui/roster/{base.att}", "invariant"),
                                (base.stu, "traceability.md に P2 の判断が出る", base.a("traceability.md"), "reason")):
        st, page = who.get(p)
        text = page if isinstance(page, str) else json.dumps(page, ensure_ascii=False)
        c.true(label, st == 200 and GOOD_TICKET[want] in text, f"HTTP {st}")


def finish_drive(b: Book, d: Drive) -> dict:
    d.do(d.prof, d.a("ready"))
    b.c["G6-FLOW"].eq(f"{d.name}: READY", "READY", d.state)
    st, batch = d.batch()
    if st not in (200, 201):
        raise Stop(f"{d.name}: M9 バッチ HTTP {st} {common.cell(batch, 300)}")
    st, cls = d.prof.get(d.a("m9"))
    st2, again = d.prof.get(f"/m9/batches/{batch['batch_id']}")
    b.c["G6-FLOW"].true(f"{d.name}: M9 の抽選を再現できる", st2 == 200 and again.get("reproduced") is True,
                        again.get("reproduced") if isinstance(again, dict) else again)
    d.do(d.prof, d.a("finalize"))
    b.c["G6-FLOW"].eq(f"{d.name}: FINAL", "FINAL", d.state)
    g = d.grade()
    d.facts.update(m9=cls, final={k: g["final"]["components"][k] for k in ("p1", "p2", "total")}
                   if "components" in g["final"] else g["final"], states=d.states)
    d.m9 = cls
    return g["final"].get("components", g["final"])


def m9_category(d: Drive):
    r = d.s.q("SELECT category FROM m9_classifications WHERE attempt_id=?", d.att)
    return [x["category"] for x in r]


# ---- 附表の行

def table_negative(b: Book, row: str, d: Drive, plan: dict, comp: dict, want: dict) -> None:
    c = b.c[row]
    check_points(c, d, plan, comp)
    e = expected_points(plan)
    c.eq("附表の P1 と P2（計画した点）", [want["p1"], want["p2"]], [int(e["p1"]), int(e["p2"])])
    m = m8_of(d)
    d.facts["m8"] = {k: ratio(v) if isinstance(v, F) else v for k, v in m.items() if k != "raw"}
    c.eq("形式率", "1", ratio(m.get("format_rate")))
    c.eq("変異の割合 8/10", "4/5", ratio(m.get("mutation_rate")))
    c.eq("M8①（ポイント）", want["gap"], ratio(m.get("gap")))
    c.eq("M8②（ポイント）", want["delta"], ratio(m.get("delta")))
    qs = d.s.q("SELECT source, fallback_reason FROM quizzes WHERE attempt_id=?", d.att)
    c.eq("2問とも参照ペアと理由", [["reference", plan["reason"]]] * 2, [[q["source"], q["fallback_reason"]] for q in qs])
    c.eq("M8 の出所と理由", ["reference", plan["reason"]], [m.get("source"), m.get("reason")])
    c.eq("M9 の区分", [want["m9"]], m9_category(d))
    st, review = d.prof.get(d.a("review"))
    api = (review.get("m8") or {}) if isinstance(review, dict) else {}
    c.eq("review の API の M8（①・②・出所・理由）", [want["gap"], want["delta"], "reference", plan["reason"]],
         [*(ratio(val((api.get(k) or {}).get("value"))) for k in M8_LABELS), api.get("source"), api.get("fallback_reason")])
    st, page = d.prof.get(f"/ui/roster/{d.att}")
    rows = m8_rows(page)
    d.facts["ui:m8"] = {"http": st, "rows": rows}
    for metric, label in M8_LABELS.items():
        shown = ((api.get(metric) or {}).get("value") or {}).get("display")
        cell = rows.get(label, "")
        c.true(f"教授の1人分の画面で {label} に値と [reference] が並ぶ",
               st == 200 and shown is not None and f"<strong>{shown}</strong>" in cell and "[reference]" in cell, cell or "行がない")
    c.true("教授の1人分の画面の M8 の表に理由が出る", any(plan["reason"] in v for v in rows.values()), rows)
    c.true("理由が両指標のそれぞれの行に出る（設計 §6.2・附表「[reference]と理由が両指標に出て」）",
           all(plan["reason"] in rows.get(label, "") for label in M8_LABELS.values()),
           {k: v for k, v in rows.items() if k in M8_LABELS.values() or plan["reason"] in v})
    p2 = d.s.q("SELECT spec_sha, code_sha, student_test_sha FROM snapshots WHERE attempt_id=? AND phase='P2'", d.att)[0]
    orig = d.s.q("SELECT r.result_json FROM quizzes q JOIN runs r ON r.run_id=q.original_run_id WHERE q.attempt_id=?", d.att)
    shas = [*p2.values(), *(v for r in orig for v in json.loads(r["result_json"])["code_sha256"].values())]
    c.true("学生の P2 の SHA と問題の元版の SHA が M8 の表に出る",
           len(shas) > 3 and all(any(s in v for v in rows.values()) for s in shas), {"shas": sorted(set(shas))})
    st, page = d.stu.get(f"/ui/attempts/{d.att}")
    c.true("学生の画面に M8 を出さない", st == 200 and not m8_rows(page) and "m8-" not in str(page), f"HTTP {st}")


M8_LABELS = {"format_gap": "Format vs. prediction gap", "delta": "Part change"}  # 画面の行の見出し（strings_m8.py）


def m8_rows(page) -> dict:
    """教授の1人分の画面の M8 の表を {見出し: 中身の HTML} にする。表がなければ空。"""
    m = re.search(r'<table class="m8-table">(.*?)</table>', str(page), re.S)
    return dict(re.findall(r"<tr><th>(.*?)</th><td>(.*?)</td></tr>", m[1], re.S)) if m else {}


def m8_summary_rows(page) -> dict:
    """教授の一覧の参考集計を {(source, 指標): (n, 中央値の表示)} にする。行が重なれば止める。"""
    out: dict = {}
    for tag in re.findall(r'<tr class="m8-row"[^>]*>', str(page)):
        a = dict(re.findall(r'data-([a-z]+)="([^"]*)"', tag))
        key = (a.get("source"), a.get("metric"))
        if key in out:
            raise Stop(f"参考集計の行が重なる: {key}")
        out[key] = (a.get("n"), a.get("median"))
    return out


def m8_summary(c: Checks, d: Drive) -> None:
    """source 別の有効母数と中央値（§9.12）。どの試験も答案は1件なので、期待値はその答案の M8 の値になる。"""
    e = expected_points(PLAN[d.name])
    gap = 100 * (1 - e["slots"]["P2-MUTATION"] / (PLAN[d.name]["points"] or DEFAULT_POINTS)["quick_check"])
    values = {"format_gap": gap, "delta": 100 * (e["p2"] / 60 - e["p1"] / 40)}
    path = f"/exam-versions/{d.ev}/m8-summary"
    st, got = d.prof.get(path)
    c.eq(f"{d.name}: 参考集計の HTTP", 200, st)
    if st != 200:
        return
    st, page = d.prof.get("/ui/roster")
    shown = m8_summary_rows(page)
    c.eq(f"{d.name}: 教授の一覧の参考集計は source×指標の4行だけ", 4, len(shown))
    for source in ("student_revision", "reference"):
        for metric, v in values.items():
            want = [1, ratio(v)] if source == PLAN[d.name]["source"] else [0, None]
            s = got["sources"][source][metric]
            c.eq(f"{d.name}: {source} の {metric}（n・中央値）", want, [s["n"], ratio(val(s["median"]))])
            c.eq(f"{d.name}: 画面の {source} の {metric}（n・中央値の表示）",
                 (str(want[0]), s["median"]["display"] if s["median"] else "—"), shown.get((source, metric)))
    st, _ = d.stu.get(path)
    c.eq(f"{d.name}: 学生は参考集計を読めない", 403, st)


def table_t1(b: Book, base: Drive, base2: Drive, src: Path, image: str, comp_base: dict) -> None:
    c = b.c["G6-T1"]
    a, z = base.pre_final, base2.grade()["current"]
    for k in ("p1", "p2", "total"):
        c.eq(f"同じ入力の2本で {k} が同じ（API キーなし）", ratio(val(a[k])), ratio(val(z[k])))
    # 1つだけ違う版の拒否
    from n1.api.demo import DemoMaterials
    from n1.core import manifest as mf
    row = base.s.q("SELECT manifest_json FROM exam_versions WHERE exam_version_id=?", base.ev)[0]
    man = json.loads(row["manifest_json"])
    commit = next(re.match(r"git:([0-9a-f]{40}):", e["immutable_ref"]).group(1) for e in man["entries"]
                  if e["immutable_ref"].startswith("git:"))
    resolver = DemoMaterials(src, commit).resolver
    c.eq("改変なしのマニフェストは通る", [], [p.code for p in mf.verify(man, resolver)])
    for item in ("rules/ruleset.json", "rules/ambiguity-dict.json", "cases/", "public/library_contract.py"):
        e = next(x for x in man["entries"] if x["item_id"].startswith(item))

        def altered(ref, target=e["immutable_ref"]):
            data = resolver(ref)
            if ref != target or data is None:
                return data
            if e.get("x_hash_basis") == "canonical_json":
                obj = json.loads(data)
                return json.dumps({**obj, "g6_altered": 1} if isinstance(obj, dict) else [obj]).encode()
            return data + b"\n# altered\n"

        bad = [(p.code, p.item_id) for p in mf.verify(man, altered)]
        c.true(f"{e['item_id']} だけが違えば拒否", bad and all(i == e["item_id"] for _, i in bad), bad)
    b.open["G6-T1"].append("版の不一致の拒否は、公開関数 manifest.verify に改変した資産を渡して確かめた。HTTP で改変した教材を読ませる経路は通していない")
    amend(b, base, comp_base)


def table_image(b: Book, src: Path, tmp: Path, student: Student) -> None:
    """マニフェストのイメージと違うイメージしかないときに、契約 Run を ok にしないこと。"""
    c = b.c["G6-T1"]
    fake = "f" * 64
    srv = Server(src, tmp / "wrong-image", fake)
    try:
        d = Drive(srv, student, "wrong-image", None)
        d.author()
        st, p = d.stu.post(d.a("freeze"), student.body("P1", "p1"), rev=d.rev)
        runs = srv.q("SELECT status, image_digest FROM runs WHERE attempt_id=?", d.att)
        man = json.loads(srv.q("SELECT manifest_json FROM exam_versions WHERE exam_version_id=?", d.ev)[0]["manifest_json"])
        want = man["runner"]["image_digest"]
        ok = [r for r in runs if r["status"] == "ok"]
        c.true("イメージの違うサーバーで、契約 Run を試みたか拒否した", runs or st >= 400, {"http": st, "runs": runs})
        c.true("環境変数のイメージが違っても、マニフェストのイメージ以外の Run を ok にしない",
               all(r["image_digest"] == want for r in ok), {"http": st, "runs": runs, "manifest": want})
    finally:
        srv.stop()
        b.logs.extend(srv.log)
        b.servers.append(srv)


def amend(b: Book, d: Drive, before: dict) -> None:
    """FINAL のあとの別解追記。A1 を変化の鍵に足すと、base の予測（A1 を余分に選んだ）が満点になる。"""
    c = b.c["G6-T1"]
    old = d.s.q("SELECT * FROM grades WHERE attempt_id=? ORDER BY rowid", d.att)
    body = {"item_id": "M5:C2", "new_acceptance": {"change_keys": sorted(C2_KEYS["change"] + ["A1"]), "keep_keys": C2_KEYS["keep"]},
            "reason": "A1 も変わると読める別解を認める（検収の合成例）"}
    st, plan = d.prof.post(f"/exam_versions/{d.ev}/amendments/plan", body)
    d.facts["amend_plan"] = {"http": st, "body": common.cell(plan, 600)}
    if st != 200:
        c.true("別解の計画を作れる", False, f"HTTP {st} {common.cell(plan, 300)}")
        return
    st, am = d.prof.post(f"/exam_versions/{d.ev}/amendments", {**body, "plan_sha": plan["plan_sha"]}, rev=0)
    c.true("別解を追記できる", st in (200, 201), f"HTTP {st} {common.cell(am, 200)}")
    if st not in (200, 201):
        return
    aid = am.get("amendment_id") or (am.get("amendment") or {}).get("amendment_id")
    st, rec = d.prof.post(f"/amendments/{aid}/recalc")
    c.true("再計算が全該当者で終わる", st == 200 and rec.get("complete") is True and not rec.get("failed")
           and [r["attempt_id"] for r in rec["results"]] == [d.att], common.cell(rec, 300))
    rows = d.s.q("SELECT * FROM grades WHERE attempt_id=? ORDER BY rowid", d.att)
    c.eq("旧版の成績の行は変わらない", old, rows[: len(old)])
    c.eq("新しい成績の行は1つ", len(old) + 1, len(rows))
    new = json.loads(rows[-1]["components_json"])
    want = expected_points({**PLAN["base"], "over": []})["total"]
    c.eq("追記のあとの総点", ratio(want), ratio(val(new["total"])))
    c.true("追記の前より上がる", val(before["total"]) < val(new["total"]))
    st, n1 = d.stu.get(d.a("amendments"))
    c.true("本人に通知が1件届く", st == 200 and len(n1.get("notices", [])) == 1, common.cell(n1, 300))
    st, _ = d.prof.post(f"/amendments/{aid}/recalc")
    st2, n2 = d.stu.get(d.a("amendments"))
    c.eq("再計算を送り直しても成績の行と通知が増えない", [200, len(rows), 1],
         [st, d.s.n("grades", "attempt_id=?", d.att), len(n2.get("notices", []))])


def table_t2(b: Book, src: Path, drives: dict, tmp: Path) -> None:
    c = b.c["G6-T2"]
    base, nega, negb, base2 = (drives[k] for k in ("base", "nega", "negb", "base2"))
    cards = {n: canonical_sha(d.card) for n, d in drives.items() if hasattr(d, "card")}
    c.eq("契約の結果が違う答案でも同じカード", 1, len(set(cards.values())))
    c.true("カードは C2", base.s.q("SELECT card FROM change_releases WHERE exam_version_id=?", nega.ev)[0]["card"] == "C2")
    m = m8_of(base)
    e = expected_points(PLAN["base"])
    c.eq("学生の改訂から出題したときの M8 の出所", ["student_revision", None], [m.get("source"), m.get("reason")])
    c.eq("学生の改訂から出題したときの M8①", "0", ratio(m.get("gap")))
    c.eq("学生の改訂から出題したときの M8②", ratio(100 * (e["p2"] / 60 - e["p1"] / 40)), ratio(m.get("delta")))
    for d in (base, nega, negb):
        c.eq(f"{d.name}: M9 の区分は1つ", 1, len(m9_category(d)))
    st, p = drives["probe"].prof.get(drives["probe"].a("prediction"))
    got = val((p.get("m5") or {}).get("change")) if isinstance(p, dict) else None
    drives["probe"].facts["m5"] = p.get("m5") if isinstance(p, dict) else p
    c.eq("14件を全部選ぶと変化の点は 5×2/14", ratio(F(10, 14)), ratio(got))
    # 参考中央値・有効母数
    for d in (base, nega, negb):
        m8_summary(c, d)
    b.open["G6-T2"].append("2件以上の値の中央値と、1つの試験に両方の source があるときの分離：合成デモは1授業1人なので HTTP では作れない")
    # 適格0
    from n1.change import eligibility
    mat = src / "materials"
    cards_all = {n: json.loads((mat / f"cards/{n}.json").read_text("utf-8")) for n in ("C1", "C2", "C6")}
    ledger = json.loads((mat / "ledger/teacher-ledger.json").read_text("utf-8"))
    none = {k: {**v, "eligibility": {**v["eligibility"], "eligible": False}} for k, v in cards_all.items()}
    c.eq("適格なカードが0件なら選ばない", None, eligibility.select_card(none, ledger, {}))
    b.open["G6-T2"].append("適格0の試験で P2 が保留になり総点が未確定になる流れは、合成デモの HTTP では作れない（選定の関数だけ確かめた）")
    later_batch(c, b, base2, tmp)


def later_batch(c: Checks, b: Book, d: Drive, tmp: Path) -> None:
    c.eq("締切のときに未 READY の答案は対象外", ["excluded"], d.early["category"])
    c.true("対象外の理由が残る", bool(d.early["reason"]), d.early["reason"])
    copy = tmp / "later.sqlite3"
    srcdb = sqlite3.connect(f"file:{d.s.data / 'n1.sqlite3'}?mode=ro", uri=True)
    dst = sqlite3.connect(copy)
    srcdb.backup(dst)
    srcdb.close()
    dst.close()
    from n1.core import db
    from n1.grading import m9
    conn = db.connect(copy)
    try:
        prof = conn.execute("SELECT e.user_id FROM enrollments e JOIN attempts a USING(course_id)"
                            " WHERE a.attempt_id=? AND e.role='professor'", (d.att,)).fetchone()[0]
        day = dt.datetime.now(JST).replace(hour=0, minute=0, second=0, microsecond=0)
        for i in (1, 2):
            cut = day + dt.timedelta(days=i)
            m9.run_batch(conn, d.ev, cut.isoformat(), actor_id=prof,
                         now_utc=(cut + dt.timedelta(hours=1)).astimezone(dt.timezone.utc).isoformat())
        rows = [r[0] for r in conn.execute("SELECT category FROM m9_classifications WHERE attempt_id=? ORDER BY rowid", (d.att,))]
        c.eq("READY のあとの後続バッチに1度だけ入る（写した DB と関数で確認）", ["excluded", "sample_pool"], rows)
    finally:
        conn.close()
    b.open["G6-T2"].append("後続の M9 バッチは締切が 00:00 JST なので、HTTP では日をまたがないと作れない（写した DB と関数で確かめた）")


def table_t5(b: Book, base: Drive, other: Drive) -> None:
    from n1.contracts import EvidenceKey
    from n1.grading import evidence
    key = frozen_facts(base)["key"]
    stored = json.dumps(key)
    c = b.c["G6-T5"]
    c.true("EvidenceKey の照合は同じ鍵で通る", evidence.key_matches(stored, EvidenceKey(**key)))
    foreign = frozen_facts(other)["key"]
    for f in key:
        c.true(f"EvidenceKey の {f} だけが違えば一致しない", not evidence.key_matches(stored, EvidenceKey(**{**key, f: foreign[f] if foreign[f] != key[f] else "x"})))
    st, _ = other.prof.post(base.a("orals"), base.oral_body("q1", FULL), rev=0)
    b.denied("G6-T5", "別の授業の教授が口頭を記録する", st, (403, 404))
    st, _ = other.prof.post(base.a("finalize"), rev=0)
    b.denied("G6-T5", "別の授業の教授が確定する", st, (403, 404))
    b.open["G6-T5"].append("抽選で外れた答案の FINAL：合成デモは1授業1人なので、母集団に入った人は必ず抽選に当たる")


def table_t6(b: Book, base: Drive, other: Drive, probe: Drive) -> None:
    for tail in ("", "/spec", "/change", "/quizzes", "/grade", "/prediction", "/matrix?phase=P1", "/traceability.md", "/generations",
                 "/orals", "/review", "/slides"):
        st, _ = other.stu.get(f"/attempts/{base.att}{tail}")
        b.denied("G6-T6", f"他人の答案を読む {tail or '/'}", st, (403, 404))
    st, _ = other.stu.get(f"/ui/attempts/{base.att}")
    b.denied("G6-T6", "他人の答案の画面を開く", st, (403, 404))
    st, _ = base.s.client().get(f"/attempts/{base.att}")
    b.denied("G6-T6", "ログインせずに答案を読む", st, (401,))
    c = b.c["G6-T6"]
    c.true("曖昧語を入れた仕様で警告が出る", probe.vague_warned, probe.facts.get("vague"))
    c.eq("曖昧語だけでは P1 の機械の点が変わらない", {k: ratio(v) for k, v in base.p1_machine.items()},
         {k: ratio(v) for k, v in probe.p1_machine.items()})


def table_t7(b: Book, src: Path, tmp: Path, student: Student, image: str, drives: dict) -> None:
    c = b.c["G6-T7"]
    bindir = tmp / "bin"
    bindir.mkdir()
    for tool in ("git", "python3"):
        (bindir / tool).symlink_to(shutil.which(tool))
    srv = Server(src, tmp / "no-podman", image, path_env=str(bindir))
    try:
        d = Drive(srv, student, "no-podman", None)
        d.author()
        rev, state = d.rev, d.state
        st, p = d.stu.post(d.a("freeze"), student.body("P1", "p1"), rev=rev)
        now = d.state
        if st < 400:
            # §9.6 は、infra_error でも凍結を進めて契約の点を保留にすると決めている。設計の附表は「任意実行の API・UI を
            # 止める」とだけ書く。コードが動かず点も出ないことを機械で確かめ、画面と API を止めたと読むかは人が決める
            c.eq("隔離できないとき契約の点は未判定（0 にも満点にもしない）", None, d.slots("p1").get("P1-CONTRACT", "枠がない"))
            b.open["G6-T7"].append(f"隔離できないとき API の凍結は HTTP {st} で {now} へ進む（interfaces §9.6 の決定どおり）。"
                                   "設計の附表「任意実行の API・UI を止める」を満たすと読むかは人が決める")
            d = Drive(srv, student, "no-podman-ui", None)
            d.author()
        else:
            c.eq("隔離できないとき答案の状態は進まない", state, now)
        code = student.body("P1", "p1")
        name, text = next(iter(code["test_files"].items()))
        st, page = d.stu.post(f"/ui/attempts/{d.att}/freeze", form={
            "request_id": uuid.uuid4().hex, "revision": str(d.rev), "code": code["code_files"]["library_submission.py"],
            "test_name_1": name, "test_body_1": text})
        d.facts["no_podman_ui"] = {"http": st, "state": d.state}
        if st >= 400:
            c.eq("隔離できないとき答案の状態は進まない（画面）", state, d.state)
        else:
            c.eq("隔離できないとき契約の点は未判定（画面）", None, d.slots("p1").get("P1-CONTRACT", "枠がない"))
        c.eq("隔離できないとき ok の Run と成績は0件", [0, 0], [srv.n("runs", "status='ok'"), srv.n("grades")])
        c.eq("隔離できないとき、実行したケースは0件", 0, srv.n("run_cases", "outcome='completed'"))
        b.facts["no_podman"] = {"runs": srv.q("SELECT purpose, status FROM runs"), "ui": d.facts["no_podman_ui"]}
    finally:
        srv.stop()
        b.logs.extend(srv.log)
        b.servers.append(srv)
    # 資源超過
    probe = drives["probe"]
    runs = probe.s.q("SELECT run_id, purpose, status FROM runs WHERE attempt_id=? AND purpose IN ('p2_contract','f2p','p2p')", probe.att)
    cases = probe.s.q("SELECT rc.outcome, COUNT(*) AS n FROM run_cases rc JOIN runs r USING(run_id) WHERE r.attempt_id=?"
                      " AND r.purpose IN ('p2_contract','f2p','p2p') GROUP BY rc.outcome", probe.att)
    passed = probe.s.q("SELECT COUNT(*) AS n FROM run_cases rc JOIN runs r USING(run_id) WHERE r.attempt_id=? AND rc.verdict='pass'"
                       " AND r.purpose IN ('p2_contract','f2p','p2p')", probe.att)[0]["n"]
    probe.facts["overrun"] = {"runs": runs, "cases": cases, "state": probe.state}
    c.true("無限ループのコードは実行されたが、合格の件は0", runs and passed == 0, probe.facts["overrun"])
    c.eq("無限ループの答案に成績の行がない", 0, probe.s.n("grades", "attempt_id=?", probe.att))
    save_failure(b, src, tmp, student, image)
    # 名前
    base = drives["base"]
    names = {r["display_name"] for r in base.s.q("SELECT display_name FROM users")} if "display_name" in {
        r["name"] for r in base.s.q("SELECT name FROM pragma_table_info('users')")} else set()
    base.facts["names"] = sorted(names)
    b.open["G6-T7"].append(f"表示名が架空であることの確認は人が行う（今回の DB の表示名：{'、'.join(sorted(names)) or 'なし'}）")
    st, roster = base.prof.get("/ui/roster")
    others = [d.att for n, d in drives.items() if n != "base"]
    c.true("教授の一覧に他の訪問者の答案が出ない", st == 200 and base.att in roster and not any(o in roster for o in others), f"HTTP {st}")


def save_failure(b: Book, src: Path, tmp: Path, student: Student, image: str) -> None:
    """証拠の Git を書けないとき、凍結が成功せず、版も成績も残らないこと。"""
    c = b.c["G6-T7"]
    srv = Server(src, tmp / "read-only", image)
    dirs: list[Path] = []
    try:
        d = Drive(srv, student, "read-only", None)
        d.author()
        repos = [h.parent for h in srv.data.rglob("HEAD") if (h.parent / "objects").is_dir()]
        if len(repos) != 1:
            b.open["G6-T7"].append("保存の失敗：証拠の Git の場所を1つに決められない")
            return
        dirs = [p for p in (repos[0] / "objects", *(repos[0] / "objects").rglob("*")) if p.is_dir()]
        for p in dirs:
            p.chmod(0o500)
        before = [d.state, srv.n("snapshots"), srv.n("grades")]
        st, p = d.stu.post(d.a("freeze"), student.body("P1", "p1"), rev=d.rev)
        c.true("証拠を保存できないとき凍結は成功しない", st >= 400, f"HTTP {st} {common.cell(p, 200)}")
        c.eq("証拠を保存できないとき状態・版・成績が増えない", before, [d.state, srv.n("snapshots"), srv.n("grades")])
        b.open["G6-T7"].append("生成の失敗：API キーなしの構成は保存済みの生成物を返すので、生成 API の失敗は起こせない")
    finally:
        for p in dirs:
            p.chmod(0o755)
        srv.stop()
        b.logs.extend(srv.log)
        b.servers.append(srv)


def human(b: Book, args) -> None:
    """人の確認。--human の JSON は {"G6-T8": {"by","at_jst","candidate_sha","evidence","ok"}, "G6-RECORDING": {...}}。"""
    given = json.loads(args.human.read_text("utf-8")) if args.human else {}
    for row, what in (("G6-T8", "発表と README が対象と6要素を限定し、原典・合成例・実測を区別し、世界初・教育改善・著者判定を主張しないこと"),
                      ("G6-RECORDING", "学生と教授の画面を実ブラウザで通した録画")):
        e = given.get(row)
        if not e:
            b.open[row].append(f"人の確認が要る：{what}")
            continue
        b.c[row].eq("確認した候補", args.candidate, e.get("candidate_sha"))
        b.c[row].true("確認者・時刻・証拠がある", all(e.get(k) for k in ("by", "at_jst", "evidence")), e)
        b.c[row].true("確認の結果", e.get("ok") is True, e.get("ok"))


def section(b: Book, row: str, label: str, fn, *a):
    """1つの行の例外で、他の行を止めない。"""
    try:
        return fn(*a)
    except Exception as exc:  # noqa: BLE001
        where = traceback.extract_tb(exc.__traceback__)[-1]
        b.c[row].true(f"{label}を最後まで実行できる", False, f"{type(exc).__name__}: {common.cell(str(exc), 400)}（{Path(where.filename).name}:{where.lineno}）")
        return None


def complete(b: Book, srv: Server, student: Student, name: str) -> tuple[Drive, dict | None]:
    plan = PLAN[name]
    d = Drive(srv, student, name, plan["points"])
    probe = name == "base"
    run_until_oral(b, d, plan, probe=probe)
    d.p1_machine = {k: v for k, v in d.slots("p1").items() if k in ("P1-CONTRACT", "P1-TRACE")}
    if name == "base2":
        st, _ = d.batch()
        r = srv.q("SELECT category, reason FROM m9_classifications WHERE attempt_id=?", d.att)
        d.early = {"http": st, "category": [x["category"] for x in r], "reason": r[0]["reason"] if r else None}
    grade_drive(b, d, plan, probe=probe)
    if name == "base2":
        d.do(d.prof, d.a("ready"))
        return d, None
    d.pre_final = d.grade()["current"]
    return d, finish_drive(b, d)


def vague_probe(b: Book, srv: Server, student: Student) -> Drive:
    """曖昧語、全選択、無限ループを1本で確かめる。"""
    d = Drive(srv, student, "probe", None)
    spec = json.loads(json.dumps(student.spec1))
    spec["fields"]["purpose"] += "必要に応じて適切に扱う。"
    d.author(spec)
    st, g = d.stu.post(d.a("gate"), {"spec": spec, "phase": "P1"})
    text = json.dumps(g, ensure_ascii=False)
    d.vague_warned = st == 200 and "必要に応じて" in text
    d.facts["vague"] = f"HTTP {st}"
    d.freeze("P1", "p1", spec)
    d.p1_machine = {k: v for k, v in d.slots("p1").items() if k in ("P1-CONTRACT", "P1-TRACE")}
    d.release()
    d.card = d.stu.get(d.a("change"))[1]["card"]
    everything = [f"R{i}" for i in range(1, 6)] + [f"A{i}" for i in range(1, 10)]
    st, p = d.stu.post(d.a("prediction"), {"change_set": everything, "keep_set": [], "none_keep": True, "reasons": {i: "全部選ぶ" for i in everything}}, rev=d.rev)
    if st != 200:
        raise Stop(f"全選択の予測 HTTP {st} {common.cell(p, 300)}")
    ticket(b, d, probe=False)
    d.slides()
    st, p = d.stu.post(d.a("freeze"), student.body("P2", "loop"), rev=d.rev)
    d.facts["loop_freeze"] = {"http": st, "body": common.cell(p, 500)}
    return d


def flow_checks(b: Book, res: common.Result, srv: Server, base: Drive, comp: dict, image: str) -> None:
    """最後まで通した1本の、状態の順・点・版。"""
    order = ["DRAFT", "AUTHORING", "FROZEN", "CHANGE_OPEN", "REVISING", "PREDICTING", "ORAL_PENDING", "READY", "FINAL"]
    b.c["G6-FLOW"].eq("base: 状態を1つも飛ばさない", order, base.states)
    check_points(b.c["G6-FLOW"], base, PLAN["base"], comp)
    st, g = base.stu.get(base.a("grade"))
    b.c["G6-FLOW"].true("学生は FINAL のあとに確定点を読める", st == 200 and val((g.get("final") or {}).get("total")) == expected_points(PLAN["base"])["total"], f"HTTP {st}")
    man = json.loads(srv.q("SELECT manifest_json FROM exam_versions WHERE exam_version_id=?", base.ev)[0]["manifest_json"])
    res.pre.eq("マニフェストのイメージ", image, man["runner"]["image_digest"])
    res.meta["runner"], res.meta["rules"] = man["runner"], man["rules"]
    res.meta["materials_commit"] = sorted({m.group(1) for e in man["entries"] if (m := re.match(r"git:([0-9a-f]{40}):", e["immutable_ref"]))})
    keys = {r["answer_key_version"] for r in srv.q("SELECT answer_key_version FROM grades WHERE state != 'scoring'")}
    b.c["G6-FLOW"].true("採点済みの成績のすべてに鍵の版がある", keys and None not in keys, sorted(keys, key=str))
    res.meta["answer_key_versions"] = sorted(keys, key=str)


P2_CODE_RUNS = ("p2_contract", "f2p", "p2p", "mutation")


def run_troubles(servers: list[Server], drives: dict) -> list[dict]:
    """Run ごとの case_timeout と infra_error。わざと起こした分（無限ループの答案、隔離できないサーバー）は印を付けて分ける。"""
    names = {d.att: n for n, d in drives.items()}
    out = []
    for s in servers:
        for r in s.q("SELECT r.run_id, r.attempt_id, r.purpose, r.status, r.result_json, COUNT(rc.case_id) AS cases,"
                     " COALESCE(SUM(rc.outcome='case_timeout'),0) AS case_timeout FROM runs r LEFT JOIN run_cases rc USING(run_id)"
                     " GROUP BY r.run_id ORDER BY r.rowid"):
            name = names.get(r["attempt_id"], "？")
            out.append({"server": s.data.name, "drive": name, "run_id": r["run_id"], "purpose": r["purpose"], "status": r["status"],
                        "cases": r["cases"], "case_timeout": r["case_timeout"],
                        "infra_reason": json.loads(r["result_json"]).get("infra_reason"),
                        "deliberate": s.data.name in ("no-podman", "wrong-image") or name == "probe" and r["purpose"] in P2_CODE_RUNS})
    return out


def trouble_table(runs: list[dict]) -> list[str]:
    rows = []
    for deliberate, label in ((False, "ふつうの Run"), (True, "わざと起こした Run")):
        part = [r for r in runs if r["deliberate"] == deliberate]
        rows.append([label, len(part), sum(r["case_timeout"] > 0 for r in part), sum(r["case_timeout"] for r in part),
                     sum(r["status"] == "infra_error" for r in part)])
    bad = [r for r in runs if r["case_timeout"] or r["status"] == "infra_error"]
    keys = ("server", "drive", "purpose", "status", "cases", "case_timeout", "infra_reason", "deliberate", "run_id")
    return [*common.table(["区分", "Run", "時間切れのある Run", "case_timeout の件数", "infra_error の Run"], rows), "",
            *common.table(["サーバー", "答案", "目的", "状態", "件数", "case_timeout", "infra の理由", "わざと", "Run"],
                          [[r[k] for k in keys] for r in bad])]


def main() -> int:
    ap =argparse.ArgumentParser(description=__doc__.splitlines()[0])
    common.add_common_args(ap)
    ap.add_argument("--image", default="localhost/n1-worker:d3")
    ap.add_argument("--image-digest", required=True, help="固定した worker の Image ID（sha256:...）")
    ap.add_argument("--human", type=Path, help="人が確かめた行の記録（JSON）")
    args = ap.parse_args()
    meta = common.pin_candidate(args.src, args.candidate)
    tmp = Path(tempfile.mkdtemp(prefix="n1-g6-", dir="/tmp"))
    common.use_product(args.src, tmp / "self")
    image = common.image_id(args.image)
    meta.update(image=args.image, image_digest=image, points_default=DEFAULT_POINTS, points_example=EXAMPLE_POINTS,
                data_dir=str(tmp))
    res = common.Result("G6", args.mode, meta, list(ROWS))
    res.pre.eq("worker の Image ID", args.image_digest, image)
    b = Book()
    b.logs, b.servers, b.facts = [], [], {}
    drives: dict[str, Drive] = {}
    comps: dict[str, dict] = {}
    student = Student(args.src)
    srv = section(b, "G6-FLOW", "サーバーの起動", Server, args.src, tmp / "main", args.image)
    if srv:
        b.servers.append(srv)
        try:
            for name, row in (("base", "G6-FLOW"), ("base2", "G6-T1"), ("nega", "G6-T3"), ("negb", "G6-T4")):
                print(common.now_jst(), name, flush=True)
                got = section(b, row, f"{name} の答案", complete, b, srv, student, name)
                if got:
                    drives[name], comps[name] = got
                    section(b, "G6-FLOW", f"{name} の結び付きの照合", linkage, b.c["G6-FLOW"], got[0], args.image_digest)
            print(common.now_jst(), "probe", flush=True)
            got = section(b, "G6-T2", "probe の答案", vague_probe, b, srv, student)
            if got:
                drives["probe"] = got
            if "base" in drives:
                section(b, "G6-FLOW", "base の通しの照合", flow_checks, b, res, srv, drives["base"], comps["base"], args.image_digest)
            if "nega" in drives:
                section(b, "G6-T3", "負例a の照合", table_negative, b, "G6-T3", drives["nega"], PLAN["nega"], comps["nega"],
                        {"p1": 36, "p2": 27, "gap": "20", "delta": "-45", "m9": "flag"})
            if "negb" in drives:
                section(b, "G6-T4", "負例b の照合", table_negative, b, "G6-T4", drives["negb"], PLAN["negb"], comps["negb"],
                        {"p1": 32, "p2": 48, "gap": "20", "delta": "0", "m9": "sample_pool"})
            section(b, "G6-T2", "附表2 の照合", lambda: table_t2(b, args.src, drives, tmp))
            section(b, "G6-TICKET", "変更票の表示の照合", lambda: ticket_views(b, drives["base"], drives["nega"]))
            section(b, "G6-T5", "附表5 の照合", lambda: table_t5(b, drives["base"], drives["nega"]))
            section(b, "G6-T6", "附表6 の照合", lambda: table_t6(b, drives["base"], drives["nega"], drives["probe"]))
            section(b, "G6-T1", "附表1 の照合", lambda: table_t1(b, drives["base"], drives["base2"], args.src, args.image_digest, comps["base"]))
            print(common.now_jst(), "別サーバーの試験", flush=True)
            section(b, "G6-T7", "附表7 の照合", lambda: table_t7(b, args.src, tmp, student, args.image, drives))
            section(b, "G6-T1", "イメージの不一致", lambda: table_image(b, args.src, tmp, student))
        finally:
            srv.stop()
            b.logs.extend(srv.log)
    if not b.c["G6-TICKET"].items and not b.open["G6-TICKET"]:
        b.open["G6-TICKET"].append("base が変更票の段階まで進まなかった")
    human(b, args)
    c = b.c["G6-CLEANUP"]
    mine = sorted({p.name for s in b.servers for p in s.data.rglob("runs/*") if p.is_dir()})
    mine += [r["run_id"] for s in b.servers for r in s.q("SELECT run_id FROM runs")]
    rc, out, _ = common.sh(["podman", "ps", "-a", "--format", "{{.Names}}"])
    left = [n for n in out.split() if any(n.startswith(f"n1-run-{m}") for m in mine)]
    c.true("自分の Run の記録がある", mine, len(mine))
    c.eq("自分のコンテナが残っていない", [0, []], [rc, left])
    c.true("自分のサーバーが止まっている", b.servers and all(s.proc.poll() is not None for s in b.servers), len(b.servers))
    b.finish(res)
    troubles = run_troubles(b.servers, drives)
    res.extra = {"drives": {n: d.facts for n, d in drives.items()}, "facts": b.facts, "runs": troubles, "http_log": b.logs}
    doc = res.finish()
    body = ["## 行ごとの結果", "", *common.table(["行", "内容", "結果", "照合", "外れ", "外れた照合・未評価の理由"], [
        [r["id"], r.get("title", ""), r["status"], r.get("checks_total", 0), r.get("checks_failed", 0),
         "／".join([i["check"] for i in r.get("failed", [])] + r.get("unevaluated", []))[:600]] for r in doc["rows"]]), "",
        "## 外れた照合", "", *common.table(["行", "照合", "予定", "実測"], [
            [r["id"], i["check"], i["planned"], i["observed"]] for r in doc["rows"] for i in r.get("failed", [])]), "",
        "## Run ごとの時間切れと基盤の失敗", "", *trouble_table(troubles), "",
        "## 附表の数値例", "", NEGATIVE_PREMISE + "。", "", *common.table(["答案", "P1", "P2", "形式率", "変異", "M8①", "M8②", "出所", "理由"], [
            [n, *(ratio(val(comps[n][k])) for k in ("p1", "p2")), *(drives[n].facts.get("m8", {}).get(k) for k in (
                "format_rate", "mutation_rate", "gap", "delta", "source", "reason"))] for n in ("nega", "negb") if n in comps])]
    return common.write(doc, args, body)


if __name__ == "__main__":
    sys.exit(main())
