"""L6 のテスト用の部品：一時データでアプリを作り、L3・L4 のスタブを差し込む。

スタブは interfaces §7 と n1.web.services の差し込み口の形に合わせる。状態を変えるスタブは
L1 の attempts.transition を通し、EVIDENCE_REQUIREMENTS の行を effects で書く（本物の L3・L4 と同じ道筋）。
"""

from __future__ import annotations

import dataclasses
import json
import re
import tempfile
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlencode

from n1.api.app import Config, make_app
from n1.api.testing import Client
from n1.contracts import AttemptState, InvalidRequest
from n1.core import attempts
from n1.core.db import new_id, utc_now
from n1.web import services as svc

SECRET_MARKER = "SECRET-KEY-MARKER-7f3a"


def form_post(client: Client, path: str, fields: dict | list) -> "object":
    body = urlencode(fields, doseq=True).encode("utf-8")
    return client.post(path, body=body, headers={"Content-Type": "application/x-www-form-urlencoded"})


def forms_to(html: str, action: str) -> list[str]:
    """送り先が action の <form> を、HTML に出る順に返す。"""
    return re.findall(r'<form[^>]*action="' + re.escape(action) + r'"[^>]*>.*?</form>', html, re.S)


def hidden_fields(form: str) -> dict:
    """フォームの隠し欄。ボタンを押したときに送られる内容と同じ。"""
    return dict(re.findall(r'<input type="hidden" name="([^"]*)" value="([^"]*)">', form))


def hidden_value(html: str, name: str) -> str:
    m = re.search(r'<input type="hidden" name="' + re.escape(name) + r'" value="([^"]*)">', html)
    if not m:
        raise AssertionError(f"隠し欄 {name} がない")
    return m.group(1)


class StubGate:
    def __init__(self):
        self.calls = []

    def parse(self, spec_json):
        return {"parsed": spec_json}

    def run_gate(self, spec, *, phase, ruleset_version, dictionary_version):
        self.calls.append({"phase": phase, "ruleset_version": ruleset_version, "dictionary_version": dictionary_version})
        return {
            "rules": [
                {"rule_id": "F01", "status": "pass", "locations": [], "evidence": "5欄あり", "suggestion": None},
                {"rule_id": "F06", "status": "flag", "locations": [{"path": "fields.purpose", "start": 0, "end": 2}],
                 "evidence": "曖昧語「適切」", "suggestion": "観測できる値にする"},
                {"rule_id": "F02", "status": "na", "locations": [], "evidence": "AC 0件", "suggestion": None},
            ],
            "ruleset_version": ruleset_version,
            "dictionary_version": dictionary_version,
            "format_rate": {"num": 1, "den": 2},
            "expected_answer": SECRET_MARKER,  # UI が許可リストで落とすべき項目
        }


@dataclass(frozen=True)
class StubArtifact:
    """n1.generation.GenerationArtifact と同じ属性（L3 の generate が読む provider・artifact_sha・is_replay・to_dict）。"""

    provider: str
    is_replay: bool
    files: dict
    artifact_sha: str
    replay_id: str | None = None
    match: str | None = None
    note: str = ""
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"provider": self.provider, "is_replay": self.is_replay, "files": dict(self.files),
                "artifact_sha": self.artifact_sha, "replay_id": self.replay_id, "match": self.match}


class StubProvider:
    """GenerationProvider のスタブ（保存済み生成物の再生を返す）。"""

    name = "replay"

    def __init__(self):
        self.calls = []

    def generate(self, spec_json, *, attempt_id, phase, request_id):
        self.calls.append({"attempt_id": attempt_id, "phase": phase, "request_id": request_id})
        return StubArtifact(provider="replay", is_replay=True, files={"library_submission.py": "# replay"},
                            artifact_sha="a" * 64, replay_id="stub-replay", match="default")


class StubGenerate:
    """L3 の n1.specgate.generate と同じ呼び出し形のスタブ。

    ガード（本人・状態）は本物の L3 が持つ。スタブは受けた引数を記録し、provider を呼び、
    generation_artifacts に 1 行書いて meta 付きの生成物を返す。
    """

    PHASE = {AttemptState.AUTHORING: "P1", AttemptState.REVISING: "P2"}

    def __init__(self):
        self.calls = []

    def __call__(self, conn, attempt_id, *, actor_id, request_id, spec_json=None, expected_revision=None, provider=None):
        self.calls.append({"attempt_id": attempt_id, "actor_id": actor_id, "request_id": request_id,
                           "spec_json": spec_json, "expected_revision": expected_revision, "provider": provider})
        att = attempts.get_attempt(conn, attempt_id)
        phase = self.PHASE[att.state]
        artifact = provider.generate(spec_json, attempt_id=attempt_id, phase=phase, request_id=request_id)
        artifact_id = new_id("gen_")
        conn.execute(
            "INSERT INTO generation_artifacts(artifact_id, attempt_id, snapshot_id, provider, artifact_sha, is_replay, request_id)"
            " VALUES (?,?,?,?,?,?,?)",
            (artifact_id, attempt_id, None, artifact.provider, artifact.artifact_sha, 1 if artifact.is_replay else 0, request_id),
        )
        meta = {"artifact_id": artifact_id, "attempt_id": attempt_id, "phase": phase, "spec_sha": "5" * 64,
                "request_id": request_id, "replayed": False}
        return dataclasses.replace(artifact, meta=meta)


def stub_freeze(conn, attempt_id, *, actor_id, request_id, expected_revision, use_stored_artifact=False):
    """P1 の snapshot・判断ログ・ゲート記録・契約 Run を書いて FROZEN へ（L3 の代わり）。

    契約 Run は L1 90d0dfe から FROZEN の証拠に要る（purpose='p1_contract'、interfaces §9.6）。
    スタブは学生コードを実行せず、runner が fake の結果だけを記録する。
    """
    snap = new_id("s_")
    exam_version_id = conn.execute("SELECT exam_version_id FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()[0]
    # 本物の L3 は P1 の commit を作る。スタブは DRAFT0 の実在する commit を流用し、ref の張り直しが通る値にする。
    draft_commit = conn.execute(
        "SELECT git_ref FROM snapshots WHERE attempt_id=? AND phase='DRAFT0'", (attempt_id,)
    ).fetchone()[0]
    effects = [
        ("INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, code_sha, student_test_sha, git_ref) VALUES (?,?,?,?,?,?,?)",
         (snap, attempt_id, "P1", "1" * 64, "2" * 64, "3" * 64, draft_commit)),
        ("INSERT INTO decisions(decision_id, attempt_id, phase, reason, requirement_refs, rejected_alternative, cost, server_time_utc)"
         " VALUES (?,?,?,?,?,?,?,?)", (new_id("d_"), attempt_id, "P1", "R3", "R3", "直書き", "クラスが1つ増える", utc_now())),
        ("INSERT INTO gate_runs(gate_run_id, attempt_id, snapshot_id, ruleset_version, dictionary_version, result_json)"
         " VALUES (?,?,?,?,?,?)", (new_id("g_"), attempt_id, snap, "F-2026.12.22-1", "D-2026.12.22-1",
                                   json.dumps({"rules": [{"rule_id": "F13", "status": "pass", "locations": [], "evidence": "ID 一意", "suggestion": None}],
                                               "secret": SECRET_MARKER}))),
        ("INSERT INTO runs(run_id, exam_version_id, attempt_id, snapshot_id, purpose, phase, status, result_json)"
         " VALUES (?,?,?,?,?,?,?,?)", (new_id("run_"), exam_version_id, attempt_id, snap, "p1_contract", "P1", "ok",
                                       json.dumps({"runner": "fake", "cases": []}))),
    ]
    return attempts.transition(conn, attempt_id, to_state=AttemptState.FROZEN, expected_revision=expected_revision,
                               request_id=request_id, body_sha="freeze", actor_id=actor_id, effects=effects)


STUB_TICKET = {
    "variant": "標準貸出期間を14日から21日にする",
    "invariant": "確定済みの期限は変えない",
    "affected": ["R2", "A2"],
    "options": [{"title": "定数を1か所で変える", "cost": "小さい"}, {"title": "期限を保存する", "cost": "中くらい"},
                {"title": "全件を再計算する", "cost": "大きい"}],
    "recommendation": 2,
    "reason": "R2 の期限は貸出のときに決まる",
    "cost": "移行の手間",
}


class StubChange:
    """L4（PR #6、d259f2b）の n1.change の公開関数と同じ形のスタブ。

    - release(conn, exam_version_id, actor)：取引の外から呼ぶ（L4 は取引中なら RuntimeError）
    - card_for_attempt：card_id・title・variant・invariant・examples・choice_ids・prediction_fixed。
      options は予測の確定後だけ。秘密の項目は L4 は返さないが、UI の許可リストを試すために混ぜる。
    - submit_prediction(..., none_change=False, none_keep=False)：「なし」の明示、理由 1 つ以上を L4 と同じく検める。
    """

    def __init__(self):
        self.views = []
        self.predictions = []
        self.releases = []
        self.tickets = []

    def release(self, conn, exam_version_id, actor, *, resolver=None, expected_release_count=None, idempotency=None):
        if conn.in_transaction:
            raise RuntimeError("release は取引の外から呼ぶ")
        self.releases.append({"exam_version_id": exam_version_id, "expected_release_count": expected_release_count,
                              "idempotency": idempotency})
        card = conn.execute("SELECT selected_card FROM exam_versions WHERE exam_version_id=?", (exam_version_id,)).fetchone()[0]
        conn.execute(
            "INSERT INTO change_releases(change_release_id, exam_version_id, card, released_by, released_at_utc) VALUES (?,?,?,?,?)",
            (new_id("cr_"), exam_version_id, card, actor, utc_now()),
        )
        for row in conn.execute("SELECT attempt_id, revision FROM attempts WHERE exam_version_id=? AND state='FROZEN'", (exam_version_id,)).fetchall():
            attempts.transition(conn, row["attempt_id"], to_state=AttemptState.CHANGE_OPEN, expected_revision=row["revision"],
                                request_id=new_id("rel_"), body_sha="release", actor_id=actor)

    def record_view(self, conn, attempt_id):
        self.views.append(attempt_id)

    def card_for_attempt(self, conn, attempt_id):
        # 実物のカード（materials/cards/C2.json）に近い形。学生に出してはいけない項目を混ぜる。
        fixed = conn.execute("SELECT 1 FROM predictions WHERE attempt_id=?", (attempt_id,)).fetchone() is not None
        ticketed = conn.execute("SELECT 1 FROM change_tickets WHERE attempt_id=?", (attempt_id,)).fetchone() is not None
        card = {
            "card_id": "C2",
            "title": "標準貸出期間の変更",
            "variant": "新規貸出の標準期間を14日から21日にする。",
            "invariant": "すでに貸し出した本の確定済みの期限は変えない。",
            "examples": [{"input": "12/01に新規貸出", "before": "2026-12-15", "after": "2026-12-22", "x_key": SECRET_MARKER}],
            "affected_acs": [SECRET_MARKER + "-affected"],
            "keep_acs": [SECRET_MARKER + "-keep"],
            "eligibility": {"eligible": True, "note": SECRET_MARKER},
            "visibility": "staff_until_release",
            "choice_ids": ["A2", "A8", "A9"],
            "prediction_fixed": fixed,
        }
        if ticketed:  # 対応案は変更票の確定後だけ（interfaces §9.10）
            card["options"] = [{"id": "O1", "title": "定数を1か所で変える", "recommended": True, "cost": "既存の期限の保存に頼る",
                                "x_key": SECRET_MARKER}]
        return card

    def submit_prediction(self, conn, attempt_id, *, change_set, keep_set, reasons, actor_id, request_id, expected_revision,
                          none_change=False, none_keep=False):
        # L4 の validate と同じ規則（「なし」は明示、理由は 1 つ以上）
        for items, flag in ((change_set, none_change), (keep_set, none_keep)):
            if not items and not flag:
                raise InvalidRequest("集合が空。「なし」なら明示する")
            if items and flag:
                raise InvalidRequest("「なし」と ID の指定が両立しない")
        if not reasons or any(not str(v).strip() for v in reasons.values()):
            raise InvalidRequest("reasons に理由を 1 つ以上書く")
        unknown = set(reasons) - {"change", "keep", "A2", "A8", "A9"}
        if unknown:
            raise InvalidRequest(f"reasons に未知のキー: {sorted(unknown)}")
        self.predictions.append({"change_set": change_set, "keep_set": keep_set, "reasons": reasons,
                                 "none_change": none_change, "none_keep": none_keep})
        release = conn.execute(
            "SELECT c.change_release_id FROM change_releases c JOIN attempts a ON a.exam_version_id=c.exam_version_id WHERE a.attempt_id=?",
            (attempt_id,),
        ).fetchone()[0]
        effects = [(
            "INSERT INTO predictions(prediction_id, attempt_id, change_release_id, change_set_json, keep_set_json, reasons_json, submitted_at_utc)"
            " VALUES (?,?,?,?,?,?,?)",
            (new_id("p_"), attempt_id, release, json.dumps(change_set), json.dumps(keep_set), json.dumps(reasons, ensure_ascii=False), utc_now()),
        )]
        return attempts.transition(conn, attempt_id, to_state=AttemptState.REVISING, expected_revision=expected_revision,
                                   request_id=request_id, body_sha="prediction", actor_id=actor_id, effects=effects)

    def submit_ticket(self, conn, attempt_id, actor_id, body, *, request_id, expected_revision=None):
        """L4 の submit_ticket の形のスタブ。検証は L4 の側（ここでは形だけ）。保存は change_tickets の 1 行。"""
        self.tickets.append(body)
        release = conn.execute(
            "SELECT c.change_release_id FROM change_releases c JOIN attempts a ON a.exam_version_id=c.exam_version_id WHERE a.attempt_id=?",
            (attempt_id,),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO change_tickets(ticket_id, attempt_id, change_release_id, variant, invariant, affected_json,"
            " options_json, recommendation, cost, student_decision, created_at_utc) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (new_id("tk_"), attempt_id, release, body["variant"], body["invariant"], json.dumps(body["affected"]),
             json.dumps(body["options"], ensure_ascii=False), str(body["recommendation"]), body["cost"], body["reason"],
             utc_now()))
        conn.commit()
        return {"attempt_id": attempt_id}, False

    def get_ticket(self, conn, attempt_id):
        row = conn.execute("SELECT * FROM change_tickets WHERE attempt_id=?", (attempt_id,)).fetchone()
        if row is None:
            return None
        return {"variant": row["variant"], "invariant": row["invariant"], "affected": json.loads(row["affected_json"]),
                "options": json.loads(row["options_json"]), "recommendation": int(row["recommendation"]),
                "reason": row["student_decision"], "cost": row["cost"]}

    def add_ticket(self, conn, attempt_id, actor_id="u"):
        """予測のあと P2 を凍結する前に、変更票を 1 件出す（実物は P2 凍結が変更票を要る）。"""
        return self.submit_ticket(conn, attempt_id, actor_id, STUB_TICKET, request_id=new_id("tkr_"))


class UiTest(unittest.TestCase):
    """一時データのアプリ。既定は service 未接続（空の Services を差し込む）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.app = make_app(Config(data_dir=self.tmp / "data", secret=b"k" * 32))
        svc.install(self.app.ctx, svc.Services())

    def login(self, role: str) -> Client:
        client = Client(self.app)
        r = form_post(client, "/ui/login", {"role": role})
        self.assertEqual(r.status, 303, r.text)
        return client

    def student_attempt(self, client: Client) -> str:
        info = client.get("/demo/switch?role=student").json()
        return info["attempt_id"]

    def save_draft(self, client: Client, aid: str, purpose: str = "貸出期間を管理する") -> "object":
        page = client.get(f"/ui/attempts/{aid}").text
        return form_post(client, f"/ui/attempts/{aid}/draft", {
            "request_id": hidden_value(page, "request_id"),
            "revision": hidden_value(page, "revision"),
            "purpose": purpose, "io": "", "classes": "", "acceptance": "", "tradeoffs": "",
        })
