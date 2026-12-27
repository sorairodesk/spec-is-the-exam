"""契約実行をアプリの流れにつなぐサービス（interfaces §9.6）。

    contract_run(conn, *, attempt_id, snapshot_id, purpose, runner=None) -> RunRecord

1. 読むだけの段：snapshot・Attempt・承認済み ExamVersion を読み、同じ (snapshot_id, purpose) に
   status='ok' の行があればそれを返す（冪等）。
2. 準備：マニフェストの entries から、契約・ケース索引・台本・期待値を固定 commit で読み、
   各資産の sha256 をマニフェストの値と照合する。snapshot の code の tree を証拠 Git から読む。
3. 実行：runner（podman か fake）で Run を 1 つ動かす。この間 DB の書き込み取引を持たない。
4. 記録：BEGIN IMMEDIATE で runs・run_cases を書く。取引の中で ok の行を見つけたら（並行の呼び出し）、
   書かずにその行を返す。

直前の Run が infra_error なら、同じ版・同じ入力で新しい Run を作り直す（retry_of に旧 run_id を残す）。
学生コードはホストで import も exec もしない。バイト列のまま runner に渡す。

purpose と実行するケース：
- p1_contract：索引の p1_contract（採点 22 件＋前提検証 8 件）。
- p2_contract：ExamVersion の selected_card のスイート（F2P と P2P の全件）。
- f2p・p2p：同じスイートのうち、目的が F2P・P2P のケース。
- mutation：索引の mutation スイートの全件（YES・NO・WITNESS）。code_files（変異版や原版のコード）が必須で、
  snapshot の tree の代わりにそれを実行する。snapshot は元になった提出（base_snapshot_id）として記録する。
  期待値は原版と変異版の 2 通りあるので、run_cases.verdict は書かない（判定は L4 が行う）。

冪等のキーは (snapshot_id, purpose, 実行したコードの tree SHA)。mutation 以外では tree は snapshot の code_sha。

点の読み出し（L5 向け）：result_json の scoring に、マニフェストの索引から決めた採点対象・前提の件数と
合格件数を残す。run_score(record) と contract_scores(conn, attempt_id) で読む。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

from n1.contracts import (RUN_PHASES, RUN_PURPOSES, RUNNER_MODES, CaseResult, InvalidRequest, NotFound, RunResult,
                          StateConflict, StepObservation)
from n1.core import canonical, db, evidence, manifest as manifest_mod
from n1.core.db import new_id
from n1.core.evidence import EvidenceError, EvidenceStore

from . import remote, supervisor
from .compare import CaseVerdict
from .suite import SuiteCase, expected_ref, score

PURPOSES = RUN_PURPOSES
CODE_ROLES = ("original", "mutant")
CONTRACT_ITEM = "public/library_contract.py"
INDEX_ITEM = "cases/index.json"
# worker が受け取れるパス（runner/harness/main.py の FILE_RE と同じ）。/ 区切りの相対パスで、
# フォルダもファイルも import できる名前。フォルダは 8 段まで（interfaces §9.8）
_CODE_FILE = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]{0,63}/){0,8}[A-Za-z_][A-Za-z0-9_]{0,63}\.py$")
_HEX40 = re.compile(r"^[0-9a-f]{40}$")
_HEX64 = re.compile(r"^(sha256:)?([0-9a-f]{64})$")


# ---------------------------------------------------------------- 実行器

class Runner(Protocol):
    """Run を 1 つ動かし、監督側で照合した結果を返す。"""

    name: str

    def run(self, *, code_files: dict[str, bytes], cases: list[SuiteCase], limits_id: str,
            run_meta: supervisor.RunMeta, contract: bytes, image_digest: str
            ) -> tuple[RunResult, dict[str, CaseVerdict]]: ...


class PodmanRunner:
    """隔離 worker（podman）で動かす。イメージはマニフェストの image_digest（Image ID）で指す。

    環境変数 N1_RUNNER_SOCKET があれば、podman をこのプロセスでは呼ばず、そのソケットで待つ
    別プロセスの実行器（n1.runner.remote）に Run を頼む。

    data_dir はアプリのデータディレクトリ（serve --data）。このプロセスで podman を呼ぶとき、監督記録を
    その下の runs/ に置く（環境変数 N1_DATA_DIR があればそちらが優先）。実行器に頼むときは渡さず、
    置き場所は実行器の側（--data か N1_DATA_DIR）で決める。
    """

    name = "podman"

    def __init__(self, data_dir: str | Path | None = None, retry_timeouts: bool = True):
        self.data_dir = data_dir
        self.retry_timeouts = retry_timeouts  # False は検収用（時間切れのケースを再実行しない）

    def run(self, *, code_files, cases, limits_id, run_meta, contract, image_digest):
        m = _HEX64.match(image_digest or "")
        if m is None:
            raise InvalidRequest("マニフェストの runner.image_digest が sha256 の Image ID ではない")
        kwargs = dict(code_files=code_files, case_scripts=[c.script for c in cases], limits_id=limits_id,
                      run_meta=run_meta, contract=contract, image=m.group(2))
        if not self.retry_timeouts:
            kwargs["retry_timeouts"] = False
        sock = remote.socket_path()
        if sock:
            res = remote.run_cases(sock, **kwargs)
        else:
            res = supervisor.run_cases(**kwargs, data_dir=self.data_dir)
        return res, score(res, cases)


_mode_lock = threading.Lock()
_default_mode = "fake"


def configure(mode: str) -> None:
    """runner=None のときの実行器を決める。アプリの起動時に Config.runner_mode を渡す。

    呼ばれていなければ fake（Config の dataclass の既定と同じ）。
    """
    global _default_mode
    if mode not in RUNNER_MODES:
        raise ValueError("runner_mode は %s のどれか: %r" % (RUNNER_MODES, mode))
    with _mode_lock:
        _default_mode = mode


def current_mode() -> str:
    return _default_mode


def make_runner(runner: Any = None, *, data_dir: str | Path | None = None) -> Runner:
    """None なら configure した方式、文字列なら "podman"・"fake"、それ以外は実行器そのもの。

    data_dir は "podman" のときの監督記録の置き場所（PodmanRunner を参照）。
    """
    if runner is None:
        runner = _default_mode
    if runner == "podman":
        return PodmanRunner(data_dir)
    if runner == "fake":
        from .fake import FakeRunner
        return FakeRunner()
    if isinstance(runner, str):
        raise ValueError("runner_mode は %s のどれか: %r" % (RUNNER_MODES, runner))
    return runner


# ---------------------------------------------------------------- 記録

@dataclass(frozen=True)
class CaseRecord:
    case_id: str
    outcome: str
    verdict: str | None
    observation: dict


@dataclass(frozen=True)
class RunRecord:
    """runs の 1 行と、その run_cases（interfaces §9.6）。n1.contracts に無いのでここに置く。"""

    run_id: str
    exam_version_id: str
    attempt_id: str | None
    snapshot_id: str | None
    purpose: str
    phase: str | None
    status: str
    contract_tests_sha: str | None
    scorer_commit: str | None
    image_digest: str | None
    ruleset_version: str | None
    dictionary_version: str | None
    answer_key_version: str | None
    fixture_id: str | None
    limits_id: str | None
    result: dict
    cases: tuple[CaseRecord, ...] = field(default=())
    created_at_utc: str | None = None

    @property
    def runner(self) -> str | None:
        return self.result.get("runner")

    @property
    def infra_reason(self) -> str | None:
        return self.result.get("infra_reason")

    @property
    def code_sha(self) -> str | None:
        """実行したコードの tree SHA（mutation では渡した code_files の tree）。"""
        return self.result.get("code_sha")

    def to_run_result(self, case_ids: list[str] | None = None) -> RunResult:
        """記録から RunResult を組み立て直す（L4 の adapter 用）。case_ids を渡せばその順で、その分だけ。"""
        by_id = {c.case_id: c for c in self.cases}
        wanted = list(by_id) if case_ids is None else case_ids
        out = []
        for cid in wanted:
            c = by_id.get(cid)
            if c is None or (c.outcome == "missing" and not c.observation.get("request_nonce")):
                continue  # Run に観測がないケースは、run_cases と同じく RunResult からも欠ける
            o = c.observation
            out.append(CaseResult(
                cid, o.get("request_nonce", ""), c.outcome,
                tuple(StepObservation(s["index"], s["kind"], s.get("value"), s.get("exception"))
                      for s in o.get("steps", [])),
                o.get("stdout_ref"), o.get("stderr_ref"), o.get("wall_ms", 0)))
        r = self.result
        return RunResult(self.run_id, r.get("schema", "n1.run/v1"), self.status, r.get("infra_reason"),
                         r.get("image_digest") or "", r.get("limits_id") or self.limits_id or "", tuple(out),
                         r.get("started_at_utc") or "", r.get("ended_at_utc") or "", r.get("supervisor_log_ref") or "")


@dataclass(frozen=True)
class RunScore:
    """1 つの Run の点の材料。分母はマニフェストの索引から決めた件数（Run に無いケースは不合格）。

    - p1_contract：scored は採点対象 22 件、precondition は前提検証 8 件。
    - f2p・p2p：scored はスイートの F2P・P2P の件数。precondition は 0。
    - p2_contract：scored はスイート全件。groups に F2P・P2P の内訳。
    """

    purpose: str
    run_id: str
    scored_total: int
    scored_pass: int
    precondition_total: int
    precondition_pass: int
    groups: Mapping[str, Mapping[str, int]] = field(default_factory=dict)


def run_score(record: RunRecord) -> RunScore | None:
    """ok の Run の点の材料。infra_error と mutation は None。"""
    s = record.result.get("scoring")
    if record.status != "ok" or not s:
        return None
    return RunScore(record.purpose, record.run_id, s["scored_total"], s["scored_pass"], s["precondition_total"],
                    s["precondition_pass"], s.get("groups", {}))


def _record_from_row(conn: sqlite3.Connection, row: sqlite3.Row) -> RunRecord:
    cases = tuple(
        CaseRecord(r["case_id"], r["outcome"], r["verdict"], json.loads(r["observation_json"]))
        for r in conn.execute("SELECT case_id, outcome, verdict, observation_json FROM run_cases"
                              " WHERE run_id=? ORDER BY rowid", (row["run_id"],))
    )
    return RunRecord(
        run_id=row["run_id"], exam_version_id=row["exam_version_id"], attempt_id=row["attempt_id"],
        snapshot_id=row["snapshot_id"], purpose=row["purpose"], phase=row["phase"], status=row["status"],
        contract_tests_sha=row["contract_tests_sha"], scorer_commit=row["scorer_commit"],
        image_digest=row["image_digest"], ruleset_version=row["ruleset_version"],
        dictionary_version=row["dictionary_version"], answer_key_version=row["answer_key_version"],
        fixture_id=row["fixture_id"], limits_id=row["limits_id"], result=json.loads(row["result_json"]),
        cases=cases, created_at_utc=row["created_at_utc"],
    )


def get_run(conn: sqlite3.Connection, run_id: str) -> RunRecord:
    row = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
    if row is None:
        raise NotFound("Run が見つからない")
    return _record_from_row(conn, row)


_KEY_WHERE = "snapshot_id=? AND purpose=? AND json_extract(result_json, '$.code_sha')=?"
# ケースを絞った Run は、絞った集合ごとに別の Run にする。全件の Run（この欄がない古い行も）は ""
_CASE_SET_WHERE = " AND coalesce(json_extract(result_json, '$.case_set_sha256'), '')=?"


def _key(snapshot_id: str, purpose: str, code_sha: str, case_set: str | None) -> tuple[str, tuple]:
    if case_set is None:
        return _KEY_WHERE, (snapshot_id, purpose, code_sha)
    return _KEY_WHERE + _CASE_SET_WHERE, (snapshot_id, purpose, code_sha, case_set)


def _ok_row(conn: sqlite3.Connection, snapshot_id: str, purpose: str, code_sha: str,
            case_set: str | None = None) -> sqlite3.Row | None:
    """case_set を省くと、ケースの集合を問わない（latest_run 用）。"""
    where, args = _key(snapshot_id, purpose, code_sha, case_set)
    return conn.execute("SELECT * FROM runs WHERE " + where + " AND status='ok' ORDER BY rowid LIMIT 1",
                        args).fetchone()


def _last_row(conn: sqlite3.Connection, snapshot_id: str, purpose: str, code_sha: str | None,
              case_set: str | None = None) -> sqlite3.Row | None:
    if code_sha is None:
        return conn.execute("SELECT * FROM runs WHERE snapshot_id=? AND purpose=? ORDER BY rowid DESC LIMIT 1",
                            (snapshot_id, purpose)).fetchone()
    where, args = _key(snapshot_id, purpose, code_sha, case_set)
    return conn.execute("SELECT * FROM runs WHERE " + where + " ORDER BY rowid DESC LIMIT 1", args).fetchone()


def latest_run(conn: sqlite3.Connection, snapshot_id: str, purpose: str, code_sha: str | None = None
               ) -> RunRecord | None:
    """(snapshot_id, purpose) の Run。ok の行があればその最初の行、なければ最新の行。

    mutation のように 1 つの snapshot に複数のコードがあるときは code_sha（tree SHA）で絞る。
    code_sha を省くと、mutation 以外では snapshot の code_sha を使う。
    """
    if code_sha is None and purpose != "mutation":
        snap = conn.execute("SELECT code_sha FROM snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
        code_sha = None if snap is None else snap["code_sha"]
    row = None
    if code_sha is not None:
        row = _ok_row(conn, snapshot_id, purpose, code_sha)
    else:
        row = conn.execute("SELECT * FROM runs WHERE snapshot_id=? AND purpose=? AND status='ok'"
                           " ORDER BY rowid DESC LIMIT 1", (snapshot_id, purpose)).fetchone()
    if row is None:
        row = _last_row(conn, snapshot_id, purpose, code_sha)
    return None if row is None else _record_from_row(conn, row)


def contract_scores(conn: sqlite3.Connection, attempt_id: str) -> dict[str, Any]:
    """Attempt の契約 Run から、機械の枠の材料を返す（L5 の MachineInputs の形）。

    {"p1_contract": {"passed", "denominator"}, "f2p": {...}, "p2p": {...}, "p1_run_id": str, "p2_run_id": str}
    P1 snapshot の ok の p1_contract Run から p1_contract を、P2 snapshot の ok の p2_contract Run の内訳
    （なければ f2p・p2p の Run）から f2p・p2p を作る。f2p_run_id・p2p_run_id も返し、両方が同じ Run なら
    p2_run_id も置く。Run が無い項目は入れない（L5 では未判定）。
    分母はマニフェストの索引の件数（p1_contract は前提検証を除く 22 件）。
    """
    out: dict[str, Any] = {}
    snaps = {r["phase"]: r["snapshot_id"] for r in
             conn.execute("SELECT phase, snapshot_id FROM snapshots WHERE attempt_id=?", (attempt_id,))}

    def ok_score(snapshot_id: str, purpose: str) -> RunScore | None:
        rec = latest_run(conn, snapshot_id, purpose)
        if rec is None or rec.attempt_id != attempt_id:
            return None
        return run_score(rec)

    if "P1" in snaps:
        sc = ok_score(snaps["P1"], "p1_contract")
        if sc is not None:
            out["p1_contract"] = {"passed": sc.scored_pass, "denominator": sc.scored_total}
            out["p1_run_id"] = sc.run_id
    if "P2" in snaps:
        whole = ok_score(snaps["P2"], "p2_contract")
        for purpose, group in (("f2p", "F2P"), ("p2p", "P2P")):
            g = whole.groups.get(group) if whole else None
            if g:
                out[purpose] = {"passed": g["pass"], "denominator": g["total"]}
                out[purpose + "_run_id"] = whole.run_id
                continue
            sc = ok_score(snaps["P2"], purpose)
            if sc is not None:
                out[purpose] = {"passed": sc.scored_pass, "denominator": sc.scored_total}
                out[purpose + "_run_id"] = sc.run_id
        # F2P と P2P が同じ Run（p2_contract）から来たときだけ p2_run_id を置く
        if out.get("f2p_run_id") and out.get("f2p_run_id") == out.get("p2p_run_id"):
            out["p2_run_id"] = out["f2p_run_id"]
    return out


# ---------------------------------------------------------------- 資産と証拠の読み出し

_resolvers: dict[tuple[str, str], manifest_mod.GitResolver] = {}
_resolvers_lock = threading.Lock()


def _resolver(repo: Path, commit: str) -> manifest_mod.GitResolver:
    key = (str(Path(repo).resolve()), commit)
    with _resolvers_lock:
        r = _resolvers.get(key)
        if r is None:
            r = manifest_mod.GitResolver(repo, commit)
            _resolvers[key] = r
        return r


class _Assets:
    """承認済みマニフェストの entries から資産を読み、sha256 を照合する。"""

    def __init__(self, manifest: Mapping, repo: Path):
        self.entries = {e["item_id"]: e for e in manifest.get("entries", []) if isinstance(e, Mapping)}
        self.repo = repo
        self.used: dict[str, str] = {}   # item_id -> sha256（contract_tests_sha の材料）

    def read(self, item_id: str) -> bytes:
        entry = self.entries.get(item_id)
        if entry is None:
            raise InvalidRequest("マニフェストに資産がない: %s" % item_id)
        parsed = manifest_mod.ref_path(entry.get("immutable_ref"))
        if parsed is None or parsed[0] is None:
            raise InvalidRequest("資産の参照が commit に固定されていない: %s" % item_id)
        data = _resolver(self.repo, parsed[0])(entry["immutable_ref"])
        if data is None:
            raise InvalidRequest("資産を読めない: %s" % entry["immutable_ref"])
        try:
            actual = manifest_mod.asset_sha256(data, entry.get("x_hash_basis", ""))
        except ValueError as exc:
            raise InvalidRequest("資産を検証できない: %s: %s" % (item_id, exc)) from exc
        if actual != entry.get("sha256"):
            raise InvalidRequest("資産の sha256 がマニフェストと一致しない: %s" % item_id)
        self.used[item_id] = actual
        return data

    def read_json(self, item_id: str) -> Any:
        return json.loads(self.read(item_id).decode("utf-8"))


def _cases_for(assets: _Assets, index: Mapping, purpose: str, card: str,
               only: frozenset[str] | None = None) -> tuple[str, list[SuiteCase]]:
    """スイートのケースを索引の順で返す。only を渡すと、その case_id だけ（索引にないものは InvalidRequest）。"""
    if purpose in ("p1_contract", "mutation"):
        suite_name = purpose
    else:
        suite_name = card.lower()
    entries = index.get("suites", {}).get(suite_name)
    if not isinstance(entries, list) or not entries:
        raise InvalidRequest("ケース索引にスイートがない: %s" % suite_name)
    if only is not None:
        outside = sorted(only - {e.get("case_id") for e in entries})
        if outside:
            raise InvalidRequest("ケース索引の %s スイートにないケース: %s" % (suite_name, ", ".join(outside)))
    want = {"f2p": "F2P", "p2p": "P2P"}.get(purpose)
    out = []
    for e in entries:
        if want is not None and e.get("purpose") != want:
            continue
        if only is not None and e.get("case_id") not in only:
            continue
        cid = e["case_id"]
        script = assets.read_json("cases/%s/%s.case.json" % (suite_name, cid))
        try:
            ref = expected_ref(e, suite_name, cid)
        except ValueError as exc:
            raise InvalidRequest("ケース索引の期待値の場所が不正: %s: %s" % (cid, exc)) from exc
        expected = assets.read_json(ref)
        if script.get("case_id") != cid or expected.get("case_id") != cid or script.get("purpose") != e.get("purpose"):
            raise InvalidRequest("索引と台本・期待値が食い違う: %s" % cid)
        out.append(SuiteCase(cid, e["purpose"], e.get("card"), script, expected))
    if not out:
        raise InvalidRequest("%s のケースが 0 件" % purpose)
    return suite_name, out


def evidence_store_for(conn: sqlite3.Connection) -> EvidenceStore:
    """DB と同じデータディレクトリの evidence.git（AppContext の置き方）。なければ evidence.configure の既定。"""
    for row in conn.execute("PRAGMA database_list").fetchall():
        if row[1] == "main" and row[2]:
            repo = Path(row[2]).parent / "evidence.git"
            if (repo / "HEAD").exists():
                return EvidenceStore(repo)
    configured = getattr(evidence, "_default", None)
    if configured is not None:
        return configured
    raise RuntimeError("証拠の Git が見つからない（store を渡すか evidence.configure を呼ぶ）")


def _git(store: EvidenceStore, *args: str, data: bytes | None = None) -> bytes:
    proc = subprocess.run(["git", "--git-dir", str(store.repo), *args], input=data, capture_output=True,
                          env=EvidenceStore._env(), check=False)
    if proc.returncode != 0:
        raise InvalidRequest("証拠の Git を読めない: %s" % proc.stderr.decode("utf-8", "replace").strip()[:200])
    return proc.stdout


def read_code_tree(store: EvidenceStore, tree_sha: str) -> tuple[dict[str, bytes], list[str]]:
    """code の tree の .py を、サブフォルダのものも相対パスのまま読む（interfaces §9.8）。

    worker が受け取れないパス（import できない名前、.py 以外）と、最上位の library_contract.py
    （公式の契約で置き換えるもの）は渡さず、skipped に返す。
    """
    if not isinstance(tree_sha, str) or not _HEX40.match(tree_sha):
        raise InvalidRequest("snapshot の code_sha が tree の SHA ではない")
    if _git(store, "cat-file", "-t", tree_sha).strip() != b"tree":
        raise InvalidRequest("snapshot の code_sha が tree ではない")
    files: dict[str, bytes] = {}
    skipped: list[str] = []
    for rec in _git(store, "ls-tree", "-r", "-z", tree_sha).split(b"\0"):
        if not rec:
            continue
        meta, raw = rec.split(b"\t", 1)
        _mode, kind, oid = meta.split()
        path = raw.decode("utf-8", "surrogateescape")
        if kind != b"blob" or not _CODE_FILE.match(path) or path == supervisor.CONTRACT_NAME:
            skipped.append(path)
            continue
        files[path] = _git(store, "cat-file", "blob", oid.decode("ascii"))
    return files, skipped


# ---------------------------------------------------------------- 本体

_inflight: dict[tuple[str, str, str, str], threading.Lock] = {}
_inflight_lock = threading.Lock()


def _key_lock(snapshot_id: str, purpose: str, code_sha: str, case_set: str) -> threading.Lock:
    with _inflight_lock:
        return _inflight.setdefault((snapshot_id, purpose, code_sha, case_set), threading.Lock())


def _normalize_case_ids(case_ids: Any) -> tuple[frozenset[str] | None, str]:
    """case_ids を集合にし、冪等のキーに使う SHA と返す。None（全件）は (None, "")。"""
    if case_ids is None:
        return None, ""
    if isinstance(case_ids, (str, bytes)) or not isinstance(case_ids, (list, tuple, set, frozenset)):
        raise InvalidRequest("case_ids は case_id の list")
    if not case_ids or not all(isinstance(c, str) and c for c in case_ids):
        raise InvalidRequest("case_ids は空でない case_id の list")
    only = frozenset(case_ids)
    return only, canonical.sha256(sorted(only))


def _answer_key_version(cases: list[SuiteCase]) -> str | None:
    versions = sorted({c.expected.get("answer_key_version") for c in cases if c.expected.get("answer_key_version")})
    return ",".join(versions) if versions else None


def _summary(verdicts: Mapping[str, CaseVerdict]) -> dict:
    counts = {"pass": 0, "fail": 0, "invalid": 0}
    for v in verdicts.values():
        counts[v.verdict] += 1
    return {"total": len(verdicts), **counts}


def _scoring(index: Mapping, purpose: str, cases: list[SuiteCase], verdicts: Mapping[str, CaseVerdict]) -> dict:
    """点の材料。分母は索引（マニフェストの資産）から決め、Run に無いケースは不合格に数える。"""
    def passed(ids) -> int:
        return sum(1 for c in ids if c in verdicts and verdicts[c].verdict == "pass")

    if purpose == "p1_contract":
        scored = list(index.get("p1_contract_scored_ids", []))
        pre = list(index.get("p1_precondition_ids", []))
        if sorted(scored + pre) != sorted(c.case_id for c in cases):
            raise InvalidRequest("索引の採点対象・前提検証の ID がスイートと一致しない")
    else:
        scored, pre = [c.case_id for c in cases], []
    groups: dict[str, dict[str, int]] = {}
    for c in cases:
        g = groups.setdefault(c.purpose, {"total": 0, "pass": 0})
        g["total"] += 1
        g["pass"] += passed([c.case_id])
    return {"scored_total": len(scored), "scored_pass": passed(scored), "scored_ids": scored,
            "precondition_total": len(pre), "precondition_pass": passed(pre), "precondition_ids": pre,
            "groups": groups}


def _code_sha256(files: Mapping[str, bytes]) -> dict[str, str]:
    return {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())}


def _put_code(store: EvidenceStore, code_files: Any) -> str:
    """渡されたコードを証拠 Git に tree として入れ、その SHA を返す（冪等のキーと証拠を兼ねる）。"""
    if not isinstance(code_files, Mapping) or not code_files:
        raise InvalidRequest("code_files はファイル名→バイト列の空でない dict")
    for name, data in code_files.items():
        if not isinstance(name, str) or not isinstance(data, (bytes, bytearray)):
            raise InvalidRequest("code_files はファイル名→バイト列の dict")
    try:
        return store.put_tree(dict(code_files))
    except EvidenceError as exc:
        raise InvalidRequest("code_files のファイル名が不正: %s" % exc) from exc


def _observation(cr, verdict: CaseVerdict | None) -> dict:
    if cr is None:
        return {"outcome": "missing", "steps": [], "diff": verdict.diff if verdict else []}
    return {
        "request_nonce": cr.request_nonce,
        "steps": [{"index": s.index, "kind": s.kind, "value": s.value, "exception": s.exception} for s in cr.steps],
        "wall_ms": cr.wall_ms,
        "stdout_ref": cr.stdout_ref,
        "stderr_ref": cr.stderr_ref,
        "diff": verdict.diff if verdict else [],
    }


def contract_run(conn: sqlite3.Connection, *, attempt_id: str, snapshot_id: str, purpose: str,
                 runner: Any = None, code_files: Mapping[str, bytes] | None = None,
                 store: EvidenceStore | None = None, materials_repo: str | Path | None = None,
                 code_role: str | None = None, case_ids: Sequence[str] | None = None) -> RunRecord:
    """snapshot のコードで契約ケースを走らせ、runs・run_cases に記録する（interfaces §9.6）。

    - runner：None なら configure() した方式（Config.runner_mode）、"podman"・"fake"、または実行器。
      "podman" のとき、監督記録は DB と同じデータディレクトリ（serve --data）の runs/ に置く。
    - code_files：purpose='mutation' では必須で、snapshot の tree の代わりに実行する（証拠 Git にも入れる）。
      ほかの purpose で渡すと InvalidRequest。
    - code_role：purpose='mutation' で、コードが原版（"original"）か変異版（"mutant"）か。RunMeta に入れて
      実行器へ渡し、result_json にも残す。podman は使わず、fake が返す観測を選ぶのに使う。
    - case_ids：purpose='mutation' で、実行するケースを索引の mutation スイートの中から絞る（索引の順で
      実行する）。索引にない ID は InvalidRequest。None ならスイート全件。冪等のキーは
      (snapshot_id, purpose, code_sha, ケースの集合)。同じ集合なら順序や重複が違っても同じ Run を返す。
    - store：証拠の Git。None なら DB と同じディレクトリの evidence.git（なければ evidence.configure の既定）。
    - materials_repo：マニフェストの git:<commit>:materials/... を読むリポジトリ。None ならこの checkout。
    取引の中から呼ぶと RuntimeError（コンテナの実行中に書き込み取引を持たないため）。
    """
    if conn.in_transaction:
        raise RuntimeError("contract_run は取引の外から呼ぶ")
    if purpose not in PURPOSES:
        raise InvalidRequest("purpose が不正: %r" % (purpose,))
    if purpose == "mutation" and code_files is None:
        raise InvalidRequest("purpose=mutation には code_files（実行するコード）が要る")
    if purpose != "mutation" and code_files is not None:
        raise InvalidRequest("code_files を渡せるのは purpose=mutation だけ（ほかは snapshot のコードを使う）")
    if code_role is not None and (purpose != "mutation" or code_role not in CODE_ROLES):
        raise InvalidRequest("code_role は purpose=mutation で %s のどれか" % (CODE_ROLES,))
    if case_ids is not None and purpose != "mutation":
        raise InvalidRequest("case_ids を渡せるのは purpose=mutation だけ（ほかは点の分母が索引の全件）")
    only, case_set = _normalize_case_ids(case_ids)

    snap = conn.execute("SELECT * FROM snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
    if snap is None or snap["attempt_id"] != attempt_id:
        raise NotFound("この Attempt の snapshot が見つからない")
    if snap["phase"] not in RUN_PHASES:
        raise InvalidRequest("契約実行は P1・P2 の snapshot だけ（%s）" % snap["phase"])
    att = conn.execute("SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
    ev = conn.execute("SELECT * FROM exam_versions WHERE exam_version_id=?", (att["exam_version_id"],)).fetchone()
    if ev is None or ev["approved_by"] is None:
        raise StateConflict("ExamVersion が承認されていない")

    store = store or evidence_store_for(conn)
    code_sha = snap["code_sha"] if code_files is None else _put_code(store, code_files)

    with _key_lock(snapshot_id, purpose, code_sha, case_set):
        existing = _ok_row(conn, snapshot_id, purpose, code_sha, case_set)
        if existing is not None:
            return _record_from_row(conn, existing)
        previous = _last_row(conn, snapshot_id, purpose, code_sha, case_set)

        man = json.loads(ev["manifest_json"])
        if manifest_mod.manifest_sha(man) != ev["manifest_sha256"]:
            raise StateConflict("保存したマニフェストの SHA が一致しない")
        run_cfg = man.get("runner") or {}
        rules = man.get("rules") or {}
        limits_id = run_cfg.get("limits_id")
        if not isinstance(limits_id, str) or not limits_id:
            raise InvalidRequest("マニフェストに runner.limits_id がない")
        assets = _Assets(man, Path(materials_repo) if materials_repo else supervisor.REPO_ROOT)
        contract = assets.read(CONTRACT_ITEM)
        index = assets.read_json(INDEX_ITEM)
        suite_name, cases = _cases_for(assets, index, purpose, ev["selected_card"], only)
        entry_of = {e["case_id"]: e for e in index["suites"][suite_name]}
        contract_tests_sha = canonical.sha256({
            "contract": assets.used[CONTRACT_ITEM],
            "index": assets.used[INDEX_ITEM],
            "cases": [[c.case_id, assets.used["cases/%s/%s.case.json" % (suite_name, c.case_id)],
                       assets.used[expected_ref(entry_of[c.case_id], suite_name, c.case_id)]] for c in cases],
        })

        run_files, skipped = read_code_tree(store, code_sha)
        if purpose == "mutation" and not run_files:
            raise InvalidRequest("code_files に worker が受け取れる .py がない（%s）" % ", ".join(skipped))
        if purpose != "mutation":
            _scoring(index, purpose, cases, {})  # 索引の食い違いはコンテナを動かす前に断る

        impl = make_runner(runner, data_dir=_data_dir_of(conn))
        run_id = new_id("run_")
        meta = supervisor.RunMeta(run_id, ev["exam_version_id"], attempt_id, snapshot_id, code_role)
        # ここから DB の取引を持たずに実行する
        res, verdicts = impl.run(code_files=run_files, cases=cases, limits_id=limits_id, run_meta=meta,
                                 contract=contract, image_digest=run_cfg.get("image_digest", ""))
        ok = res.status == "ok"
        mutation = purpose == "mutation"
        if mutation:
            verdicts = {}  # 期待値が原版・変異版の 2 通りあるので、ここでは判定しない（L4 が判定する）
        result = {
            "schema": res.schema,
            "runner": impl.name,
            "purpose": purpose,
            "suite": suite_name,
            "status": res.status,
            "infra_reason": res.infra_reason,
            "image_digest": res.image_digest,
            "manifest_image_digest": run_cfg.get("image_digest"),
            "limits_id": res.limits_id,
            "started_at_utc": res.started_at_utc,
            "ended_at_utc": res.ended_at_utc,
            "supervisor_log_ref": res.supervisor_log_ref,
            "code_sha": code_sha,
            "code_files": sorted(run_files),
            "code_sha256": _code_sha256(run_files),
            "skipped_files": skipped,
            "base_snapshot_id": snapshot_id if mutation else None,
            "code_role": code_role,
            "contract_sha256": assets.used[CONTRACT_ITEM],
            "case_ids": [c.case_id for c in cases],
            "case_set_sha256": case_set or None,
            "script_sha256": {c.case_id: canonical.sha256(c.script) for c in cases},
            "summary": None if mutation else _summary(verdicts),
            "scoring": _scoring(index, purpose, cases, verdicts) if ok and not mutation else None,
            "retry_of": previous["run_id"] if previous is not None else None,
        }
        by_id = {c.case_id: c for c in res.cases}
        rows = []
        for c in cases:
            cr = by_id.get(c.case_id)
            v = verdicts.get(c.case_id)
            rows.append((run_id, c.case_id, cr.outcome if cr else "missing", v.verdict if v else None,
                         json.dumps(_observation(cr, v), ensure_ascii=False, sort_keys=True, default=str)))

        conn.execute("BEGIN IMMEDIATE")
        try:
            raced = _ok_row(conn, snapshot_id, purpose, code_sha, case_set)
            if raced is not None:
                conn.execute("ROLLBACK")
                return _record_from_row(conn, raced)
            conn.execute(
                "INSERT INTO runs(run_id, exam_version_id, attempt_id, snapshot_id, purpose, phase, contract_tests_sha,"
                " scorer_commit, image_digest, ruleset_version, dictionary_version, answer_key_version, fixture_id,"
                " limits_id, status, result_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, ev["exam_version_id"], attempt_id, snapshot_id, purpose, snap["phase"], contract_tests_sha,
                 run_cfg.get("scorer_commit"), res.image_digest, rules.get("ruleset_version"),
                 rules.get("dictionary_version"), _answer_key_version(cases), None, res.limits_id, res.status,
                 json.dumps(result, ensure_ascii=False, sort_keys=True)),
            )
            conn.executemany("INSERT INTO run_cases(run_id, case_id, outcome, verdict, observation_json)"
                             " VALUES (?,?,?,?,?)", rows)
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
        return get_run(conn, run_id)


# ---------------------------------------------------------------- L4 向けの薄い adapter

def _db_path(conn: sqlite3.Connection) -> str | None:
    for row in conn.execute("PRAGMA database_list").fetchall():
        if row[1] == "main" and row[2]:
            return row[2]
    return None


def _data_dir_of(conn: sqlite3.Connection) -> str | None:
    """DB のあるディレクトリ。アプリは serve --data（Config.data_dir）の直下に DB を置く（AppContext）。"""
    path = _db_path(conn)
    return str(Path(path).parent) if path else None


def _role_from_run_id(run_id: Any) -> str | None:
    """L4 の build_quiz_pair が付ける run_id の末尾（"-orig"・"-mut"）から、原版か変異版かを読む。"""
    if isinstance(run_id, str):
        if run_id.endswith("-orig"):
            return "original"
        if run_id.endswith("-mut"):
            return "mutant"
    return None


def mutation_runner(conn: sqlite3.Connection, *, attempt_id: str, snapshot_id: str, runner: Any = None,
                    store: EvidenceStore | None = None, materials_repo: str | Path | None = None
                    ) -> Callable[..., RunResult]:
    """`n1.runner.run_cases` と同じ呼び方の実行器を返す。中身は contract_run(purpose='mutation')。

        run = mutation_runner(conn, attempt_id=a, snapshot_id=p2_snapshot_id)
        pair = build_quiz_pair(p2_code_files, template, runner=run)

    - 実行するのは渡された case_scripts のケースだけ（contract_run の case_ids に渡す。設計 §5.1 は
      採用するペアの YES・NO・witness を再現すればよく、ほかのケースで Run の上限を使わないため）。
      case_scripts はマニフェストの mutation スイートの中にあり、台本がマニフェストのものと同じであること
      （違えば InvalidRequest）。返す RunResult は、渡された case_scripts の分だけを、その順で持つ。
    - limits_id はマニフェストの runner.limits_id と同じであること（違えば InvalidRequest）。
    - run_meta.run_id は記録に使わない。返す RunResult.run_id は runs に記録した run_id。
      末尾が "-orig"・"-mut"（L4 の build_quiz_pair の付け方）なら、原版・変異版として contract_run の
      code_role に渡す（fake が観測を選ぶのに使う。podman の実行には影響しない）。
    - 同じコードは同じ Run を返す（冪等）。原版と変異版のように別スレッドから並行に呼べるよう、
      DB がファイルなら呼び出しごとに別の接続を開く。呼び出し側が書き込み取引を持ったまま呼ばない。
    """
    path = _db_path(conn)
    store = store or evidence_store_for(conn)

    def run(*, code_files, case_scripts, limits_id, run_meta=None):
        try:
            wanted = [(s["case_id"], canonical.sha256(s)) for s in case_scripts]
        except (KeyError, TypeError, ValueError) as exc:
            raise InvalidRequest("case_scripts の台本が不正: %s" % exc) from exc
        role = _role_from_run_id(getattr(run_meta, "run_id", None))
        own = db.connect(path) if path else conn
        try:
            rec = contract_run(own, attempt_id=attempt_id, snapshot_id=snapshot_id, purpose="mutation",
                               runner=runner, code_files=code_files, store=store, materials_repo=materials_repo,
                               code_role=role, case_ids=[cid for cid, _ in wanted])
        finally:
            if own is not conn:
                own.close()
        if limits_id is not None and rec.limits_id != limits_id:
            raise InvalidRequest("limits_id がマニフェストと違う: %s != %s" % (limits_id, rec.limits_id))
        known = rec.result.get("script_sha256", {})
        for cid, sha in wanted:
            if known.get(cid) != sha:
                raise InvalidRequest("台本がマニフェストの mutation スイートと一致しない: %s" % cid)
        return rec.to_run_result([cid for cid, _ in wanted])

    return run
