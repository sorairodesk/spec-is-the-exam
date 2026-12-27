"""build_quiz_pair・参照ペア・出題の準備（偽の runner。学生コードは実行しない）。"""

import hashlib
import json
import unittest

from n1.contracts import StateConflict
from n1.core import db
from n1.mutation import (FallbackDecision, PreparationPending, QuizPair, UndecidedPolicy, build_quiz_pair,
                         TemplateInvalid, choose_quiz_pair, load_template, prepare_quiz, quiz_effects, slot_order,
                         transforms as T)

from l4_helpers import MATERIALS, TempDirTest, add_attempt, seed_course
from mutation_helpers import READ, FakeRunner, reference_files, template, template_doc

SHA = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731


def setup(tid="MUT-C2-A2-01", base="c2", **kw):
    t = template(tid)
    files = reference_files(base)
    _, mutant = T.mutate_files(t.transform, files)
    versions = {SHA(files["library_submission.py"]): "original", SHA(mutant["library_submission.py"]): "mutant"}
    return t, files, FakeRunner(t, versions, **kw)


class BuildQuizPairTest(unittest.TestCase):
    def test_adopts_student_pair(self):
        t, files, runner = setup()
        pair = build_quiz_pair(files, t, runner=runner, run_prefix="r1")
        self.assertIsInstance(pair, QuizPair)
        self.assertEqual((pair.source, pair.fallback_reason), ("student_revision", None))
        self.assertEqual(pair.mutant_sha256, t.reference_pair["mutant_sha256"])
        self.assertEqual((pair.original_run_id, pair.mutant_run_id), ("r1-MUT-C2-A2-01-orig", "r1-MUT-C2-A2-01-mut"))
        self.assertEqual(pair.yes.key["q2"], ["2026-12-15"])
        self.assertEqual(pair.no.key["q1"], "NO")
        # 元版と変異版は別の Run、どちらも YES・NO・WITNESS の 3 本
        self.assertEqual(sorted(c["version"] for c in runner.calls), ["mutant", "original"])
        for c in runner.calls:
            self.assertEqual(c["case_ids"], ["MUT-C2-A2-01-YES", "MUT-C2-A2-01-NO", "MUT-C2-A2-01-WITNESS"])

    def test_p2_contract_fail_comes_first(self):
        # 原版が YES で契約に落ちれば、変異側の失敗があっても理由は p2_contract_fail
        t, files, runner = setup(overrides={("original", "MUT-C2-A2-01-YES"): "fail",
                                            ("mutant", "MUT-C2-A2-01-WITNESS"): "fail"})
        d = build_quiz_pair(files, t, runner=runner)
        self.assertIsInstance(d, FallbackDecision)
        self.assertEqual(d.fallback_reason, "p2_contract_fail")

    def test_ast_unmatched(self):
        # p1 の参照実装は C2 の契約を満たさないので、契約を満たす版を偽の runner で用意する
        t = template("MUT-C2-A2-01")
        files = {"library_submission.py": reference_files("c2")["library_submission.py"]
                 .replace(b"STANDARD_DAYS = 21", b"STANDARD_DAYS = 7 * 3")}
        runner = FakeRunner(t, {SHA(files["library_submission.py"]): "original"})
        d = build_quiz_pair(files, t, runner=runner)
        self.assertEqual(d.fallback_reason, "ast_unmatched")
        self.assertEqual([c["version"] for c in runner.calls], ["original"])

    def test_witness_fail_variants(self):
        for key in (("mutant", "MUT-C2-A2-01-YES"), ("mutant", "MUT-C2-A2-01-NO"),
                    ("mutant", "MUT-C2-A2-01-WITNESS"), ("original", "MUT-C2-A2-01-WITNESS")):
            with self.subTest(key=key):
                t, files, runner = setup(overrides={key: "fail"})
                d = build_quiz_pair(files, t, runner=runner)
                self.assertEqual(d.fallback_reason, "witness_fail")

    def test_infra_error_is_not_a_reason(self):
        for version in ("original", "mutant"):
            with self.subTest(version=version):
                t, files, runner = setup(status={version: "infra_error"})
                with self.assertRaises(PreparationPending) as cm:
                    build_quiz_pair(files, t, runner=runner)
                self.assertEqual(cm.exception.reason, "worker_infra_error")

    def test_mutant_infra_error_is_checked_before_original_contract(self):
        # 原版が上限超過・契約不一致・未決のどれでも、並行して実行した変異版の infra_error を見落とさない
        yes = ("original", "MUT-C2-A2-01-YES")
        for outcome in ("case_timeout", "case_memory", "fail", "case_output_limit"):
            with self.subTest(outcome=outcome):
                t, files, runner = setup(overrides={yes: outcome}, status={"mutant": "infra_error"})
                with self.assertRaises(PreparationPending) as cm:
                    build_quiz_pair(files, t, runner=runner)
                self.assertEqual(cm.exception.reason, "worker_infra_error")

    def test_runs_not_comparable(self):
        t, files, runner = setup(digest={"mutant": "sha256:other"})
        with self.assertRaises(PreparationPending):
            build_quiz_pair(files, t, runner=runner)

    def test_time_and_memory_limit_on_original_is_p2_contract_fail(self):
        yes, no = ("original", "MUT-C2-A2-01-YES"), ("original", "MUT-C2-A2-01-NO")
        for overrides, roles in (({no: "case_timeout"}, ["no"]), ({yes: "case_memory"}, ["yes"]),
                                 ({yes: "case_timeout", no: "case_memory"}, ["yes", "no"])):
            with self.subTest(overrides=overrides):
                t, files, runner = setup(overrides=overrides)
                d = build_quiz_pair(files, t, runner=runner)
                self.assertIsInstance(d, FallbackDecision)
                self.assertEqual(d.fallback_reason, "p2_contract_fail")
                self.assertEqual([role for role, _ in d.detail], roles)

    def test_other_incomplete_on_original_is_undecided_p2_6(self):
        for outcome in ("case_output_limit", "malformed", "absent"):
            with self.subTest(outcome=outcome):
                t, files, runner = setup(overrides={("original", "MUT-C2-A2-01-NO"): outcome})
                with self.assertRaises(UndecidedPolicy) as cm:
                    build_quiz_pair(files, t, runner=runner)
                self.assertEqual(cm.exception.reason, "original_not_completed")

    def test_limit_mixed_with_other_incomplete_is_undecided(self):
        for limit in ("case_timeout", "case_memory"):
            for other in ("case_output_limit", "malformed", "absent"):
                with self.subTest(limit=limit, other=other):
                    t, files, runner = setup(overrides={("original", "MUT-C2-A2-01-YES"): limit,
                                                        ("original", "MUT-C2-A2-01-NO"): other})
                    with self.assertRaises(UndecidedPolicy) as cm:
                        build_quiz_pair(files, t, runner=runner)
                    self.assertEqual(cm.exception.reason, "original_not_completed")

    def test_definite_contract_fail_wins_over_incomplete(self):
        for other in ("case_timeout", "case_memory", "case_output_limit", "malformed", "absent"):
            with self.subTest(other=other):
                t, files, runner = setup(overrides={("original", "MUT-C2-A2-01-NO"): other,
                                                    ("original", "MUT-C2-A2-01-YES"): "fail"})
                self.assertEqual(build_quiz_pair(files, t, runner=runner).fallback_reason, "p2_contract_fail")

    def test_incomplete_after_original_contract_is_undecided(self):
        # 原版の witness と変異版は、時間・メモリの上限超過でも分類を決めない
        for version, case in (("original", "WITNESS"), ("mutant", "YES")):
            for outcome in ("case_timeout", "case_memory", "case_output_limit", "malformed", "absent"):
                with self.subTest(version=version, outcome=outcome):
                    t, files, runner = setup(overrides={(version, "MUT-C2-A2-01-" + case): outcome})
                    with self.assertRaises(UndecidedPolicy) as cm:
                        build_quiz_pair(files, t, runner=runner)
                    self.assertEqual(cm.exception.reason, "mutant_not_completed")


class ChooseTest(unittest.TestCase):
    def test_reference_pair_uses_first_candidate_reason(self):
        t1 = template("MUT-C2-A2-01")
        t2 = template("MUT-SH-A5-01")
        student = {"library_submission.py": reference_files("c2")["library_submission.py"]
                   .replace(b"STANDARD_DAYS = 21", b"STANDARD_DAYS = 7 * 3")}
        ref = reference_files("c2")
        _, ref_mut = T.mutate_files(t1.transform, ref)

        class Multi:
            calls = []

            def __call__(self, **kw):
                sha = SHA(kw["code_files"]["library_submission.py"])
                tid = kw["case_scripts"][0]["case_id"].rsplit("-", 1)[0]
                tmpl = {"MUT-C2-A2-01": t1, "MUT-SH-A5-01": t2}[tid]
                versions = {SHA(ref["library_submission.py"]): "original",
                            SHA(ref_mut["library_submission.py"]): "mutant"}
                # 学生の版：C2 は契約どおり（7*3 で 21 日）、SH-A5 は witness だけ壊れている
                versions[SHA(student["library_submission.py"])] = "original"
                for b in (T.mutate_files(t2.transform, student) or (None, {}))[1].values():
                    versions[SHA(b)] = "mutant"
                over = {("mutant", "MUT-SH-A5-01-WITNESS"): "fail"} if sha != SHA(ref["library_submission.py"]) else {}
                self.calls.append(kw["run_meta"].run_id)
                return FakeRunner(tmpl, versions, overrides=over)(**kw)

        pair = choose_quiz_pair(student, [t1, t2], READ, runner=Multi(), run_prefix="p")
        self.assertEqual((pair.source, pair.fallback_reason, pair.template_id), ("reference", "ast_unmatched", "MUT-C2-A2-01"))
        self.assertEqual([d.fallback_reason for d in pair.decisions], ["ast_unmatched", "witness_fail"])
        self.assertEqual(pair.mutant_sha256, t1.reference_pair["mutant_sha256"])

    def test_first_adoptable_candidate_wins(self):
        t, files, runner = setup()
        pair = choose_quiz_pair(files, [t, template("MUT-SH-A1-01")], READ, runner=runner)
        self.assertEqual((pair.template_id, pair.source), ("MUT-C2-A2-01", "student_revision"))

    def test_failed_reference_pair_holds(self):
        t = template("MUT-C2-A2-01")
        ref = reference_files("c2")
        _, ref_mut = T.mutate_files(t.transform, ref)
        student = {"library_submission.py": ref["library_submission.py"] + b"\n# student\n"}
        versions = {SHA(ref["library_submission.py"]): "original", SHA(ref_mut["library_submission.py"]): "mutant",
                    SHA(student["library_submission.py"]): "student"}
        # 学生版は原版で契約に落ちる → 参照ペアへ。参照ペアも成立しない → 準備保留
        for over in ({("mutant", "MUT-C2-A2-01-WITNESS"): "fail"}, {("mutant", "MUT-C2-A2-01-YES"): "case_timeout"},
                     {("original", "MUT-C2-A2-01-YES"): "case_timeout"}):
            with self.subTest(over=over):
                runner = FakeRunner(t, versions, overrides={("student", "MUT-C2-A2-01-YES"): "fail", **over})
                with self.assertRaises(PreparationPending) as cm:
                    choose_quiz_pair(student, [t], READ, runner=runner)
                self.assertEqual(cm.exception.reason, "reference_pair_failed")
        runner = FakeRunner(t, versions, overrides={("student", "MUT-C2-A2-01-YES"): "fail"})
        pair = choose_quiz_pair(student, [t], READ, runner=runner)
        self.assertEqual((pair.source, pair.fallback_reason), ("reference", "p2_contract_fail"))

    def test_reference_mutant_infra_error_is_checked_before_original_contract(self):
        t = template("MUT-C2-A2-01")
        ref = reference_files("c2")
        _, ref_mut = T.mutate_files(t.transform, ref)
        student = {"library_submission.py": ref["library_submission.py"] + b"\n# student\n"}
        versions = {SHA(ref["library_submission.py"]): "original", SHA(ref_mut["library_submission.py"]): "mutant",
                    SHA(student["library_submission.py"]): "student"}
        for outcome in ("case_timeout", "case_memory", "fail"):
            with self.subTest(outcome=outcome):
                runner = FakeRunner(t, versions, status={"mutant": "infra_error"},
                                    overrides={("student", "MUT-C2-A2-01-YES"): "fail",
                                               ("original", "MUT-C2-A2-01-YES"): outcome})
                with self.assertRaises(PreparationPending) as cm:
                    choose_quiz_pair(student, [t], READ, runner=runner)
                self.assertEqual(cm.exception.reason, "worker_infra_error")

    def test_no_candidates(self):
        with self.assertRaises(PreparationPending):
            choose_quiz_pair(reference_files("c2"), [], READ, runner=lambda **kw: None)


class PrepareTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.conn = db.connect(self.tmp / "t.db")
        self.addCleanup(self.conn.close)
        seed_course(self.conn)
        add_attempt(self.conn, "a1", "s1")

    def test_requires_prediction_first(self):
        t, files, runner = setup()
        with self.assertRaises(StateConflict):
            prepare_quiz(self.conn, "a1", files, [t], READ, runner=runner)
        self.assertEqual(runner.calls, [])  # 予測の確定前は Run を起こさない

    def test_effects_and_student_view(self):
        t, files, runner = setup()
        pair = build_quiz_pair(files, t, runner=runner)
        order = slot_order(t)
        self.assertEqual(order, ("YES", "NO"))
        effects, views = quiz_effects(pair, t, order, attempt_id="a1", p2_snapshot_id="snap-p2",
                                      quiz_ids=("q-1", "q-2"))
        self.assertEqual(len(effects), 4)
        self.assertEqual([v["slot"] for v in views], [1, 2])
        text = json.dumps(views, ensure_ascii=False)
        for leak in ("-YES", "-NO", "MUT_", "WITNESS", "2026-12-15", "answer", "key", "A2", "MUT-C2"):
            self.assertNotIn(leak, text)
        self.assertEqual(views[0]["mutation"]["after"].strip(), "STANDARD_DAYS = 14")
        self.assertEqual(len(views[0]["q3"]["options"]), 9)
        self.assertEqual(views[0]["points"], {"q1": 1, "q2": 1, "q3": 1, "q4": 2})
        keys = json.loads(effects[1][1][1])
        self.assertEqual((keys["q1"], keys["q2"], keys["q3"]), ("YES", ["2026-12-15"], ["O1"]))
        # quizzes.problem_json は学生に見せる問題そのもの（鍵を含まない）
        sql, params = effects[0]
        self.assertIn("problem_json", sql)
        columns = sql[sql.index("(") + 1:sql.index(")")].split(", ")
        self.assertEqual(json.loads(params[columns.index("problem_json")]), views[0])

    def test_slot_order_follows_v3_templates(self):
        expected = {"MUT-C2-A2-01": ("YES", "NO"), "MUT-C1-A3-01": ("NO", "YES"), "MUT-C6-A4-01": ("YES", "NO"),
                    "MUT-SH-A1-01": ("YES", "NO"), "MUT-SH-A5-01": ("NO", "YES"), "MUT-SH-A7-01": ("NO", "YES")}
        for tid, order in expected.items():
            with self.subTest(tid):
                t = template(tid)
                self.assertEqual(slot_order(t), order)
                doc = template_doc(tid)
                self.assertEqual(doc["slot_order"]["slots"], {"quiz_slot_1": order[0], "quiz_slot_2": order[1]})

    def test_slot_order_is_assigned_by_order(self):
        t, files, runner = setup("MUT-C1-A3-01", "c1")
        pair = build_quiz_pair(files, t, runner=runner)
        _, views = quiz_effects(pair, t, slot_order(t), attempt_id="a1", p2_snapshot_id="snap-p2",
                                quiz_ids=("q-1", "q-2"))
        # C1-A3 は NO が枠 1
        self.assertEqual([v["input"] for v in views],
                         [quiz_view_input(pair.no), quiz_view_input(pair.yes)])

    def test_template_without_slot_order_is_undecided(self):
        t = template("MUT-SH-A5-01", "v2")  # v2 には並び順がない
        self.assertIsNone(t.slot_order)
        with self.assertRaises(UndecidedPolicy):
            slot_order(t)

    def test_tampered_slot_order_is_rejected(self):
        for so in ({"order": ["YES", "YES"]}, {"order": ["NO", "YES"], "slots": {"quiz_slot_1": "YES",
                                                                                  "quiz_slot_2": "NO"}}):
            with self.subTest(so):
                doc = template_doc("MUT-C2-A2-01")
                doc["slot_order"] = so
                with self.assertRaises(TemplateInvalid):
                    load_template(doc, READ)


def quiz_view_input(problem):
    steps = []
    for s in problem.script.get("steps") or []:
        step = {"call": s.get("call"), "args": s.get("args")}
        if "bind" in s:
            step["bind"] = s["bind"]
        steps.append(step)
    return steps


if __name__ == "__main__":
    unittest.main()
