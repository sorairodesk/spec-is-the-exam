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
- mutation：変異コードの受け渡しが L5 と未決のため、まだ受け付けない（InvalidRequest）。
"""
from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Protocol

from n1.contracts import RUN_PHASES, RUN_PURPOSES, RUNNER_MODES, InvalidRequest, NotFound, RunResult, StateConflict
from n1.core import canonical, evidence, manifest as manifest_mod
from n1.core.db import new_id
from n1.core.evidence import EvidenceStore

from . import supervisor
from .compare import CaseVerdict
from .suite import SuiteCase, score

PURPOSES = RUN_PURPOSES
CONTRACT_ITEM = "public/library_contract.py"
INDEX_ITEM = "cases/index.json"
# worker が受け取れるファイル名（runner/harness/main.py の FILE_RE と同じ）
_CODE_FILE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}\.py$")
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
    """隔離 worker（podman）で動かす。イメージはマニフェストの image_digest（Image ID）で指す。"""

    name = "podman"

    def run(self, *, code_files, cases, limits_id, run_meta, contract, image_digest):
        m = _HEX64.match(image_digest or "")
        if m is None:
            raise InvalidRequest("マニフェストの runner.image_digest が sha256 の Image ID ではない")
        res = supervisor.run_cases(code_files=code_files, case_scripts=[c.script for c in cases],
                                   limits_id=limits_id, run_meta=run_meta, contract=contract, image=m.group(2))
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


def make_runner(runner: Any = None) -> Runner:
    """None なら configure した方式、文字列なら "podman"・"fake"、それ以外は実行器そのもの。"""
    if runner is None:
        runner = _default_mode
    if runner == "podman":
        return PodmanRunner()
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


def latest_run(conn: sqlite3.Connection, snapshot_id: str, purpose: str) -> RunRecord | None:
    """(snapshot_id, purpose) の最新の Run。ok の行があればそれを優先する。"""
    row = conn.execute(
        "SELECT * FROM runs WHERE snapshot_id=? AND purpose=? AND status='ok' ORDER BY rowid LIMIT 1",
        (snapshot_id, purpose)).fetchone()
    if row is None:
        row = conn.execute("SELECT * FROM runs WHERE snapshot_id=? AND purpose=? ORDER BY rowid DESC LIMIT 1",
                           (snapshot_id, purpose)).fetchone()
    return None if row is None else _record_from_row(conn, row)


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


def _cases_for(assets: _Assets, index: Mapping, purpose: str, card: str) -> tuple[str, list[SuiteCase]]:
    if purpose == "p1_contract":
        suite_name = "p1_contract"
    else:
        suite_name = card.lower()
    entries = index.get("suites", {}).get(suite_name)
    if not isinstance(entries, list) or not entries:
        raise InvalidRequest("ケース索引にスイートがない: %s" % suite_name)
    want = {"f2p": "F2P", "p2p": "P2P"}.get(purpose)
    out = []
    for e in entries:
        if want is not None and e.get("purpose") != want:
            continue
        cid = e["case_id"]
        script = assets.read_json("cases/%s/%s.case.json" % (suite_name, cid))
        expected = assets.read_json("expected/cases/%s/%s.expected.json" % (suite_name, cid))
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
    """code の tree の最上位の .py を読む。worker が受け取れない名前は渡さず、名前を返す。"""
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
        if kind != b"blob" or "/" in path or not _CODE_FILE.match(path) or path == supervisor.CONTRACT_NAME:
            skipped.append(path)
            continue
        files[path] = _git(store, "cat-file", "blob", oid.decode("ascii"))
    return files, skipped


# ---------------------------------------------------------------- 本体

_inflight: dict[tuple[str, str], threading.Lock] = {}
_inflight_lock = threading.Lock()


def _key_lock(snapshot_id: str, purpose: str) -> threading.Lock:
    with _inflight_lock:
        return _inflight.setdefault((snapshot_id, purpose), threading.Lock())


def _ok_row(conn: sqlite3.Connection, snapshot_id: str, purpose: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM runs WHERE snapshot_id=? AND purpose=? AND status='ok' ORDER BY rowid LIMIT 1",
                        (snapshot_id, purpose)).fetchone()


def _answer_key_version(cases: list[SuiteCase]) -> str | None:
    versions = sorted({c.expected.get("answer_key_version") for c in cases if c.expected.get("answer_key_version")})
    return ",".join(versions) if versions else None


def _summary(index: Mapping, purpose: str, verdicts: Mapping[str, CaseVerdict], ok: bool) -> dict:
    counts = {"pass": 0, "fail": 0, "invalid": 0}
    for v in verdicts.values():
        counts[v.verdict] += 1
    out: dict = {"total": len(verdicts), **counts}
    if purpose == "p1_contract":
        scored = list(index.get("p1_contract_scored_ids", []))
        pre = list(index.get("p1_precondition_ids", []))
        out["p1_contract"] = None if not ok else {
            "scored_pass": sum(1 for c in scored if c in verdicts and verdicts[c].verdict == "pass"),
            "scored_total": len(scored),
            "precondition_pass": sum(1 for c in pre if c in verdicts and verdicts[c].verdict == "pass"),
            "precondition_total": len(pre),
        }
    return out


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
                 runner: Any = None, store: EvidenceStore | None = None,
                 materials_repo: str | Path | None = None) -> RunRecord:
    """snapshot のコードで契約ケースを走らせ、runs・run_cases に記録する（interfaces §9.6）。

    - runner：None なら configure() した方式（Config.runner_mode）、"podman"・"fake"、または実行器。
    - store：証拠の Git。None なら DB と同じディレクトリの evidence.git（なければ evidence.configure の既定）。
    - materials_repo：マニフェストの git:<commit>:materials/... を読むリポジトリ。None ならこの checkout。
    取引の中から呼ぶと RuntimeError（コンテナの実行中に書き込み取引を持たないため）。
    """
    if conn.in_transaction:
        raise RuntimeError("contract_run は取引の外から呼ぶ")
    if purpose not in PURPOSES:
        raise InvalidRequest("purpose が不正: %r" % (purpose,))
    if purpose == "mutation":
        raise InvalidRequest("purpose=mutation は変異コードの受け渡し（L5）が決まるまで受け付けない")

    snap = conn.execute("SELECT * FROM snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
    if snap is None or snap["attempt_id"] != attempt_id:
        raise NotFound("この Attempt の snapshot が見つからない")
    if snap["phase"] not in RUN_PHASES:
        raise InvalidRequest("契約実行は P1・P2 の snapshot だけ（%s）" % snap["phase"])
    att = conn.execute("SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
    ev = conn.execute("SELECT * FROM exam_versions WHERE exam_version_id=?", (att["exam_version_id"],)).fetchone()
    if ev is None or ev["approved_by"] is None:
        raise StateConflict("ExamVersion が承認されていない")

    with _key_lock(snapshot_id, purpose):
        existing = _ok_row(conn, snapshot_id, purpose)
        if existing is not None:
            return _record_from_row(conn, existing)
        previous = conn.execute("SELECT run_id, status FROM runs WHERE snapshot_id=? AND purpose=?"
                                " ORDER BY rowid DESC LIMIT 1", (snapshot_id, purpose)).fetchone()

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
        suite_name, cases = _cases_for(assets, index, purpose, ev["selected_card"])
        contract_tests_sha = canonical.sha256({
            "contract": assets.used[CONTRACT_ITEM],
            "index": assets.used[INDEX_ITEM],
            "cases": [[c.case_id, assets.used["cases/%s/%s.case.json" % (suite_name, c.case_id)],
                       assets.used["expected/cases/%s/%s.expected.json" % (suite_name, c.case_id)]] for c in cases],
        })

        store = store or evidence_store_for(conn)
        code_files, skipped = read_code_tree(store, snap["code_sha"])

        impl = make_runner(runner)
        run_id = new_id("run_")
        meta = supervisor.RunMeta(run_id, ev["exam_version_id"], attempt_id, snapshot_id)
        # ここから DB の取引を持たずに実行する
        res, verdicts = impl.run(code_files=code_files, cases=cases, limits_id=limits_id, run_meta=meta,
                                 contract=contract, image_digest=run_cfg.get("image_digest", ""))
        ok = res.status == "ok"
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
            "code_sha": snap["code_sha"],
            "code_files": sorted(code_files),
            "skipped_files": skipped,
            "contract_sha256": assets.used[CONTRACT_ITEM],
            "case_ids": [c.case_id for c in cases],
            "summary": _summary(index, purpose, verdicts, ok),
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
            raced = _ok_row(conn, snapshot_id, purpose)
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
