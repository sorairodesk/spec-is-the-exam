"""主張の確かめの土台：入力の SHA、設問と rubric の一致、嘘の引用を落とすこと。"""

import json
import unittest

from n1.grading import claims_base as cb

from l5_helpers import read_json

CODE = "class LoanPolicy:\r\n    STANDARD_DAYS = 14\r\n\r\n)\r\n"
ANSWER = "The loan period lives in one place.\nLoans are saved in SQLite."


def make_input(answer=ANSWER, code=CODE):
    return cb.build_input("stack_rationale", cb.QUESTIONS["stack_rationale"], answer, {"code/b.py": "x = 1\n", "code/a.py": code})


def claim(verdict="supported", quote="The loan period lives in one place.", evidence=None):
    if evidence is None:
        evidence = [{"file": "code/a.py", "line": 2, "quote": "STANDARD_DAYS = 14"}]
    return {"claim": "c", "answer_quote": quote, "verdict": verdict, "reason": "r", "evidence": evidence}


def check(one):
    return cb.verify({"claims": [one]}, make_input())[0]


class InputTest(unittest.TestCase):
    def test_questions_match_rubric(self):
        found = {}

        def walk(node):
            if isinstance(node, dict):
                if node.get("id") in cb.QUESTIONS and "ui" in node:
                    found[node["id"]] = node["ui"]["question"]
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk(read_json("staff/rubric-internal-v2.json"))
        self.assertEqual(found, cb.QUESTIONS)

    def test_sha_ignores_file_order_and_newline_style_only(self):
        sha = cb.input_sha256(make_input())
        self.assertEqual(sha, cb.input_sha256(make_input(code=CODE.replace("\r\n", "\n"))))
        self.assertNotEqual(sha, cb.input_sha256(make_input(code=CODE.replace("14", "21"))))
        self.assertNotEqual(sha, cb.input_sha256(make_input(answer=ANSWER + " ")))
        self.assertEqual([f["path"] for f in make_input()["files"]], ["code/a.py", "code/b.py"])

    def test_prompt_has_numbered_lines(self):
        files = json.loads(cb.prompt_text(make_input()))["files"]
        self.assertIn("2:     STANDARD_DAYS = 14\n", files[0]["numbered_lines"])

    def test_too_large_input(self):
        cb.ensure_size(make_input())
        with self.assertRaises(cb.ClaimCheckError):
            cb.ensure_size(make_input(code="a" * cb.MAX_INPUT_BYTES))


class VerifyTest(unittest.TestCase):
    def test_real_line_keeps_verdict(self):
        for verdict in ("supported", "contradicted"):
            got = check(claim(verdict))
            self.assertEqual((got["verdict"], got["downgrade_reasons"], got["dropped_evidence"]), (verdict, [], 0))
            self.assertEqual(got["evidence"], [{"file": "code/a.py", "line": 2, "quote": "    STANDARD_DAYS = 14"}])

    def test_false_evidence_is_dropped_and_downgraded(self):
        cases = {
            "別の行": {"file": "code/a.py", "line": 1, "quote": "STANDARD_DAYS = 14"},
            "ないファイル": {"file": "code/db.py", "line": 2, "quote": "STANDARD_DAYS = 14"},
            "ない行": {"file": "code/a.py", "line": 99, "quote": "STANDARD_DAYS = 14"},
            "0 行目": {"file": "code/a.py", "line": 0, "quote": "STANDARD_DAYS = 14"},
            "書き換えた引用": {"file": "code/a.py", "line": 2, "quote": "STANDARD_DAYS = 21"},
            "空行": {"file": "code/a.py", "line": 3, "quote": ""},
            "括弧だけ": {"file": "code/a.py", "line": 4, "quote": ")"},
        }
        for name, ev in cases.items():
            for verdict in ("supported", "contradicted"):
                with self.subTest(name, verdict=verdict):
                    got = check(claim(verdict, evidence=[ev]))
                    self.assertEqual(got["verdict"], "unverifiable")
                    self.assertEqual(got["model_verdict"], verdict)
                    self.assertEqual(got["downgrade_reasons"], [cb.EVIDENCE_NOT_FOUND])
                    self.assertEqual((got["evidence"], got["dropped_evidence"]), ([], 1))

    def test_one_real_line_is_enough(self):
        good = claim()["evidence"][0]
        got = check(claim(evidence=[good, {**good, "line": 1}]))
        self.assertEqual((got["verdict"], len(got["evidence"]), got["dropped_evidence"]), ("supported", 1, 1))

    def test_no_evidence_is_downgraded(self):
        self.assertEqual(check(claim(evidence=[]))["verdict"], "unverifiable")

    def test_quote_must_come_from_answer(self):
        for quote in ("The code is perfect.", " ", ".", "e", "loan", "one pla"):
            got = check(claim(quote=quote))
            self.assertEqual((got["verdict"], got["downgrade_reasons"]), ("unverifiable", [cb.ANSWER_QUOTE_NOT_FOUND]))
        self.assertEqual(check(claim(quote="one place. Loans are"))["verdict"], "supported")

    def test_quote_missing_from_answer_is_blanked(self):
        for verdict in ("supported", "unverifiable"):
            self.assertEqual(check(claim(verdict, quote="The code is perfect."))["answer_quote"], "")
            self.assertEqual(check(claim(verdict))["answer_quote"], "The loan period lives in one place.")

    def test_blank_only_quote_is_blanked_even_when_unverifiable(self):
        for quote in (" ", "   ", "\n"):
            self.assertEqual(check(claim("unverifiable", quote=quote))["answer_quote"], "")

    def test_unverifiable_is_not_marked_as_downgraded(self):
        self.assertEqual(check(claim("unverifiable", evidence=[]))["downgrade_reasons"], [])

    def test_bad_shape(self):
        ev = claim()["evidence"][0]
        bad = [None, {}, {"claims": {}}, {"claims": [claim()] * (cb.MAX_CLAIMS + 1)}, {"claims": [claim("right")]},
               {"claims": [{**claim(), "score": 10}]}, {"claims": [claim(evidence=[{**ev, "line": True}])]},
               {"claims": [claim(evidence=[{**ev, "line": "2"}])]}, {"claims": [claim(quote="x" * 2001)]},
               {"claims": [claim(evidence=[ev] * (cb.MAX_EVIDENCE + 1))]}, {"claims": [claim([])]},
               {"claims": [claim(quote="\ud800")]}, {"claims": [{**claim(), "reason": "\ud800"}]},
               {"claims": [claim(evidence=[{**ev, "file": "\ud800"}])]}]
        for raw in bad:
            with self.subTest(ascii(raw)[:60]), self.assertRaises(cb.ClaimCheckError):
                cb.verify(raw, make_input())


if __name__ == "__main__":
    unittest.main()
