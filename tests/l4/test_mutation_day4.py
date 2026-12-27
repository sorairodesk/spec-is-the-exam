"""Day 4：変異の検証を、承認済みマニフェストの版と隔離 worker の実行で確かめる。

- 事前に固定した期待値（`materials/expected/`）が、承認したマニフェストの版（固定 commit）と同じであること。
- 6 テンプレートの YES・NO・WITNESS を原版と変異版で実行し、36 件すべてが期待値と一致すること。
- 実行した版（Run のイメージ・上限・鍵の版）と採点に使う版（マニフェスト）が一致すること。
- 参照代替の 3 つの理由（p2_contract_fail・ast_unmatched・witness_fail）が実行で起き、参照ペアに切り替わること。
- P3-3：witness_fail の参照ペアを Quiz として保存し、M8 が source=reference と理由を返すこと。
- 正誤と回帰：C1・C2・C6 の F2P は P1 の参照実装で不合格・変更後の参照実装で合格、P2P は両方で合格。
- 障害の負例：参照実装の改ざんは準備保留。原版のケースの時間上限超過は p2_contract_fail で参照ペアになる（P2-6）。

学生役のコード（参照実装と、そのバイト列を書き換えた版）は、バイト列として runner に渡すだけで、
ホストでは import も exec もしない。実行は `n1.runner.mutation_runner`・`contract_run`（podman）か
`n1.runner.run_cases` が隔離 worker で行う。podman と worker イメージが無ければ実行の部分は飛ばす。
"""

import hashlib
import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from n1.api.demo import DEFAULT_MATERIALS_COMMIT, DemoMaterials
from n1.core import attempts, db, manifest
from n1.core.evidence import EvidenceStore
from n1.grading import m8
from n1.mutation import (FallbackDecision, PreparationPending, QuizPair, build_quiz_pair,
                         build_reference_pair, choose_quiz_pair, load_template, manifest_reader, quiz_effects,
                         slot_order)
from n1.mutation import transforms as T
from n1.runner import RunMeta, compare, run_cases, service, supervisor

from l4_helpers import MATERIALS
from mutation_helpers import TEMPLATE_IDS

REPO = supervisor.REPO_ROOT
STAMP = time.strftime("%Y%m%dT%H%M%S")
PREFIX = "l4day4-%s" % STAMP
TARGET = "MUT-C2-A2-01"

# 参照実装 c2 のバイト列を 1 か所だけ書き換えた学生役の P2。理由ごとに最初に失敗する段が決まる。
VARIANTS = (
    # 標準日数を 22 にする。原版の YES（期間を明示しない本）の期限が期待値とずれる
    ("p2_contract_fail", b"STANDARD_DAYS = 21", b"STANDARD_DAYS = 22"),
    # 同じ値を式で書く。契約は満たすが、テンプレートの代入（定数 21）が見つからない
    ("ast_unmatched", b"STANDARD_DAYS = 21", b"STANDARD_DAYS = 7 * 3"),
    # 定数は残すが使わない。変異（21→14）が出力に効かず、YES の変異版が期待値どおりにならない
    ("witness_fail", b"return self.STANDARD_DAYS", b"return 21"),
)


def image_id():
    """supervisor.IMAGE の Image ID（sha256:...）。podman かイメージが無ければ None。"""
    try:
        proc = subprocess.run(["podman", "image", "inspect", "--format", "{{.Id}}", supervisor.IMAGE],
                              capture_output=True, text=True)
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    return "sha256:" + proc.stdout.strip().removeprefix("sha256:")


IMAGE_ID = image_id()
MATERIALS_DEMO = DemoMaterials(REPO, DEFAULT_MATERIALS_COMMIT)
MANIFEST = MATERIALS_DEMO.manifest
READ = manifest_reader(MANIFEST, MATERIALS_DEMO.resolver)
LID = MANIFEST["runner"]["limits_id"]


def approved_template(tid):
    """採点に使う版：承認するマニフェストから読み、SHA を照合したテンプレート。"""
    return load_template(json.loads(READ("mutation/templates/%s.json" % tid)), READ)


def base_files(t):
    rp = t.reference_pair
    data = READ(rp["base_reference"])
    assert hashlib.sha256(data).hexdigest() == rp["base_sha256"]
    return {"library_submission.py": data}


def variant(data: bytes, find: bytes, replace: bytes) -> dict[str, bytes]:
    assert data.count(find) == 1, find
    return {"library_submission.py": data.replace(find, replace, 1)}


def expected_doc(case_id):
    return json.loads(READ("expected/cases/mutation/%s.expected.json" % case_id))


class PrefixedExpectedTest(unittest.TestCase):
    """事前の期待値が、承認するマニフェストの版（固定 commit）と同じであること。podman は要らない。"""

    def test_working_tree_equals_manifest(self):
        prefixes = ("expected/cases/mutation/", "cases/mutation/", "mutation/templates/",
                    "expected/cases/c1/", "expected/cases/c2/", "expected/cases/c6/", "reference/")
        checked = 0
        for entry in MANIFEST["entries"]:
            if not entry["item_id"].startswith(prefixes):
                continue
            with self.subTest(item=entry["item_id"]):
                fixed = READ(entry["item_id"])  # マニフェストの SHA と照合して固定 commit から読む
                here = (MATERIALS / entry["path"]).read_bytes()
                if entry.get("x_hash_basis") == "canonical_json":
                    self.assertEqual(json.loads(here), json.loads(fixed))
                else:
                    self.assertEqual(here, fixed)
                checked += 1
        # 変異 18 件の台本と期待値、6 テンプレート、参照実装 4 つ、C1・C2・C6 の期待値
        self.assertGreaterEqual(checked, 18 * 2 + 6 + 4)
        print("\n事前期待値とマニフェストの版の照合: %d 件" % checked)

    def test_templates_from_manifest_are_v3(self):
        for tid in TEMPLATE_IDS:
            with self.subTest(template=tid):
                t = approved_template(tid)
                self.assertEqual(t.doc["answer_key_version"], "K-2026.12.22-3")
                self.assertIsNotNone(t.slot_order)

    def test_tampered_reference_holds_without_running(self):
        t = approved_template(TARGET)

        def tampered(rel):
            data = READ(rel)
            return data + b"\n# x\n" if rel == t.reference_pair["base_reference"] else data

        def no_run(**_kw):
            raise AssertionError("参照実装が違うときは実行しない")

        with self.assertRaises(PreparationPending) as cm:
            build_reference_pair(t, tampered, "witness_fail", runner=no_run, limits_id=LID)
        self.assertEqual(cm.exception.reason, "reference_pair_failed")


@unittest.skipUnless(IMAGE_ID, "worker image not built")
class Day4WorkerTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)
        self.conn = db.connect(tmp / "n1.sqlite3")
        self.addCleanup(self.conn.close)
        self.store = EvidenceStore(tmp / "evidence.git")
        c = self.conn
        c.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('p1','教授','professor','demo')")
        c.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('s1','学生1','student','demo')")
        c.execute("INSERT INTO courses(course_id, title, class_size_frozen) VALUES ('c1','C',1)")
        c.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','p1','professor')")
        c.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','s1','student')")

    def tearDown(self):
        mine = [r[0] for r in self.conn.execute("SELECT run_id FROM runs")]
        out = subprocess.run(["podman", "ps", "-a", "--format", "{{.Names}}"],
                             capture_output=True, text=True).stdout.split()
        left = [n for n in out if n.startswith("n1-run-%s" % PREFIX)
                or any(n.startswith("n1-run-%s-" % rid) for rid in mine)]
        self.assertEqual(left, [], "container left behind")

    # ------------------------------------------------------------ 準備

    def make_exam(self, card, ev_id):
        # 実行するイメージはこの機械の worker イメージ（L2 のテストと同じ）。ほかはデモの固定 commit の版
        man = dict(MANIFEST, runner=dict(MANIFEST["runner"], image_digest=IMAGE_ID))
        manifest.register(self.conn, exam_version_id=ev_id, course_id="c1", manifest=man, selected_card=card)
        manifest.approve(self.conn, ev_id, "p1", resolver=MATERIALS_DEMO.resolver)
        return ev_id

    def make_attempt(self, ev_id, attempt_id, p2_files, *, state="REVISING", revision=4):
        self.conn.execute(
            "INSERT INTO attempts(attempt_id, course_id, exam_version_id, student_id, state, revision)"
            " VALUES (?,?,?,?,?,?)", (attempt_id, "c1", ev_id, "s1", state, revision))
        p1_tree = self.store.put_tree({"library_submission.py": READ("reference/p1/library_submission.py")})
        p1_commit = self.store.make_commit(p1_tree, None, "%s P1" % attempt_id)
        p2_tree = self.store.put_tree(p2_files)
        p2_commit = self.store.make_commit(p2_tree, None, "%s P2" % attempt_id)
        p1, p2 = "snap-%s-P1" % attempt_id, "snap-%s-P2" % attempt_id
        self.conn.execute("INSERT INTO snapshots(snapshot_id, attempt_id, phase, code_sha, git_ref) VALUES (?,?,?,?,?)",
                          (p1, attempt_id, "P1", p1_tree, p1_commit))
        self.conn.execute("INSERT INTO snapshots(snapshot_id, attempt_id, phase, code_sha, git_ref,"
                          " parent_snapshot_id) VALUES (?,?,?,?,?,?)",
                          (p2, attempt_id, "P2", p2_tree, p2_commit, p1))
        return p1, p2

    def runner_for(self, attempt_id, snapshot_id):
        return service.mutation_runner(self.conn, attempt_id=attempt_id, snapshot_id=snapshot_id, runner="podman",
                                       store=self.store)

    def assert_same_version(self, run_id):
        """実行した版（Run）と採点に使う版（承認したマニフェスト・事前期待値）が一致する。"""
        rec = service.get_run(self.conn, run_id)
        row = self.conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        ev = self.conn.execute("SELECT manifest_json FROM exam_versions WHERE exam_version_id=?",
                               (row["exam_version_id"],)).fetchone()
        runner_cfg = json.loads(ev["manifest_json"])["runner"]
        self.assertEqual(rec.status, "ok", rec.infra_reason)
        self.assertEqual(rec.image_digest, IMAGE_ID)
        self.assertEqual(rec.result["manifest_image_digest"], runner_cfg["image_digest"])
        self.assertEqual(rec.image_digest, runner_cfg["image_digest"])
        self.assertEqual(rec.limits_id, runner_cfg["limits_id"])
        self.assertEqual(row["answer_key_version"], "K-2026.12.22-1")
        return rec

    # ------------------------------------------------------------ 36 件の照合

    def test_all_mutation_cases_match_expected(self):
        ev = self.make_exam("C2", "ev-c2")
        _, p2 = self.make_attempt(ev, "a1", base_files(approved_template(TARGET)))
        run = self.runner_for("a1", p2)
        matched, total, mismatches, run_ids = 0, 0, [], set()
        executed = set()  # 実行を頼んだ（コードの木, 台本のケースの組）
        for tid in TEMPLATE_IDS:
            t = approved_template(tid)
            files = base_files(t)
            mutation, mutant_files = T.mutate_files(t.transform, files)
            self.assertEqual(hashlib.sha256(mutation.mutant).hexdigest(), t.reference_pair["mutant_sha256"])
            scripts = [t.cases[r].script for r in ("yes", "no", "witness")]
            results = {
                "steps": run(code_files=files, case_scripts=scripts, limits_id=LID),
                "x_mutant_steps": run(code_files=mutant_files, case_scripts=scripts, limits_id=LID),
            }
            script_ids = tuple(sorted(s["case_id"] for s in scripts))
            for key, res in results.items():
                run_ids.add(res.run_id)
                code = files if key == "steps" else mutant_files
                executed.add((tuple(sorted((n, hashlib.sha256(b).hexdigest()) for n, b in code.items())),
                              script_ids))
                by_id = {c.case_id: c for c in res.cases}
                # Run は台本に書いたケースだけを動かす（変異集合の全件は動かさない）
                self.assertEqual(tuple(sorted(by_id)), script_ids)
                for script in scripts:
                    cid = script["case_id"]
                    doc = expected_doc(cid)  # 事前に固定した期待値のファイルそのもの
                    with self.subTest(template=tid, case=cid, version=key):
                        total += 1
                        v = compare({"case_id": cid, "steps": doc[key]}, by_id[cid], script=script)
                        if v.verdict == "pass" and by_id[cid].outcome == "completed":
                            matched += 1
                        else:
                            mismatches.append((cid, key, by_id[cid].outcome, v.verdict, v.diff))
                        self.assertEqual((by_id[cid].outcome, v.verdict), ("completed", "pass"), v.diff)
        for rid in sorted(run_ids):
            self.assert_same_version(rid)
        print("\n変異ケースと事前期待値の照合（隔離 worker）: %d/%d 一致、Run %d 件、image=%s、limits=%s、不一致=%s" % (
            matched, total, len(run_ids), IMAGE_ID[:19], LID, json.dumps(mismatches, ensure_ascii=False)))
        self.assertEqual((matched, total), (36, 36))
        # Run は（コードの木, 台本のケースの組）ごとに 1 つできる。同じ組を頼めば同じ Run にまとまり、
        # 組が違えば別の Run になる。テンプレートごとに台本の組が違うので、原版を共有するテンプレート
        # （SH-* と C2-A2 はどれも c2）でも原版の Run は別になる。
        self.assertEqual(len(run_ids), len(executed))
        self.assertEqual(len({ids for _, ids in executed}), len(TEMPLATE_IDS))

    # ------------------------------------------------------------ 参照代替と P3-3

    def test_three_fallback_reasons_and_p3_3(self):
        t = approved_template(TARGET)
        data = base_files(t)["library_submission.py"]
        ev = self.make_exam("C2", "ev-c2")
        report = []
        for i, (reason, find, replace) in enumerate(VARIANTS):
            files = variant(data, find, replace)
            aid = "a-%d" % i
            _, p2 = self.make_attempt(ev, aid, files)
            run = self.runner_for(aid, p2)
            with self.subTest(reason=reason):
                decision = build_quiz_pair(files, t, runner=run, limits_id=LID)
                self.assertIsInstance(decision, FallbackDecision, decision)
                self.assertEqual(decision.fallback_reason, reason, decision.detail)

                pair = choose_quiz_pair(files, [t], READ, runner=run, limits_id=LID)
                self.assertIsInstance(pair, QuizPair)
                self.assertEqual((pair.source, pair.fallback_reason), ("reference", reason))
                self.assertEqual([d.fallback_reason for d in pair.decisions], [reason])
                self.assertEqual(pair.original_sha256, t.reference_pair["base_sha256"])
                self.assertEqual(pair.mutant_sha256, t.reference_pair["mutant_sha256"])
                self.assertEqual((pair.image_digest, pair.limits_id), (IMAGE_ID, LID))
                for rid in (pair.original_run_id, pair.mutant_run_id):
                    self.assert_same_version(rid)
                report.append((reason, decision.detail[0][0] if decision.detail else None,
                               pair.original_run_id, pair.mutant_run_id))

                if reason != "witness_fail":
                    continue
                # P3-3：witness_fail の参照ペアを P2 凍結と同じ取引で保存し、M8 が理由を返す
                rows, views = quiz_effects(pair, t, slot_order(t), attempt_id=aid, p2_snapshot_id=p2)
                # REVISING → PREDICTING には変更票が要る（interfaces §9.10）。公開の記録と票を直接置く
                rel = self.conn.execute("SELECT change_release_id FROM change_releases WHERE exam_version_id=?",
                                        (ev,)).fetchone()
                if rel is None:
                    self.conn.execute(
                        "INSERT INTO change_releases(change_release_id, exam_version_id, card, released_by,"
                        " released_at_utc) VALUES (?,?,?,?,?)", ("cr-%s" % ev, ev, "C2", "p1", "2026-12-22T00:00:00Z"))
                    rel = {"change_release_id": "cr-%s" % ev}
                rows = [("INSERT INTO change_tickets(ticket_id, attempt_id, change_release_id) VALUES (?,?,?)",
                         ("tk-%s" % aid, aid, rel["change_release_id"]))] + rows
                attempts.transition(self.conn, aid, to_state="PREDICTING", expected_revision=4,
                                    request_id="p2-%s" % aid, body_sha="x", actor_id="s1", effects=rows)
                saved = self.conn.execute(
                    "SELECT slot, source, fallback_reason, template_id, original_run_id, mutant_run_id FROM quizzes"
                    " WHERE attempt_id=? ORDER BY slot", (aid,)).fetchall()
                self.assertEqual([tuple(r) for r in saved],
                                 [(1, "reference", "witness_fail", TARGET, pair.original_run_id, pair.mutant_run_id),
                                  (2, "reference", "witness_fail", TARGET, pair.original_run_id, pair.mutant_run_id)])
                self.assertEqual(m8.quiz_source(self.conn, aid), ("reference", "witness_fail"))
                for view in views:
                    text = json.dumps(view, ensure_ascii=False)
                    self.assertNotIn("witness_fail", text)
                    self.assertNotIn("reference", text)
        print("\n参照代替（隔離 worker）: %s" % report)

    # ------------------------------------------------------------ 正誤と回帰

    def test_f2p_p2p_correctness_and_regression(self):
        summary = []
        for card in ("C1", "C2", "C6"):
            ev = self.make_exam(card, "ev-%s" % card)
            verdicts = {}
            for code in ("p1", card.lower()):
                aid = "a-%s-%s" % (card, code)
                _, p2 = self.make_attempt(ev, aid, {"library_submission.py":
                                                    READ("reference/%s/library_submission.py" % code)})
                rec = service.contract_run(self.conn, attempt_id=aid, snapshot_id=p2, purpose="p2_contract",
                                           runner="podman", store=self.store)
                self.assert_same_version(rec.run_id)
                verdicts[code] = {c.case_id: c.verdict for c in rec.cases}
            index = json.loads(READ("cases/index.json"))
            purposes = {e["case_id"]: e["purpose"] for e in index["suites"][card.lower()]}
            got = {"F2P": [0, 0, 0], "P2P": [0, 0, 0]}  # [件数, P1 で fail, 変更後で pass]
            for cid, purpose in purposes.items():
                with self.subTest(card=card, case=cid):
                    old, new = verdicts["p1"][cid], verdicts[card.lower()][cid]
                    g = got[purpose]
                    g[0] += 1
                    g[1] += old == "fail"
                    g[2] += new == "pass"
                    self.assertEqual(new, "pass")
                    self.assertEqual(old, "fail" if purpose == "F2P" else "pass")
            summary.append((card, got))
        print("\n正誤と回帰（p2_contract、隔離 worker）[件数, P1 で fail, 変更後で pass]: %s" % summary)

    # ------------------------------------------------------------ 時間上限の超過（P2-6）

    def test_case_timeout_on_original_falls_back_to_reference(self):
        """原版の YES がケースの時間上限を超える（再実行後も同じ）。p2_contract_fail で参照ペアになる。"""
        t = approved_template(TARGET)
        files = variant(base_files(t)["library_submission.py"], b"return self.STANDARD_DAYS", b"while True: pass")
        results = []

        def runner(**kw):
            meta = RunMeta("%s-limit%d-%s" % (PREFIX, len(results), kw["run_meta"].run_id.rsplit("-", 1)[-1]))
            results.append(run_cases(**dict(kw, run_meta=meta)))
            return results[-1]

        decision = build_quiz_pair(files, t, runner=runner, limits_id=LID)
        self.assertIsInstance(decision, FallbackDecision)
        self.assertEqual(decision.fallback_reason, "p2_contract_fail")
        original = next(r for r in results if r.run_id.endswith("-orig"))
        outcomes = {c.case_id: c.outcome for c in original.cases}
        print("\nケース時間上限の負例（隔離 worker）: %s" % outcomes)
        self.assertEqual(outcomes[t.cases["yes"].case_id], "case_timeout")

        pair = choose_quiz_pair(files, [t], READ, runner=runner, limits_id=LID)
        self.assertEqual((pair.source, pair.fallback_reason), ("reference", "p2_contract_fail"))


if __name__ == "__main__":
    unittest.main()
