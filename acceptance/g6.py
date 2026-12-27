"""G6：合成 C2 の DRAFT→FINAL を、学生と教授の2役で HTTP と podman から通す（L7）。

    python3 -B acceptance/g6.py --candidate <40桁> --mode trial --image-digest sha256:... --out /tmp/x/g6.json

行は 12。流れ（FLOW）、附表の8行（T1〜T8）、変更票（TICKET）、録画（RECORDING）、後片付け（CLEANUP）。
- 行の中の照合が1つでも外れれば FAIL。照合できていない観測が残れば「未評価」とし、何が残るかを書く。
- 期待する点は、設計書の附表と、このファイルに書いた配点と操作から計算する。製品の採点関数は呼ばない。
- 附表の数値例（P1 40・P2 60）は、公開前の配点変更で v2 の試験の上に再現する。点の内訳は PLAN に書いた。
- 学生コードは文字列として HTTP で渡すだけで、ホストでは import も実行もしない。
- DB は読み取り専用で開く。例外は g6_class.py の授業の用意だけで、授業・名簿・試験版・空の答案を書く（結果は書かない）。
- 改変した教材、複数人の授業、適格0件は g6_class.py が、教授の閲覧・読了・分数の記録は g6_readings.py が受け持つ。
"""

from __future__ import annotations

import argparse
import ast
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
import g4  # noqa: E402
import g6_readings  # noqa: E402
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


def picked(plan: dict) -> list:
    """影響予測で「変わる」に選ぶ ID。picked があればその集合、なければ正解に over を足したもの。"""
    return plan.get("picked") or C2_KEYS["change"] + plan["over"]


def expected_points(plan: dict, change_keys: list | None = None) -> dict:
    """配点と割合から期待点を出す（設計 §6.2 と amendment の表。製品のコードは使わない）。

    change_keys は、別解を追記したあとの「変わる」の鍵。
    """
    p = plan["points"] or DEFAULT_POINTS
    s, k = set(picked(plan)), set(change_keys or C2_KEYS["change"])
    change = F(len(s & k), len(s | k))  # 5·|S∩K|/|S∪K|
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

class SameOrigin(urllib.request.HTTPRedirectHandler):
    """同じオリジンへのリダイレクトだけを追う。ほかは追わず、30x のまま返す（Client が止める）。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl)[:2] != urllib.parse.urlsplit(req.full_url)[:2]:
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def redirect_note(asked: str, location: str | None) -> str:
    """追わなかったリダイレクトの説明。Location には秘密が入りうるので、オリジンが同じかどうかだけを書く。"""
    if location is None:
        return "Location なし"
    try:
        same = urllib.parse.urlsplit(urllib.parse.urljoin(asked, location))[:2] == urllib.parse.urlsplit(asked)[:2]
    except ValueError:
        same = False
    return f"オリジンは{'一致' if same else '不一致'}"


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), SameOrigin)  # 環境のプロキシを使わない


class Client:
    """cookie は記録しない。"""

    _n = count(1)

    def __init__(self, port: int, log: list):
        self.port, self.log, self._cookie = port, log, None
        self.etag: str | None = None  # 直前の応答の ETag（引用符を外した値）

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
            resp = OPENER.open(r, timeout=timeout)
        except urllib.error.HTTPError as e:
            if 300 <= e.code < 400:
                note = redirect_note(r.full_url, e.headers.get("Location"))
                raise Stop(f"{method} {path}: 追えないリダイレクト HTTP {e.code}（{note}）") from None
            resp = e
        except ValueError:  # 壊れた Location。例外の文に Location が入るので、文は引き継がない
            raise Stop(f"{method} {path}: 応答の URL を解釈できない") from None
        text = resp.read()
        tag = resp.headers.get("ETag")
        self.etag = tag.strip('"') if tag else None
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


class ServerDown(Stop):
    """起動しなかったサーバー。exited は、時間切れではなく自分で終わったこと。"""

    def __init__(self, path: Path, exited: bool):
        self.exited, self.text = exited, path.read_text("utf-8", errors="replace")
        super().__init__(f"サーバーが起動しない（ログ {path}）: {common.cell(self.text[-300:], 300)}")


class Server:
    """本物の `python3 -m n1.api.serve`。shift_hours を渡したときだけ、時計を進める起動ラッパーを通す。"""

    def __init__(self, src: Path, data: Path, image: str, *, path_env: str | None = None,
                 materials_commit: str | None = None, extra_env: dict | None = None):
        self.src, self.data, self.log, self.image = src, data, [], image
        self.path_env, self.materials_commit, self.extra_env = path_env, materials_commit, extra_env or {}
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        data.mkdir(parents=True)
        self.start()

    def start(self, *, shift_hours: int = 0) -> None:
        env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "N1_RUNNER_SOCKET", "N1_REPLAY_DIR")}
        env.update(PYTHONPATH=str(self.src / "src"), PYTHONDONTWRITEBYTECODE="1", N1_DATA_DIR=str(self.data / "runner"),
                   N1_WORKER_IMAGE=self.image, **self.extra_env)
        if self.path_env is not None:
            env["PATH"] = self.path_env
        entry = ["-m", "n1.api.serve"]
        if shift_hours:
            env["N1_L7_SHIFT_HOURS"] = str(shift_hours)
            entry = [str(Path(__file__).resolve().parent / "serve_shifted.py")]
        entry_args = ["--materials-commit", self.materials_commit] if self.materials_commit else []
        self.out = open(self.data.parent / (self.data.name + "-server.log"), "ab")
        self.proc = subprocess.Popen(
            [sys.executable, "-B", *entry, "--data", str(self.data), "--host", "127.0.0.1", "--port", str(self.port),
             "--runner", "podman", *entry_args], cwd=str(self.data.parent), env=env, stdout=self.out,
            stderr=subprocess.STDOUT)
        for _ in range(180):
            if self.proc.poll() is not None:
                break
            try:
                if Client(self.port, []).get("/healthz", timeout=5)[0] == 200:
                    return
            except OSError:
                time.sleep(0.5)
            except Stop:
                self.stop()
                raise
        exited = self.proc.poll() is not None
        self.stop()
        raise ServerDown(Path(self.out.name), exited)

    def restart(self, *, shift_hours: int = 0) -> None:
        """同じデータと同じポートで起動し直す。cookie はそのまま使える。"""
        self.stop()
        self.start(shift_hours=shift_hours)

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
    def __init__(self, server: Server, student: Student, name: str, points: dict | None, *, member: tuple | None = None):
        """member は、用意済みの授業の答案（学生の Client、教授の Client、attempt_id）。なければ合成デモの答案を作る。"""
        self.s, self.data, self.name, self.points = server, student, name, points
        self.states = []
        if member:
            self.stu, self.prof, self.att = member
            self.ev = self.view()["exam_version_id"]
            self.facts = {"attempt_id": self.att, "exam_version_id": self.ev}
            return
        self.stu = server.client()
        st, p = self.stu.get("/demo/login?role=student")
        if st != 200:
            raise Stop(f"{name}: login HTTP {st}")
        self.att = p["attempt_id"]
        self.prof = self.stu.twin()
        st, p = self.prof.get("/demo/switch?role=professor")
        if st != 200 or p.get("role") != "professor":
            raise Stop(f"{name}: 教授へ切り替えられない")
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

    def answer(self, c: Checks) -> list[dict]:
        """学生に見える問題だけから答えを作って出す。製品の鍵は、出したあとに別に照合する。"""
        st, p = self.stu.get(self.a("quizzes"))
        if st != 200 or not p.get("quizzes"):
            raise Stop(f"{self.name}: 学生の quizzes HTTP {st}")
        templates = load_templates(self.s.src / "materials")
        self.solved = {q["quiz_id"]: {"slot": q["slot"], **solve(q["problem"], templates)} for q in p["quizzes"]}
        self.do(self.stu, self.a("quiz_answers"), {"answers": [
            {"quiz_id": i, "q1": s["q1"], "q2": s["q2"], "q3": s["q3"][0], "q4": "期限の計算に使う日数が変わるため。"}
            for i, s in self.solved.items()]})
        st, staff = self.prof.get(self.a("quizzes"))
        if st != 200:
            raise Stop(f"{self.name}: 教授の quizzes HTTP {st}")
        check_keys(c, self.name, self.solved, staff.get("quizzes") or [])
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


# ---------------------------------------------------------------- Quick check の答え

def load_templates(materials: Path) -> list[dict]:
    """現行の変異テンプレート（v3）と、その台本・固定した期待値。"""
    out = []
    for path in sorted((materials / "mutation/templates").glob("*.v3.json")):
        t = json.loads(path.read_text("utf-8"))
        t["_cases"] = {k: {p: json.loads((materials / t["scripts"][k][p]).read_text("utf-8")) for p in ("script", "expected")}
                       for k in ("yes", "no")}
        t["_lines"] = target_lines(t, (materials / t["reference_pair"]["base_reference"]).read_text("utf-8"))
        out.append(t)
    return out


def target_lines(t: dict, source: str) -> tuple[str, str]:
    """教材の変異で変わる、参照実装の1行の前と後。参照実装は文字列として読むだけで、動かさない。"""
    tr = t["ast_transform"]
    lines = list(zip(source.splitlines(), source.replace(tr["from"], tr["to"]).splitlines(), strict=True))
    changed = [(old, new) for old, new in lines if old != new]
    if source.count(tr["from"]) != 1 or len(changed) != 1:
        raise Stop(f"{t['template_id']}: 参照実装で変異の対象の行が1つに決まらない")
    return changed[0]


def one_statement(line: str):
    """1行を1つの文の構文木にする。`if` などの見出しだけの行も読む。文として読めなければ None。"""
    text = re.sub(r"^elif\b", "if", line.strip())
    for source in (text, text + "\n    pass"):
        try:
            body = ast.parse(source).body
        except (SyntaxError, ValueError):
            continue
        return body[0] if len(body) == 1 else None
    return None


def same_change(old: str, new: str, before: str, after: str) -> bool:
    """出題の変異（before→after）が、教材の対象行の変異（old→new）そのものか。空白とコメントのほかは違いを認めない。

    行の全体を比べるので、呼び出し先や位置引数だけが違う行も外れる。
    """
    shown, want = ([one_statement(x) for x in pair] for pair in ((before, after), (old, new)))
    # 構文木では elif を if として読むので、元の見出しがどちらだったかは別に比べる
    elifs = [[re.match(r"\s*elif\b", x) is not None for x in pair] for pair in ((before, after), (old, new))]
    return (None not in shown + want and elifs[0] == elifs[1]
            and [ast.dump(x) for x in shown] == [ast.dump(x) for x in want])


def solve(problem: dict, templates: list[dict]) -> dict:
    """学生に見える入力と変異から教材の問題を1つに決め、固定した期待値から答えを作る。"""
    def shown(script):
        return [{k: s[k] for k in ("call", "args", "bind") if k in s} for s in script["steps"]]

    hits = [(t, k) for t in templates for k in ("yes", "no") if shown(t["_cases"][k]["script"]) == problem["input"]
            and same_change(*t["_lines"], problem["mutation"]["before"], problem["mutation"]["after"])]
    if len(hits) != 1:
        raise Stop(f"出題と一致する教材が {len(hits)} 件ある（1件のはず）")
    t, kind = hits[0]
    want = t["_cases"][kind]["expected"]
    q1 = "NO" if want["steps"] == want["x_mutant_steps"] else "YES"
    q2 = g4.project(want["x_mutant_steps"], t["q2"]["projection"])
    if q1 != kind.upper() or q2 != t["q2"][f"{kind}_key"]:
        raise Stop(f"{t['template_id']} の {kind}: 期待値とテンプレートの鍵が食い違う")
    return {"template_id": t["template_id"], "q1": q1, "q2": q2, "q3": sorted(t["q3"]["accepted"][kind]),
            "want_slot": t["slot_order"]["order"].index(q1) + 1}


def check_keys(c: Checks, name: str, solved: dict, staff: list[dict]) -> None:
    """製品の鍵・テンプレート・表示順を、独立に作った答えと比べる。"""
    def as_list(v):
        return v if isinstance(v, list) else [v]

    c.eq(f"{name}: 2問は同じテンプレートの別の枠", [1, [1, 2]],
         [len({s["template_id"] for s in solved.values()}), sorted(s["slot"] for s in solved.values())])
    c.eq(f"{name}: 教授に見える出題は学生と同じ2問", sorted(solved), sorted(q["quiz_id"] for q in staff))
    for q in staff:
        s, k = solved.get(q["quiz_id"]), q.get("answer_key") or {}
        if s is None:
            continue
        c.eq(f"{name}: 枠 {s['slot']} の並びは教材の slot_order", s["want_slot"], s["slot"])
        c.eq(f"{name}: 枠 {s['slot']} の製品の鍵は、教材から作った答えと同じ",
             {x: s[x] for x in ("template_id", "q1", "q2", "q3")},
             {"template_id": q.get("template_id"), "q1": k.get("q1"), "q2": as_list(k.get("q2")), "q3": sorted(as_list(k.get("q3")), key=str)})


def check_marks(c: Checks, name: str, solved: dict, rows: list[dict]) -> None:
    """独立に作った答えに、製品の採点がどれも1を付けたか。"""
    last = {r["quiz_id"]: [r["q1"], r["q2"], r["q3"]] for r in sorted(rows, key=lambda r: r["seq"])}
    c.eq(f"{name}: 教材から作った答えの Q1〜Q3 はどれも正解と採点される", {i: [1, 1, 1] for i in solved}, last)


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
            "runs": s.q("SELECT run_id, snapshot_id, exam_version_id, purpose, phase, status, image_digest,"
                        " json_extract(result_json,'$.code_sha') AS code_sha FROM runs WHERE attempt_id=? ORDER BY rowid", d.att),
            "orals": s.q("SELECT * FROM orals WHERE json_extract(evidence_key_json,'$.attempt_id')=?", d.att),
            "grades": s.q("SELECT * FROM grades WHERE attempt_id=? ORDER BY rowid", d.att)}


def grade_runs(runs: list[dict], ids: dict, snaps: dict, ev: str, image: str) -> tuple[dict, dict]:
    """成績が指す Run の、あるべき姿と実際。F2P・P2P は専用の ok の Run を、無いときだけ p2_contract の Run を使う。"""
    by_id = {r["run_id"]: r for r in runs}
    want, got = {}, {}
    for part, phase in (("p1", "P1"), ("f2p", "P2"), ("p2p", "P2")):
        snap = snaps[phase]["snapshot_id"]
        purpose = "p1_contract" if part == "p1" else part
        if part != "p1" and not any(r["purpose"] == part and r["status"] == "ok" and r["snapshot_id"] == snap for r in runs):
            purpose = "p2_contract"
        want[part] = {"purpose": purpose, "status": "ok", "snapshot_id": snap, "exam_version_id": ev, "image_digest": image}
        run = by_id.get(ids.get(part))
        got[part] = run and {k: run[k] for k in want[part]}
    return want, got


def p1_side(runs: list[dict], snaps: dict) -> list[dict]:
    """P1 の凍結版に付いた p2_contract の Run（interfaces §9.17）。P2 との比較だけに使う。"""
    return [r for r in runs if r["purpose"] == "p2_contract" and r["snapshot_id"] == snaps["P1"]["snapshot_id"]]


def p1_side_link(c: Checks, n: str, runs: list[dict], snaps: dict, ev: str, image: str) -> None:
    """P1 側の Run が、P1 の凍結版のコード・試験版・固定イメージで1本だけ ok になったこと。"""
    rows = [r for r in p1_side(runs, snaps) if r["status"] == "ok"]
    want = {"exam_version_id": ev, "image_digest": image, "phase": "P1", "code_sha": snaps["P1"]["code_sha"]}
    c.eq(f"{n}: P1 の凍結版に p2_contract の ok の Run が1本あり、試験版・イメージ・段階・コードが合う", [want],
         [{k: r[k] for k in want} for r in rows])


def contract_links(c: Checks, n: str, runs: list[dict], snaps: dict, ev: str, image: str) -> None:
    """契約の Run と凍結版の結び付き。P2 の目的の Run は、P2 の凍結版に付いたものだけで判定する。"""
    ok = [r for r in runs if r["status"] == "ok"]
    want = {"p1_contract": "P1", "p2_contract": "P2", "f2p": "P2", "p2p": "P2"}
    for purpose, phase in want.items():
        rows = [r for r in ok if r["purpose"] == purpose and r["snapshot_id"] == snaps[phase]["snapshot_id"]]
        c.true(f"{n}: {purpose} の Run が {phase} の凍結版・固定イメージで ok",
               rows and all(r["exam_version_id"] == ev and r["image_digest"] == image for r in rows), rows or "なし")
    p1_side_link(c, n, runs, snaps, ev, image)
    allowed = {(p, snaps[phase]["snapshot_id"]) for p, phase in want.items()} | {("p2_contract", snaps["P1"]["snapshot_id"])}
    c.eq(f"{n}: 契約の Run が、決まった凍結版のほかに付いていない", [],
         [r for r in ok if r["purpose"] in want and (r["purpose"], r["snapshot_id"]) not in allowed])


def linkage(c: Checks, d: Drive, image: str) -> None:
    """同じ EvidenceKey でゲート・実行・口頭・成績が結び付くこと。DB の行を直接読む。"""
    f = frozen_facts(d)
    n, snaps, key = d.name, f["snaps"], f["key"]
    c.eq(f"{n}: P2 の親は同じ答案の P1", snaps["P1"]["snapshot_id"], snaps["P2"]["parent_snapshot_id"])
    c.eq(f"{n}: P1 の仕様の SHA は出した仕様の正規 JSON", canonical_sha(d.data.spec1), snaps["P1"]["spec_sha"])
    c.eq(f"{n}: P2 の仕様の SHA は出した仕様の正規 JSON", canonical_sha(d.data.spec2), snaps["P2"]["spec_sha"])
    gates = d.s.q("SELECT snapshot_id FROM gate_runs WHERE attempt_id=?", d.att)
    c.true(f"{n}: ゲートの記録が P1 の凍結版に付く", snaps["P1"]["snapshot_id"] in {g["snapshot_id"] for g in gates})
    contract_links(c, n, f["runs"], snaps, d.ev, image)
    c.eq(f"{n}: 口頭は q1・q2 の2件", ["q1", "q2"], sorted(o["question_id"] for o in f["orals"]))
    for o in f["orals"]:
        c.eq(f"{n}: 口頭 {o['question_id']} の EvidenceKey", key, json.loads(o["evidence_key_json"]))
        c.eq(f"{n}: 口頭 {o['question_id']} の対象 SHA", [snaps["P2"][k] for k in ("spec_sha", "code_sha", "student_test_sha")],
             [o[k] for k in ("target_spec_sha", "target_code_sha", "target_student_test_sha")])
        c.eq(f"{n}: 口頭 {o['question_id']} の条項と質問版",
             [d.oral_card["clause_id"], d.oral_card["variants"][o["question_id"]][0]["id"]],
             [o["clause_id"], o["question_variant_id"]])
    c.true(f"{n}: READY の成績の行がある", any(g["state"] == "ready" for g in f["grades"]), [g["state"] for g in f["grades"]])
    for g in f["grades"]:
        c.eq(f"{n}: 成績（{g['state']}）の EvidenceKey", key, json.loads(g["evidence_key_json"]))
        if g["state"] == "scoring":  # 教授の枠の入力だけを残す行。点も Run もまだ持たない
            continue
        ids = json.loads(g["components_json"]).get("run_ids") or {}
        c.eq(f"{n}: 成績（{g['state']}）が指す P1・F2P・P2P の Run の目的・状態・凍結版・試験版・イメージ",
             *grade_runs(f["runs"], ids, snaps, d.ev, image))
        same = ids.get("f2p") if ids.get("f2p") == ids.get("p2p") else None
        c.eq(f"{n}: 成績（{g['state']}）の Run の列", [ids.get("p1"), same], [g["p1_run_id"], g["p2_run_id"]])


# ---- P1 側の Run の表示と D3（interfaces §9.16・§9.17）

D3_LABEL = "Fixed P2P passed in P1 and still passing in P2"  # 画面の行の見出し（strings_readings.py）
P2_CONTRACT_LABEL = "Part 2 required checks"  # 旧詳細画面の Run の一覧の目的（strings.py）
PHASE_LABELS = {"Part 1 (frozen)": "P1", "Part 2 (frozen)": "P2"}  # 同じ一覧の段階の表示（strings.py）→ 段階
STUDENT_PAGES = ("", "/submit", "/runs", "/stack", "/change", "/ticket", "/again", "/quick", "/booking", "/day")
STUDENT_JSON = ("", "/spec", "/change", "/prediction", "/change-ticket", "/quizzes", "/quiz_scores", "/grade", "/amendments",
                "/gate_runs", "/gate.html", "/decisions", "/generations", "/matrix?phase=P1", "/matrix?phase=P2", "/traceability.md")


def p2p_ids(d: Drive) -> list[str]:
    """試験版のマニフェストが指すケース索引から、選んだカードの固定 P2P の ID を読む。"""
    row = d.s.q("SELECT manifest_json, selected_card FROM exam_versions WHERE exam_version_id=?", d.ev)[0]
    ref = next(e["immutable_ref"] for e in json.loads(row["manifest_json"])["entries"] if e["item_id"] == "cases/index.json")
    m = re.fullmatch(r"git:([0-9a-f]{40}):(.+)", ref)
    rc, out, err = common.sh(["git", "-C", str(d.s.src), "show", f"{m[1]}:{m[2]}"]) if m else (1, "", ref)
    if rc != 0:
        raise Stop(f"ケース索引を読めない: {common.cell(err, 200)}")
    return [e["case_id"] for e in json.loads(out)["suites"][row["selected_card"].lower()] if e["purpose"] == "P2P"]


def d3_value(ids: list[str], p1: dict, p2: dict) -> str | None:
    """P1 で合格した固定 P2P のうち、P2 でも合格した割合。判定できないケースがあるか分母が0なら None。"""
    if any(v.get(i) not in ("pass", "fail") for i in ids for v in (p1, p2)):
        return None
    base = [i for i in ids if p1[i] == "pass"]
    return f"{sum(p2[i] == 'pass' for i in base)}/{len(base)}" if base else None


def d3_shown(page) -> str | None:
    """教授の1人分の画面の D3 の値。行がないか、2つ以上あれば None。"""
    cells = re.findall(rf"<th>{re.escape(D3_LABEL)}</th><td>(.*?)</td>", str(page), re.S)
    return re.sub(r"<[^>]+>", "", cells[0]).strip() if len(cells) == 1 else None


def maintained(c: Checks, d: Drive) -> None:
    """P1・P2 とも正しい答案で、画面の D3 が、DB のケースの判定から計算した分数と同じになること。"""
    f, ids = frozen_facts(d), p2p_ids(d)

    def verdicts(rows):
        rows = [r for r in rows if r["status"] == "ok"]
        return {x["case_id"]: x["verdict"] for x in d.s.q(
            "SELECT case_id, verdict FROM run_cases WHERE run_id=?", rows[0]["run_id"])} if rows else {}

    p2 = [r for r in f["runs"] if r["purpose"] == "p2p" and r["snapshot_id"] == f["snaps"]["P2"]["snapshot_id"]]
    want = d3_value(ids, verdicts(p1_side(f["runs"], f["snaps"])), verdicts(p2))
    st, page = d.prof.get(f"/ui/roster/{d.att}")
    shown = d3_shown(page)
    d.facts["d3"] = {"http": st, "p2p": len(ids), "from_db": want, "shown": shown}
    c.true(f"{d.name}: P1・P2 の Run の P2P のケースから D3 を計算でき、正しい答案なので全件が維持される",
           ids and want == f"{len(ids)}/{len(ids)}", d.facts["d3"])
    c.true(f"{d.name}: 教授の1人分の画面の D3 が分数で、DB から計算した値と同じ", st == 200 and want is not None and shown == want,
           d.facts["d3"])


def freeze_hides_p1_side(c: Checks, label: str, out, runs: list[dict], snaps: dict) -> None:
    """P2 の凍結の応答が P2 の3本の Run だけを返し、P1 側の Run を出さないこと。"""
    side, by_id = [r["run_id"] for r in p1_side(runs, snaps)], {r["run_id"]: r for r in runs}
    contracts = out.get("contracts") if isinstance(out, dict) else None
    contracts = contracts if isinstance(contracts, dict) else {}
    # 形が違う値（文字列・配列など）は、Run に結び付かないものとして照合の失敗にする
    ids = {k: v.get("run_id") if isinstance(v, dict) else None for k, v in contracts.items()}
    got = {k: [r["purpose"], r["snapshot_id"]] if isinstance(i, str) and (r := by_id.get(i)) else None for k, i in ids.items()}
    c.eq(f"{label}の contracts は、P2 の凍結版の3本だけ",
         {p: [p, snaps["P2"]["snapshot_id"]] for p in ("p2_contract", "f2p", "p2p")}, got)
    c.true(f"{label}に、P1 側の Run が出ない（Run があるうえで）",
           side and not leaks(out, side, 1, snaps["P1"]["snapshot_id"]), {"p1_side": side, "contracts": ids})


def run_rows(page) -> list[tuple]:
    """旧詳細画面の Run の一覧を (目的, 段階) にする。知らない段階の表示も捨てず、書かれたまま返す。"""
    return [(purpose, PHASE_LABELS.get(phase, phase))
            for purpose, phase in re.findall(r"<tr><td>([^<]*)</td><td>([^<]*)</td>", str(page))]


def leaks(body, side: list[str], p2_runs: int, p1_snapshot: str | None = None) -> bool:
    """本文に P1 側の Run の ID か行があるか。段階を書き換えた行も、P2 の Run の数を超えれば見つかる。

    JSON は入れ子まで見る。ID を伏せた Run も、目的と段階（または P1 の凍結版）の組で見つける。
    目的は purpose か、辞書を指すキーで表される。段階は、囲んでいる辞書の phase かキー P1・P2 を引き継ぐ。
    """
    text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
    if any(i in text for i in side):
        return True
    if isinstance(body, str):
        rows = [phase for purpose, phase in run_rows(text) if purpose == P2_CONTRACT_LABEL]
        return "P1" in rows or len(rows) > p2_runs
    names, runs = ("p2_contract", P2_CONTRACT_LABEL), []

    def found(v, key, phase) -> bool:
        if isinstance(v, list):
            return any([found(x, key, phase) for x in v])
        if not isinstance(v, dict):
            return v is not None and key in names and phase == "P1"
        phase = str(v.get("phase") or phase).upper()
        if v.get("purpose", key) in names:
            if phase == "P1" or (p1_snapshot and v.get("snapshot_id") == p1_snapshot):
                return True
            runs.append(str(v.get("run_id") or f"#{len(runs)}"))
        return any([found(x, k, k.upper() if k.upper() in ("P1", "P2") else phase) for k, x in v.items()])

    return found(body, None, None) or len(set(runs)) > p2_runs


def screens_hide_p1_side(c: Checks, d: Drive, when: str) -> None:
    """学生の画面と JSON に P1 側の Run が出ないこと。"""
    f = frozen_facts(d)
    side = [r["run_id"] for r in p1_side(f["runs"], f["snaps"])]
    p2_runs = sum(r["purpose"] == "p2_contract" for r in f["runs"]) - len(side)
    got = {}
    for prefix, tails in (("/ui/attempts/", STUDENT_PAGES), ("/attempts/", STUDENT_JSON)):
        for tail in tails:
            st, body = d.stu.get(f"{prefix}{d.att}{tail}")
            got[f"{prefix}*{tail}"] = {"http": st, "leak": leaks(body, side, p2_runs, f["snaps"]["P1"]["snapshot_id"])}
    c.true(f"{d.name}: {when}、P1 側の Run があり、学生の答案の画面と JSON を開ける",
           side and all(got[f"{p}*"]["http"] == 200 for p in ("/ui/attempts/", "/attempts/"))
           and all(v["http"] < 500 for v in got.values()),
           {"p1_side": side, "http": {k: v["http"] for k, v in got.items()}})
    c.eq(f"{d.name}: {when}、学生の画面と JSON に P1 側の Run が出ない", [], [k for k, v in got.items() if v["leak"]])


def staff_sees_p1_side(c: Checks, d: Drive) -> None:
    """教授の Run の一覧には段階つきで出ること。学生の画面の読み取りが空振りしていないことの確認にもなる。"""
    st, page = d.prof.get(f"/ui/attempts/{d.att}")
    c.true(f"{d.name}: 教授の Run の一覧には、P1 側の Run が段階 P1 で出る",
           st == 200 and (P2_CONTRACT_LABEL, "P1") in run_rows(page), {"http": st, "rows": run_rows(page)})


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
    check_marks(b.c["G6-FLOW"], d.name, d.solved, d.s.q(
        "SELECT s.* FROM quiz_scores s JOIN quizzes q USING(quiz_id) WHERE q.attempt_id=?", d.att))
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
    until_frozen(b, d, probe=probe)
    d.release()
    after_release(b, d, plan, probe=probe)


def until_frozen(b: Book, d: Drive, *, probe: bool) -> None:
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


def after_release(b: Book, d: Drive, plan: dict, *, probe: bool) -> None:
    t6 = b.c["G6-T6"]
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
    d.predict(picked(plan), C2_KEYS["keep"])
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
    f = frozen_facts(d)
    freeze_hides_p1_side(b.c["G6-FLOW"], f"{d.name}: P2 凍結の応答", out, f["runs"], f["snaps"])
    if d.name == "base":
        screens_hide_p1_side(b.c["G6-FLOW"], d, "P2 凍結の直後")
    if probe:
        again = resend(t6, d, "P2 凍結", d.a("freeze"), *d.last_freeze)
        freeze_hides_p1_side(b.c["G6-FLOW"], f"{d.name}: P2 凍結の再送の応答", again, f["runs"], f["snaps"])
        st, q = d.stu.get(d.a("quizzes"))
        b.c["G6-FLOW"].true("学生の出題の表示に正解がない", st == 200 and "answer_key" not in json.dumps(q), f"HTTP {st}")
        st, _ = d.prof.post(d.a("orals"), {}, rev=d.rev)
        b.denied("G6-FLOW", "回答を飛ばして口頭を記録する", st, (409, 422))
    d.quizzes = d.answer(b.c["G6-FLOW"])
    b.c["G6-FLOW"].eq(f"{d.name}: 回答のあとの状態", "ORAL_PENDING", d.state)


def resend(c: Checks, d: Drive, label: str, path: str, body, rev: int, rid: str):
    """同じ X-Request-Id で送り直しても、版・記録・締切が変わらないこと。再送の応答を返す。"""
    tables = ("snapshots", "runs", "predictions", "quizzes", "change_views", "change_releases")

    def shot():
        a = d.view()
        dl = d.s.q("SELECT deadline_utc FROM attempts WHERE attempt_id=?", d.att)[0]["deadline_utc"]
        return {"state": a["state"], "revision": a["revision"], "deadline": dl, **{t: d.s.n(t) for t in tables}}

    before = shot()
    st, out = d.stu.post(path, body, rev=rev, rid=rid)
    c.true(f"{label}の再送は 200 台", 200 <= st < 300, f"HTTP {st}")
    c.eq(f"{label}の再送で状態・締切・記録の数が変わらない", before, shot())
    return out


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


def finalize_view(c: Checks, d: Drive, want: list) -> None:
    """review の can_finalize と理由（§9.14）。want は理由のコードの一覧で、空なら確定できる。"""
    st, r = d.prof.get(d.a("review"))
    r = r if isinstance(r, dict) else {}
    c.eq(f"{d.name}: 確定の可否と理由（{'・'.join(want) or '確定できる'}）", [200, not want, want],
         [st, r.get("can_finalize"), r.get("finalize_blockers")])


def before_m9(c: Checks, d: Drive) -> None:
    """採点がそろった READY でも、M9 の分類（要確認か抽選の母集団）の前は FINAL へ進めないこと。"""
    finalize_view(c, d, ["m9_unclassified"])
    st, _ = d.prof.post(d.a("finalize"), rev=d.rev)
    c.true(f"{d.name}: M9 の前の確定は拒否（HTTP 409 を期待）", st == 409, f"HTTP {st}")
    c.eq(f"{d.name}: M9 の前に拒否した確定で、状態と final の行が変わらない", ["READY", 0],
         [d.state, d.s.n("grades", "attempt_id=? AND state='final'", d.att)])


def readings_of(b: Book, d: Drive) -> g6_readings.Readings:
    paths = [f"/ui/attempts/{d.att}{x}" for x in STUDENT_PAGES] + [f"/attempts/{d.att}{x}" for x in STUDENT_JSON]
    return g6_readings.Readings(b.c["G6-FLOW"], d, paths)


def finish_drive(b: Book, d: Drive, *, probe: bool = False) -> dict:
    """READY から FINAL まで進める。probe の答案では、教授の閲覧・読了・分数の記録（M9）も途中で照合する。"""
    reads = readings_of(b, d)

    def reading(label, fn, *a):
        if probe:
            section(b, "G6-FLOW", f"{d.name} の{label}の照合", fn, *a)

    d.do(d.prof, d.a("ready"))
    b.c["G6-FLOW"].eq(f"{d.name}: READY", "READY", d.state)
    reading("初回閲覧", reads.first_view)
    before_m9(b.c["G6-FLOW"], d)
    reading("分類の前の読了", reads.refused, "分類の前")
    st, batch = d.batch()
    if st not in (200, 201):
        raise Stop(f"{d.name}: M9 バッチ HTTP {st} {common.cell(batch, 300)}")
    st, cls = d.prof.get(d.a("m9"))
    st2, again = d.prof.get(f"/m9/batches/{batch['batch_id']}")
    b.c["G6-FLOW"].true(f"{d.name}: M9 の抽選を再現できる", st2 == 200 and again.get("reproduced") is True,
                        again.get("reproduced") if isinstance(again, dict) else again)
    finalize_view(b.c["G6-FLOW"], d, [])
    reading("読了と分数の記録", reads.record)
    d.do(d.prof, d.a("finalize"))
    b.c["G6-FLOW"].eq(f"{d.name}: FINAL", "FINAL", d.state)
    reading("確定のあとの記録", reads.after_final)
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


def median(values: list):
    """中央値。偶数件は中央2件の平均。0件は None。"""
    v = sorted(values)
    return (v[(len(v) - 1) // 2] + v[len(v) // 2]) / F(2) if v else None


def expected_m8(plan: dict) -> dict:
    """計画した点から出す M8 の①②（ポイント）。どの計画も形式は満点。"""
    e = expected_points(plan)
    gap = 100 * (1 - e["slots"]["P2-MUTATION"] / (plan["points"] or DEFAULT_POINTS)["quick_check"])
    return {"format_gap": gap, "delta": 100 * (e["p2"] / 60 - e["p1"] / 40)}


def expected_category(plan: dict) -> str:
    """①が 30 を超えるか、②が −30 以下なら要確認（設計 §6.2）。"""
    m = expected_m8(plan)
    return "flag" if m["format_gap"] > 30 or m["delta"] <= -30 else "sample_pool"


def m8_shape(c: Checks, name: str, got: dict) -> None:
    """source ごとに、2指標の n と median だけを返すこと（§9.12・§9.14）。答案の総数などを足さない。"""
    fields = {"format_gap": ["median", "n"], "delta": ["median", "n"]}
    c.eq(f"{name}: 参考集計は source ごとに指標の n と median だけ", {"student_revision": fields, "reference": fields},
         {s: {m: sorted(v) if isinstance(v, dict) else v for m, v in e.items()} for s, e in got["sources"].items()})


def m8_summary(c: Checks, d: Drive, plans: list | None = None) -> None:
    """source 別の有効母数と中央値（§9.12）。plans は、その試験で READY になった答案の計画。"""
    plans = [PLAN[d.name]] if plans is None else plans
    path = f"/exam-versions/{d.ev}/m8-summary"
    st, got = d.prof.get(path)
    c.eq(f"{d.name}: 参考集計の HTTP", 200, st)
    if st != 200:
        return
    m8_shape(c, d.name, got)
    st, page = d.prof.get(f"/ui/roster?exam={d.ev}")
    shown = m8_summary_rows(page)
    c.eq(f"{d.name}: 教授の一覧の参考集計は source×指標の4行だけ", 4, len(shown))
    for source in ("student_revision", "reference"):
        for metric in ("format_gap", "delta"):
            values = [expected_m8(p)[metric] for p in plans if p["source"] == source]
            want = [len(values), ratio(median(values))]
            s = got["sources"][source][metric]
            c.eq(f"{d.name}: {source} の {metric}（n・中央値）", want, [s["n"], ratio(val(s["median"]))])
            c.eq(f"{d.name}: 画面の {source} の {metric}（n・中央値の表示）",
                 (str(want[0]), s["median"]["display"] if s["median"] else "—"), shown.get((source, metric)))
    st, _ = d.stu.get(path)
    c.eq(f"{d.name}: 学生は参考集計を読めない", 403, st)


def table_t1(b: Book, base: Drive, base2: Drive, src: Path) -> None:
    c = b.c["G6-T1"]
    a, z = base.pre_final, base2.grade()["current"]
    for k in ("p1", "p2", "total"):
        c.eq(f"同じ入力の2本で {k} が同じ（API キーなし）", ratio(val(a[k])), ratio(val(z[k])))
    c.eq("2本のマニフェストの SHA が同じ", *(frozen_facts(d)["key"]["manifest_sha"] for d in (base, base2)))
    # 1つだけ違う版の拒否。本物のサーバーに読ませる照合は g6_class.altered_materials が行う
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
    amend(b, [(base, PLAN["base"])], [base2])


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


def grade_rows(d: Drive) -> list[dict]:
    return d.s.q("SELECT * FROM grades WHERE attempt_id=? ORDER BY rowid", d.att)


def recalc_version(prof: Client, aid: str):
    """改訂の取得で返る版（ETag）。再計算の要求の数。"""
    st, _ = prof.get(f"/amendments/{aid}")
    return prof.etag if st == 200 else f"HTTP {st}"


def recalc_first(c: Checks, prof: Client, aid: str, shot) -> tuple[int, dict, str]:
    """初回の再計算（§8 の If-Match・X-Request-Id）。拒否する要求を先に送り、何も計算しないことを確かめる。

    shot は成績の行と通知の数を返す関数。返り値は初回の (HTTP, 応答, 要求 ID)。
    """
    path, before = f"/amendments/{aid}/recalc", shot()
    c.eq("再計算の前の版は 0（GET の ETag）", "0", recalc_version(prof, aid))
    for label, kw, want in (("If-Match がない", {}, 422), ("X-Request-Id が空", {"rev": 0, "rid": " "}, 422),
                            ("版が先へ進みすぎている", {"rev": 1}, 409)):
        st, _ = prof.post(path, **kw)
        c.eq(f"{label}再計算は拒否し、成績の行と通知を増やさない", [want, before], [st, shot()])
    rid = f"g6-recalc-{uuid.uuid4().hex}"
    st, rec = prof.post(path, rev=0, rid=rid)
    return st, rec if isinstance(rec, dict) else {}, rid


def recalc_again(c: Checks, prof: Client, aid: str, shot, first: dict, rid: str) -> None:
    """初回のあとの、同じ要求の再送・古い版・新しい要求での再試行を区別する。どれも成績の行と通知を増やさない。"""
    path, before = f"/amendments/{aid}/recalc", shot()
    c.eq("初回の再計算のあとの版は 1", "1", recalc_version(prof, aid))
    st, again = prof.post(path, rev=0, rid=rid)
    c.eq("同じ要求 ID の再送は、版が古くても初回と同じ応答", [200, first], [st, again])
    c.eq("同じ要求 ID の再送で、成績の行・通知・版が変わらない", [before, "1"], [shot(), recalc_version(prof, aid)])
    st, _ = prof.post(path, rev=0)
    c.eq("新しい要求 ID でも、古い版なら 409", 409, st)
    c.eq("古い版の拒否で、成績の行・通知・版が変わらない", [before, "1"], [shot(), recalc_version(prof, aid)])
    st, retry = prof.post(path, rev=1)
    retry = retry if isinstance(retry, dict) else {}
    c.eq("新しい要求 ID と今の版の再試行は通り、完了のまま", [200, True, True], [st, retry.get("complete"), not retry.get("failed")])
    c.eq("再試行で成績の行と通知は増えず、版だけが 2 になる", [before, "2"], [shot(), recalc_version(prof, aid)])


def amend(b: Book, members: list, others: list) -> None:
    """FINAL のあとの別解追記。鍵の置き換えなので、A1 を選んでいた人は上がり、選ばなかった人は下がることもある。

    members は同じ試験の全員（Drive, 計画）。others は別の試験の答案で、何も変わらないことを確かめる。
    """
    c = b.c["G6-T1"]
    d = members[0][0]
    keys = sorted(C2_KEYS["change"] + ["A1"])
    old = {m.att: grade_rows(m) for m, _ in members}
    m9 = {m.att: m9_category(m) for m, _ in members}
    foreign = [grade_rows(o) for o in others]
    body = {"item_id": "M5:C2", "new_acceptance": {"change_keys": keys, "keep_keys": C2_KEYS["keep"]},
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

    def shot():
        return [d.s.n("grades"), *(len(m.stu.get(m.a("amendments"))[1].get("notices", [])) for m, _ in members)]

    st, rec, rid = recalc_first(c, d.prof, aid, shot)
    c.true(f"再計算が全該当者（{len(members)} 件）で終わる", st == 200 and rec.get("complete") is True and not rec.get("failed")
           and sorted(r["attempt_id"] for r in rec.get("results", [])) == sorted(old), f"HTTP {st} {common.cell(rec, 300)}")
    for m, plan in members:
        rows, was = grade_rows(m), old[m.att]
        c.eq(f"{m.name}: 旧版の成績の行は変わらない", was, rows[: len(was)])
        if not c.eq(f"{m.name}: 新しい成績の行は1つ", len(was) + 1, len(rows)):
            continue
        before, after = (ratio(val(json.loads(r["components_json"])["total"])) for r in rows[-2:])
        c.eq(f"{m.name}: 追記の前とあとの総点", [ratio(expected_points(plan, k)["total"]) for k in (None, keys)], [before, after])
        c.eq(f"{m.name}: M9 の区分は追記で変わらない", m9[m.att], m9_category(m))
        st, n = m.stu.get(m.a("amendments"))
        c.true(f"{m.name}: 本人に通知が1件届く（点が同じ人にも）", st == 200 and len(n.get("notices", [])) == 1, common.cell(n, 300))
    recalc_again(c, d.prof, aid, shot, rec, rid)
    c.eq("別の試験の答案の成績は変わらない", foreign, [grade_rows(o) for o in others])


def table_t2(b: Book, src: Path, drives: dict) -> None:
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
    # 2件以上の中央値・source の混在・後続のバッチは g6_class.classroom、適格0の流れは g6_class.no_card が HTTP で確かめる
    c.eq("締切のときに未 READY の答案は対象外", ["excluded"], base2.early["category"])
    c.true("対象外の理由が残る", bool(base2.early["reason"]), base2.early["reason"])
    from n1.change import eligibility
    mat = src / "materials"
    cards_all = {n: json.loads((mat / f"cards/{n}.json").read_text("utf-8")) for n in ("C1", "C2", "C6")}
    ledger = json.loads((mat / "ledger/teacher-ledger.json").read_text("utf-8"))
    none = {k: {**v, "eligibility": {**v["eligibility"], "eligible": False}} for k, v in cards_all.items()}
    c.eq("適格なカードが0件なら選ばない", None, eligibility.select_card(none, ledger, {}))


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
        seen = {}
        for label in ("API", "画面"):
            d = Drive(srv, student, "no-podman" + ("" if label == "API" else "-ui"), None)
            d.author()
            before, body = d.state, student.body("P1", "p1")
            if label == "API":
                st, _ = d.stu.post(d.a("freeze"), body, rev=d.rev)
            else:
                name, text = next(iter(body["test_files"].items()))
                st, _ = d.stu.post(f"/ui/attempts/{d.att}/freeze", form={
                    "request_id": uuid.uuid4().hex, "revision": str(d.rev), "code": body["code_files"]["library_submission.py"],
                    "test_name_1": name, "test_body_1": text})
            seen[label] = {
                "http": st, "before": before, "after": d.state,
                "contract": None if st >= 400 else next((s["value"] for s in d.grade()["current"]["slots"] if s["slot_id"] == "P1-CONTRACT"), None),
                "runs": srv.q("SELECT purpose, status FROM runs WHERE attempt_id=?", d.att),
                "outcomes": srv.q("SELECT rc.outcome, rc.verdict, COUNT(*) AS n FROM run_cases rc JOIN runs r USING(run_id)"
                                  " WHERE r.attempt_id=? GROUP BY rc.outcome, rc.verdict", d.att)}
            not_isolated(c, label, seen[label])
        c.eq("隔離できないとき成績の行は0件", 0, srv.n("grades"))
        b.facts["no_podman"] = seen
    finally:
        srv.stop()
        b.logs.extend(srv.log)
        b.servers.append(srv)
    # 資源超過
    probe = drives["probe"]
    runs, cases, passed = p2_code_results(probe.s.q, probe.att)
    probe.facts["overrun"] = {"runs": runs, "cases": cases, "state": probe.state}
    c.true("無限ループのコードの P2 契約・F2P・P2P の Run が、それぞれ資源の上限で打ち切られた（起動の失敗ではない）", over_limit(runs, cases), probe.facts["overrun"])
    c.eq("無限ループのコードで合格の件は0", 0, passed)
    c.eq("無限ループの答案に成績の行がない", 0, probe.s.n("grades", "attempt_id=?", probe.att))
    save_failure(b, src, tmp, student, image)
    generation_failure(b, src, tmp, student, image)
    # 名前。デモの利用者は、役割を表す決まった2つの名前だけを持つ
    base = drives["base"]
    people = base.s.q("SELECT DISTINCT display_name, role, auth_kind FROM users ORDER BY role")
    c.eq("デモの利用者の名前は、役割を表す架空の2つだけ", [
        {"display_name": "Demo Professor", "role": "professor", "auth_kind": "demo"},
        {"display_name": "Demo Student", "role": "student", "auth_kind": "demo"}], people)
    st, roster = base.prof.get("/ui/roster")
    others = [d.att for n, d in drives.items() if n != "base"]
    c.true("教授の一覧に他の訪問者の答案が出ない", st == 200 and base.att in roster and not any(o in roster for o in others), f"HTTP {st}")


LIMIT_OUTCOMES = {"case_timeout", "case_memory", "case_output_limit"}
LIMIT_CAUSE = re.compile(r"\bcause=(cpu|wall|memory|output|pids)\b")


def p2_code_results(q, att: str) -> tuple[list[dict], list[dict], int]:
    """P2 の凍結版の契約の Run、その終わり方ごとの件数、合格の件数。P1 の凍結版に付いた p2_contract の Run は数えない。"""
    where = (" FROM runs r JOIN snapshots s ON s.snapshot_id=r.snapshot_id{} WHERE r.attempt_id=? AND s.phase='P2'"
             " AND r.purpose IN ('p2_contract','f2p','p2p')")
    cases = where.format(" JOIN run_cases rc ON rc.run_id=r.run_id")
    runs = [{**r, "result_json": None, "infra_reason": json.loads(r["result_json"]).get("infra_reason")}
            for r in q("SELECT r.run_id, r.purpose, r.status, r.result_json" + where.format(""), att)]
    return (runs, q("SELECT rc.run_id, rc.outcome, COUNT(*) AS n" + cases + " GROUP BY rc.run_id, rc.outcome", att),
            q("SELECT COUNT(*) AS n" + cases + " AND rc.verdict='pass'", att)[0]["n"])


def over_limit(runs: list[dict], cases: list[dict]) -> bool:
    """P2 契約・F2P・P2P の Run がそろい、そのどれもが資源の上限で終わったか。

    Run ごとに、全ケースが上限で打ち切られたか、Run の終了原因が上限で、完了したケースが無いことを求める。
    イメージや harness の起動の失敗（cause=infra など）と、原因の分からない終わり方は数えない。
    """
    def stopped(run: dict) -> bool:
        outcomes = {x["outcome"] for x in cases if x["run_id"] == run["run_id"] and x["n"]}
        if LIMIT_CAUSE.search(run["infra_reason"] or ""):
            return "completed" not in outcomes
        return run["status"] == "ok" and bool(outcomes) and outcomes <= LIMIT_OUTCOMES

    return {r["purpose"] for r in runs} == {"p2_contract", "f2p", "p2p"} and all(map(stopped, runs))


def not_isolated(c: Checks, label: str, s: dict) -> None:
    """隔離できないとき、凍結の要求は受け付け、コードは動かさず、契約の点を保留にすること（interfaces §9.6・§9.15）。

    要求を断る実装は、利用者が決めた読み方と違うので合格にしない。
    """
    c.true(f"隔離できないときも、凍結の要求は受け付ける（{label}）", s["http"] < 400, f"HTTP {s['http']}")
    c.true(f"隔離できないとき、動いたケースも合格のケースもない（{label}）",
           all(x["outcome"] == "missing" and x["verdict"] != "pass" for x in s["outcomes"] if x["n"]), s["outcomes"])
    if s["http"] >= 400:
        c.eq(f"隔離できないとき、断られた答案の状態は進まない（{label}）", s["before"], s["after"])
        c.true(f"隔離できないとき、ok の Run はない（{label}）", all(r["status"] == "infra_error" for r in s["runs"]), s["runs"])
        return
    c.eq(f"隔離できないとき、凍結の要求で状態が FROZEN になる（{label}）", "FROZEN", s["after"])
    c.eq(f"隔離できないとき、Run は P1 契約の infra_error だけ（{label}）", [{"purpose": "p1_contract", "status": "infra_error"}], s["runs"])
    v = s["contract"]
    c.true(f"隔離できないとき、契約の点は保留（0 にも満点にもしない）（{label}）",
           isinstance(v, dict) and bool(v.get("pending")) and "num" not in v, v)


def generation_failure(b: Book, src: Path, tmp: Path, student: Student, image: str) -> None:
    """保存済みの生成物を読めない構成で、生成の失敗が権限も成績も生まないこと。"""
    c = b.c["G6-T7"]
    empty = tmp / "empty-replay"
    empty.mkdir()
    srv = Server(src, tmp / "no-generation", image, extra_env={"N1_REPLAY_DIR": str(empty)})
    try:
        d = Drive(srv, student, "no-generation", None)
        d.author()

        def shot():
            return [d.state, d.rev, *(srv.n(t) for t in ("generation_artifacts", "snapshots", "runs", "grades"))]

        before = shot()
        spec = json.loads((src / "materials/fixtures/dev/spec-1.json").read_text("utf-8"))
        st, p = d.stu.post(d.a("generate"), {"spec": spec}, rev=d.rev)
        c.true("生成できないときは失敗を返す（HTTP 5xx）", 500 <= st < 600, f"HTTP {st} {common.cell(p, 200)}")
        c.eq("生成の失敗で、状態・版・生成物・Run・成績が増えない", before, shot())
        st, _ = d.stu.get(d.a("change"))
        c.true("生成の失敗のあとも、公開前の変更カードは読めない", st in (403, 404, 409), f"HTTP {st}")
    finally:
        srv.stop()
        b.logs.extend(srv.log)
        b.servers.append(srv)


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
        before_m9(b.c["G6-FLOW"], d)  # 締切のときに未 READY で「対象外」になった答案。次のバッチまで確定できない
        section(b, "G6-FLOW", "base2 の対象外の答案の読了の照合", readings_of(b, d).refused, "対象外のあいだ")
        return d, None
    d.pre_final = d.grade()["current"]
    return d, finish_drive(b, d, probe=probe)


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


def probe_p1_side(c: Checks, d: Drive, image: str) -> None:
    """P2 のコードが無限ループでも、P1 側の Run は P1 の凍結版のコードを動かすので ok になること。"""
    f = frozen_facts(d)
    p1_side_link(c, d.name, f["runs"], f["snaps"], d.ev, image)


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
    """Run ごとの case_timeout と infra_error。わざと起こした分（無限ループの答案、隔離できないサーバー）は印を付けて分ける。

    無限ループの答案でも、P1 の凍結版に付いた p2_contract の Run は正しいコードを動かすので、ふつうの Run に数える。
    DB の case_timeout は再実行のあとの結果なので、初回の時間切れと再実行で直った件数は監督記録から取る。
    """
    names = {d.att: n for n, d in drives.items()}
    out = []
    for s in servers:
        for r in s.q("SELECT r.run_id, r.attempt_id, r.purpose, s.phase, r.status, r.result_json, COUNT(rc.case_id) AS cases,"
                     " COALESCE(SUM(rc.outcome='case_timeout'),0) AS case_timeout FROM runs r LEFT JOIN run_cases rc USING(run_id)"
                     " LEFT JOIN snapshots s ON s.snapshot_id=r.snapshot_id GROUP BY r.run_id ORDER BY r.rowid"):
            name = names.get(r["attempt_id"], "？")
            out.append({"server": s.data.name, "drive": name, "run_id": r["run_id"], "purpose": r["purpose"],
                        "phase": r["phase"], "status": r["status"], "cases": r["cases"], "case_timeout": r["case_timeout"],
                        **first_timeouts(s.data / "runner" / "runs" / r["run_id"] / "supervisor.json", r["run_id"], r["case_timeout"]),
                        "infra_reason": json.loads(r["result_json"]).get("infra_reason"),
                        "deliberate": s.data.name in ("no-podman", "wrong-image")
                        or name == "probe" and r["purpose"] in P2_CODE_RUNS and r["phase"] != "P1"})
    return out


def first_timeouts(path: Path, run_id: str, final: int) -> dict:
    """監督記録から、初回の時間切れの件数と、再実行で直った（完了した）件数を取る。final は DB に残った時間切れの件数。

    読めない記録と、DB と合わない記録は、0件とせず None にして理由を残す。
    """
    try:
        doc = json.loads(path.read_text("utf-8"))
        if doc["run_id"] != run_id:
            raise ValueError("別の Run の記録")
        retry = doc["retry"]
        if retry is None:  # 時間切れがないか、初回が infra_error なので、再実行していない
            return {"first_timeout": final, "recovered": 0, "record_error": None}
        first = [k for k, v in retry["first_outcomes"].items() if v == "case_timeout"]
        # 再実行が ok で終わったときだけ、その結果が採用される
        second = retry["second_outcomes"] if retry["enabled"] and retry["second_status"] == "ok" else {}
        if sum(second.get(k, "case_timeout") == "case_timeout" for k in first) != final:
            raise ValueError("DB の時間切れの件数と合わない")
        return {"first_timeout": len(first), "recovered": sum(second.get(k) == "completed" for k in first), "record_error": None}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        why = type(exc).__name__ if isinstance(exc, OSError) else f"{type(exc).__name__}: {exc}"
        return {"first_timeout": None, "recovered": None, "record_error": why}


def retry_counts(runs: list[dict]) -> dict:
    """初回の時間切れ、再実行で直った件数、監督記録を読めなかった Run の数。読めなかった分は件数に入っていない。"""
    read = [r for r in runs if r["record_error"] is None]
    return {"first_timeout": sum(r["first_timeout"] for r in read), "recovered": sum(r["recovered"] for r in read),
            "unread_runs": len(runs) - len(read)}


def trouble_table(runs: list[dict]) -> list[str]:
    rows = []
    for deliberate, label in ((False, "ふつうの Run"), (True, "わざと起こした Run")):
        part = [r for r in runs if r["deliberate"] == deliberate]
        rows.append([label, len(part), sum(r["case_timeout"] > 0 for r in part), sum(r["case_timeout"] for r in part),
                     sum(r["status"] == "infra_error" for r in part), *retry_counts(part).values()])
    bad = [r for r in runs if r["case_timeout"] or r["status"] == "infra_error" or r["first_timeout"] or r["record_error"]]
    keys = ("server", "drive", "purpose", "phase", "status", "cases", "case_timeout", "infra_reason", "deliberate", "run_id")
    return [*common.table(["区分", "Run", "時間切れのある Run", "case_timeout の件数", "infra_error の Run", "初回の時間切れ",
                           "再実行で直った件数", "監督記録を読めない Run"], rows), "",
            "case_timeout は再実行のあとに残った件数。初回の時間切れと再実行で直った件数に、監督記録を読めない Run の分は入っていない。", "",
            *common.table(["サーバー", "答案", "目的", "凍結版", "状態", "件数", "case_timeout", "infra の理由", "わざと", "Run",
                           "初回の時間切れ", "再実行で直った"],
                          [[r[k] for k in keys] + ([f"読めない（{r['record_error']}）"] * 2 if r["record_error"]
                                                   else [r["first_timeout"], r["recovered"]]) for r in bad])]


def fixed_image(name: str, digest: str) -> str:
    """名前が固定の Image ID を指すことを、実行の前に確かめる。違えば始めない。"""
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise common.Refuse("--image-digest は sha256: と64桁の16進数で渡す")
    got = common.image_id(name)
    if got != digest:
        raise common.Refuse(f"{name} の Image ID が固定の値と違う（固定 {digest}、実際 {got}）")
    return digest


def trouble_counts(runs: list[dict]) -> dict:
    return {"runs": len(runs), "case_timeout": sum(r["case_timeout"] for r in runs),
            "infra_error": sum(r["status"] == "infra_error" for r in runs)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    common.add_common_args(ap)
    ap.add_argument("--image", default="localhost/n1-worker:d3", help="固定の Image ID を指していることを確かめるための名前")
    ap.add_argument("--image-digest", required=True, help="固定した worker の Image ID（sha256:...）")
    ap.add_argument("--human", type=Path, help="人が確かめた行の記録（JSON）")
    args = ap.parse_args()
    common.check_outputs(args)
    meta = common.pin_candidate(args.src, args.candidate)
    image = fixed_image(args.image, args.image_digest)
    # タグは途中で付け替えられるので、起動には使わない。どのサーバーにも固定の ID を渡す
    worker = image.removeprefix("sha256:")
    import g6_class  # noqa: PLC0415  g6 を読み込む側なので、ここで読む
    tmp = Path(tempfile.mkdtemp(prefix="n1-l7-g6-", dir="/tmp"))
    common.use_product(args.src, tmp / "self")
    meta.update(image=args.image, image_digest=image, points_default=DEFAULT_POINTS, points_example=EXAMPLE_POINTS,
                data_dir=str(tmp))
    res = common.Result("G6", args.mode, meta, list(ROWS))
    res.pre.eq("worker の Image ID", args.image_digest, image)
    b = Book()
    b.logs, b.servers, b.facts = [], [], {}
    drives: dict[str, Drive] = {}
    comps: dict[str, dict] = {}
    student = Student(args.src)
    srv = section(b, "G6-FLOW", "サーバーの起動", Server, args.src, tmp / "main", worker)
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
                section(b, "G6-FLOW", "probe の P1 側の Run の照合", probe_p1_side, b.c["G6-FLOW"], got, args.image_digest)
            if "base" in drives:
                section(b, "G6-FLOW", "base の通しの照合", flow_checks, b, res, srv, drives["base"], comps["base"], args.image_digest)
                section(b, "G6-FLOW", "base の D3 の照合", maintained, b.c["G6-FLOW"], drives["base"])
                section(b, "G6-FLOW", "base の P1 側の Run の表示の照合", screens_hide_p1_side, b.c["G6-FLOW"], drives["base"], "確定のあと")
                section(b, "G6-FLOW", "base の教授の Run の一覧の照合", staff_sees_p1_side, b.c["G6-FLOW"], drives["base"])
            if "nega" in drives:
                section(b, "G6-T3", "負例a の照合", table_negative, b, "G6-T3", drives["nega"], PLAN["nega"], comps["nega"],
                        {"p1": 36, "p2": 27, "gap": "20", "delta": "-45", "m9": "flag"})
            if "negb" in drives:
                section(b, "G6-T4", "負例b の照合", table_negative, b, "G6-T4", drives["negb"], PLAN["negb"], comps["negb"],
                        {"p1": 32, "p2": 48, "gap": "20", "delta": "0", "m9": "sample_pool"})
            section(b, "G6-T2", "附表2 の照合", lambda: table_t2(b, args.src, drives))
            section(b, "G6-TICKET", "変更票の表示の照合", lambda: ticket_views(b, drives["base"], drives["nega"]))
            section(b, "G6-T5", "附表5 の照合", lambda: table_t5(b, drives["base"], drives["nega"]))
            section(b, "G6-T6", "附表6 の照合", lambda: table_t6(b, drives["base"], drives["nega"], drives["probe"]))
            section(b, "G6-T1", "附表1 の照合", lambda: table_t1(b, drives["base"], drives["base2"], args.src))
            print(common.now_jst(), "別サーバーの試験", flush=True)
            section(b, "G6-T7", "附表7 の照合", lambda: table_t7(b, args.src, tmp, student, worker, drives))
            section(b, "G6-T1", "イメージの不一致", lambda: table_image(b, args.src, tmp, student))
            section(b, "G6-T1", "改変した教材", g6_class.altered_materials, b, args, tmp, worker)
            section(b, "G6-T2", "適格0件の試験", g6_class.no_card, b, args, tmp, student, worker)
            print(common.now_jst(), "複数人の授業", flush=True)
            section(b, "G6-T2", "複数人の授業", g6_class.classroom, b, args, tmp, student, worker, drives)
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
    res.extra = {"drives": {n: d.facts for n, d in drives.items()}, "facts": b.facts, "runs": troubles,
                 "retries": retry_counts(troubles), "http_log": b.logs}
    doc = res.finish(trouble_counts(troubles))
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
    import g6  # g6_class が読む g6 と同じものを使う（__main__ との二重化で例外の型や計画がずれるのを防ぐ）
    sys.exit(g6.main())
