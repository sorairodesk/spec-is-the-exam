"""MutationTemplate の検証と AST 変換 4 種（設計 §5.1、P2-4）。

参照実装はバイト列で読んで AST にかけるだけで、import も exec もしない。
"""

import copy
import hashlib
import unittest

from n1.change.materials import MaterialsResolver
from n1.mutation import TemplateInvalid, load_template, transforms as T, validate_template
from n1.mutation.template import candidate_order, manifest_reader

from l4_helpers import l4_manifest
from mutation_helpers import READ, TEMPLATE_IDS, reference_files, template, template_doc


class TemplateValidationTest(unittest.TestCase):
    def test_all_six_templates_are_valid(self):
        kinds = set()
        for tid in TEMPLATE_IDS:
            with self.subTest(template=tid):
                self.assertEqual(validate_template(template_doc(tid), READ), [])
                kinds.add(template_doc(tid)["ast_transform"]["kind"])
        self.assertEqual(kinds, set(T.KINDS))

    def _broken(self, tid, mutate):
        doc = copy.deepcopy(template_doc(tid))
        mutate(doc)
        return validate_template(doc, READ)

    def test_rejects_tampered_templates(self):
        cases = {
            "q2 鍵": ("MUT-C2-A2-01", lambda d: d["q2"].__setitem__("yes_key", ["2026-12-22"])),
            "期待値": ("MUT-C1-A3-01", lambda d: d["expectations"]["no"].__setitem__("mutant_steps", [])),
            "Q3 の未知 ID": ("MUT-C6-A4-01", lambda d: d["q3"]["accepted"].__setitem__("yes", ["O99"])),
            "変換の種類": ("MUT-SH-A5-01", lambda d: d["ast_transform"].__setitem__("kind", "swap")),
            "anchor": ("MUT-SH-A7-01", lambda d: d["position_match"].__setitem__("anchor", "if on > loan.borrowed_on:")),
            "変異版 sha": ("MUT-SH-A1-01", lambda d: d["reference_pair"].__setitem__("mutant_sha256", "0" * 64)),
            "理由の種類": ("MUT-C2-A2-01", lambda d: d["pair_unit"].__setitem__("fallback_reasons", ["ast_unmatched"])),
            "q4 の浮動小数点": ("MUT-C2-A2-01", lambda d: d["q4_scale"].__setitem__("levels", [0, 0.5, 1])),
            "case_id": ("MUT-C1-A3-01", lambda d: d["scripts"]["yes"].__setitem__("case_id", "X")),
            "欄の欠落": ("MUT-C1-A3-01", lambda d: d.pop("reference_pair")),
        }
        for name, (tid, fn) in cases.items():
            with self.subTest(name=name):
                self.assertNotEqual(self._broken(tid, fn), [])

    def test_load_raises_with_problems(self):
        doc = copy.deepcopy(template_doc("MUT-C2-A2-01"))
        doc["ast_transform"]["to"] = "STANDARD_DAYS = 21"
        with self.assertRaises(TemplateInvalid) as cm:
            load_template(doc, READ)
        self.assertTrue(cm.exception.problems)

    def test_manifest_reader_verifies_sha(self):
        read = manifest_reader(l4_manifest(), MaterialsResolver())
        # テンプレートの pool_ref（v2 のパス）でも item_id でも引ける
        self.assertIsNotNone(read("mutation/q3-pool.v2.json"))
        self.assertIsNotNone(read("mutation/q3-pool.json"))
        self.assertIsNone(read("reference/c2/library_submission.py"))  # L4 の manifest には入れていない

    def test_candidate_order(self):
        ts = [template(t) for t in TEMPLATE_IDS]
        self.assertEqual([t.template_id for t in candidate_order(ts, "C2")],
                         ["MUT-C2-A2-01", "MUT-SH-A1-01", "MUT-SH-A5-01", "MUT-SH-A7-01"])
        self.assertEqual([t.template_id for t in candidate_order(ts, "C6")][0], "MUT-C6-A4-01")


class TransformTest(unittest.TestCase):
    def test_reference_mutants_match_sealed_sha(self):
        """G4 の mutant_sha256 と同じバイト列を AST の位置から作る。"""
        for tid in TEMPLATE_IDS:
            with self.subTest(template=tid):
                t = template(tid)
                base = t.reference_pair["base_reference"].split("/")[1]
                mut, files = T.mutate_files(t.transform, reference_files(base))
                self.assertEqual(hashlib.sha256(files["library_submission.py"]).hexdigest(),
                                 t.reference_pair["mutant_sha256"])
                self.assertEqual(mut.match.qualname.split(".")[0], t.doc["position_match"]["location"].split(".")[0])

    def test_whitespace_and_comments_do_not_matter(self):
        spec = T.compile_transform("boundary", "if overdue > 0:", "if overdue > 1:")
        src = b"def f(overdue):\n    if (overdue >  0):  # comment\n        return 1\n    return 0\n"
        mut, files = T.mutate_files(spec, {"m.py": src})
        self.assertEqual(files["m.py"], b"def f(overdue):\n    if (overdue > 1):  # comment\n        return 1\n    return 0\n")
        self.assertEqual(mut.match.qualname, "f")

    def test_utf8_columns(self):
        spec = T.compile_transform("initial_value", "STANDARD_DAYS = 21", "STANDARD_DAYS = 14")
        src = "class 方針:\n    名前 = 'あ'; STANDARD_DAYS = 21\n".encode("utf-8")
        _, files = T.mutate_files(spec, {"m.py": src})
        self.assertEqual(files["m.py"].decode("utf-8"), "class 方針:\n    名前 = 'あ'; STANDARD_DAYS = 14\n")

    def test_no_match_and_multiple_matches(self):
        spec = T.compile_transform("initial_value", "STANDARD_DAYS = 21", "STANDARD_DAYS = 14")
        self.assertIsNone(T.mutate_files(spec, reference_files("p1")))  # p1 は 14 日
        two = {"a.py": b"STANDARD_DAYS = 21\n", "b.py": b"class X:\n    STANDARD_DAYS = 21\n"}
        self.assertEqual(len(T.locate(spec, two).matches), 2)
        self.assertIsNone(T.mutate_files(spec, two))

    def test_contract_file_and_unparsable_files(self):
        spec = T.compile_transform("initial_value", "STANDARD_DAYS = 21", "STANDARD_DAYS = 14")
        files = {"library_contract.py": b"STANDARD_DAYS = 21\n", "a.py": b"STANDARD_DAYS = 21\n"}
        self.assertEqual(len(T.locate(spec, files).matches), 1)
        files["b.py"] = b"def (:\n"
        self.assertIsNone(T.locate(spec, files).unique)

    def test_order_flips_only_calls_without_reverse(self):
        spec = T.compile_transform("order", "key=lambda l: (l.copy_id, l.loan_id))",
                                   "key=lambda l: (l.copy_id, l.loan_id), reverse=True)")
        src = b"def g(rows):\n    rows.sort(key=lambda l: (l.copy_id, l.loan_id))\n    return rows\n"
        _, files = T.mutate_files(spec, {"m.py": src})
        self.assertIn(b"rows.sort(key=lambda l: (l.copy_id, l.loan_id), reverse=True)", files["m.py"])
        already = b"x = sorted(r, key=lambda l: (l.copy_id, l.loan_id), reverse=False)\n"
        self.assertEqual(T.locate(spec, {"m.py": already}).matches, ())

    def test_exception_in_if_block(self):
        t = template("MUT-SH-A1-01")
        src = (b"def borrow(state, copy_id, borrower_id, *, on):\n"
               b"    if state.register.is_open(copy_id):\n"
               b"        raise AlreadyLoaned(copy_id)  # dup\n"
               b"    return 1\n")
        _, files = T.mutate_files(t.transform, {"m.py": src})
        self.assertEqual(files["m.py"], src.replace(b"raise AlreadyLoaned(copy_id)", b"pass"))

    def test_bad_transform_specs(self):
        bad = [("boundary", "x = 1", "x = 2"), ("initial_value", "A = 1", "B = 2"),
               ("exception", "raise E()", "return"), ("order", "key=f)", "key=g, reverse=True)"),
               ("rename", "a", "b")]
        for kind, f, t in bad:
            with self.subTest(kind=kind, f=f):
                with self.assertRaises(T.TransformError):
                    T.compile_transform(kind, f, t)


if __name__ == "__main__":
    unittest.main()
