"""C7 の通し（fake の実行器）：デモの C7 の授業で、P1 の凍結から口頭の記録までを HTTP で進める。

教材はデモと同じ固定 commit から読む。学生コード（参照実装・再生データ）はバイト列として渡すだけで、
ホストでは import も exec もしない。
"""

import json

from n1.api.app import Config, make_app
from n1.api.testing import Client
from n1.runner import service as run_service

from l5_helpers import MATERIALS, REPO_ROOT, TempDirTest, read_json

TESTS = {"test_a.py": "def test_a():\n    pass\n"}
DECISION = {"reason": "R4 の延滞料の計算を一か所に置きたい", "rejected_alternative": "返却の中に式を直書きする案",
            "cost": "方針のクラスが1つ増える"}
TICKET = {
    "variant": "変更後の貸出は4日目の遅れから1日100円の延滞料を返す",
    "invariant": "変更前からの貸出には延滞料をかけない",
    "affected": ["R4", "A3"],
    "options": [{"title": "貸出に対象かどうかを持つ", "cost": "項目が1つ増える"},
                {"title": "変更日と貸出日を比べる", "cost": "変更日が仕様にない"},
                {"title": "全部の返却にかける", "cost": "前の約束を破る"}],
    "recommendation": 1,
    "reason": "R4 の料金だけが変わるので、貸出ごとに対象かどうかを持ち、期限の計算には触れない",
    "cost": "内部の項目が1つ増える",
}


def _source(rel):
    return (MATERIALS / rel).read_bytes().decode("utf-8")


class C7EndToEndTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.app = make_app(Config(data_dir=self.tmp / "data", secret=b"k" * 32, demo_materials_repo=REPO_ROOT,
                                   demo_card="C7", runner_mode="fake"))
        self.student = Client(self.app)
        login = self.student.get("/demo/login?role=student").json()
        self.aid = login["attempt_id"]
        self.professor = Client(self.app)
        self.professor.cookies.update(self.student.cookies)
        self.assertEqual(self.professor.get("/demo/switch?role=professor").status, 200)
        self.conn = self.app.ctx.connect()
        self.addCleanup(self.conn.close)
        self.ev = self.conn.execute("SELECT exam_version_id FROM attempts").fetchone()[0]
        self.n = 0

    def post(self, client, path, body, *, revision=None, ok=(200, 201)):
        self.n += 1
        headers = {"X-Request-Id": f"r{self.n}", "If-Match": str(self.revision() if revision is None else revision)}
        r = client.post(path, json_body=body, headers=headers)
        self.assertIn(r.status, ok, f"{path}: {r.text}")
        return r.json()

    def revision(self):
        return self.conn.execute("SELECT revision FROM attempts").fetchone()[0]

    def state(self):
        return self.conn.execute("SELECT state FROM attempts").fetchone()[0]

    def test_c7_flow_to_oral(self):
        base = f"/attempts/{self.aid}"
        p1 = read_json("fixtures/dev/spec-1.json")
        self.post(self.student, base + "/draft", {"fields": {"purpose": "図書館の貸出を管理する"}})
        self.post(self.student, base + "/spec", {"spec": p1})
        self.post(self.student, base + "/decisions", DECISION)
        self.post(self.student, base + "/freeze",
                  {"spec": p1, "code_files": {"library_submission.py": _source("reference/p1/library_submission.py")},
                   "test_files": TESTS})
        self.assertEqual(self.state(), "FROZEN")

        self.post(self.professor, f"/exam_versions/{self.ev}/change_release", {}, revision=0)
        card = self.student.get(base + "/change").json()["card"]
        self.assertEqual((card["card_id"], len(card["terms"]), len(card["loan_groups"])), ("C7", 3, 2))
        self.assertNotIn("affected_acs", card)

        self.post(self.student, base + "/prediction",
                  {"change_set": ["R4", "A3"], "keep_set": ["A2", "A7", "A8"], "none_change": False,
                   "none_keep": False, "reasons": {"change": "返却の料金が変わる", "keep": "期限と再返却は変わらない"}})
        m5 = self.professor.get(base + "/prediction").json()["m5"]
        self.assertEqual(m5["total"]["num"], 10 * m5["total"]["den"])

        self.post(self.student, base + "/change-ticket", TICKET)
        self.post(self.student, base + "/decisions", DECISION)
        p2 = read_json("fixtures/demo/spec-c7-p2.json")
        artifact = self.post(self.student, base + "/generate", {"spec": p2})
        self.assertTrue(artifact["is_replay"])
        replay = read_json("generation/replay/demo-c7-p2.json")
        frozen = self.post(self.student, base + "/freeze",
                           {"spec": p2, "code_files": replay["files"], "test_files": TESTS})
        self.assertFalse(frozen["quiz"].get("pending"), json.dumps(frozen["quiz"], ensure_ascii=False))
        self.assertEqual(self.state(), "PREDICTING")

        # P2 の契約は C7 の 14 件、鍵の版は追補の版
        snap = self.conn.execute("SELECT snapshot_id FROM snapshots WHERE phase='P2'").fetchone()[0]
        run = run_service.latest_run(self.conn, snap, "p2_contract")
        self.assertEqual((run.status, run.runner, run.result["suite"], len(run.cases)), ("ok", "fake", "c7", 14))
        self.assertEqual(run.answer_key_version, "K-2026.12.27-1")

        # 変異の出題は C7 のテンプレートで、学生に鍵を見せない
        quizzes = self.conn.execute("SELECT quiz_id, template_id, ac_id, source FROM quizzes ORDER BY slot").fetchall()
        self.assertEqual([(q["template_id"], q["ac_id"], q["source"]) for q in quizzes],
                         [("MUT-C7-A3-01", "A3", "student_revision")] * 2)
        shown = self.student.get(base + "/quizzes").json()["quizzes"]
        self.assertEqual(len(shown), 2)
        self.assertNotIn("MUT-C7", json.dumps(shown))
        self.assertIn("O10", json.dumps(shown))
        self.post(self.student, base + "/quiz_answers",
                  {"answers": [{"quiz_id": q["quiz_id"], "q1": "YES", "q2": ["200"], "q3": "O10", "q4": "理由"}
                               for q in quizzes]})
        self.assertEqual(self.state(), "ORAL_PENDING")

        oral = self.professor.get(base + "/orals").json()
        self.assertEqual((oral["card"], oral["clause_id"]), ("C7", "C7-A3"))
        for q, parts in (("q1", {"score": 5}), ("q2", {"score": 5})):
            self.post(self.professor, base + "/orals", {
                "question_id": q, "clause_id": "C7-A3", "question_variant_id": oral["variants"][q][0]["id"],
                "target_spec_sha": oral["target"]["spec_sha"], "target_code_sha": oral["target"]["code_sha"],
                "target_student_test_sha": oral["target"]["student_test_sha"], "parts": parts, "mode": "in_person",
            })
        after = self.professor.get(base + "/orals").json()["questions"]
        self.assertEqual([after[q]["problems"] for q in ("q1", "q2")], [[], []])
