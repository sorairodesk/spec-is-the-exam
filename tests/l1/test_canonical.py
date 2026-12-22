import datetime
import unittest
from fractions import Fraction

from n1.core import canonical


class CanonicalTest(unittest.TestCase):
    def test_key_order_and_separators(self):
        self.assertEqual(canonical.dumps({"b": 1, "a": [1, 2], "c": None}), b'{"a":[1,2],"b":1,"c":null}')

    def test_key_order_is_codepoint_order(self):
        self.assertEqual(canonical.dumps({"b": 1, "B": 2, "あ": 3, "a": 4}), '{"B":2,"a":4,"b":1,"あ":3}'.encode())

    def test_insertion_order_does_not_matter(self):
        self.assertEqual(canonical.sha256({"x": 1, "y": 2}), canonical.sha256({"y": 2, "x": 1}))

    def test_japanese_is_utf8_not_escaped(self):
        self.assertEqual(canonical.dumps({"k": "貸出期間"}), '{"k":"貸出期間"}'.encode("utf-8"))

    def test_newline_is_escaped_lf_and_no_trailing_newline(self):
        out = canonical.dumps({"t": "a\nb"})
        self.assertEqual(out, b'{"t":"a\\nb"}')
        self.assertFalse(out.endswith(b"\n"))

    def test_crlf_and_cr_become_lf_before_serialization(self):
        # interfaces.md §9.1・§9.2：CRLF・CR は直列化の前に LF へ直す
        self.assertEqual(canonical.dumps({"t": "a\r\nb\rc"}), b'{"t":"a\\nb\\nc"}')
        self.assertEqual(canonical.sha256({"t": "a\r\nb"}), canonical.sha256({"t": "a\nb"}))
        self.assertEqual(canonical.dumps({"k\r\n": ["x\r"]}), b'{"k\\n":["x\\n"]}')
        with self.assertRaises(ValueError):
            canonical.dumps({"k\r\n": 1, "k\n": 2})

    def test_fraction_is_num_den(self):
        self.assertEqual(canonical.dumps({"r": Fraction(2, 4)}), b'{"r":{"den":2,"num":1}}')
        self.assertEqual(canonical.dumps(Fraction(3)), b'{"den":1,"num":3}')
        self.assertEqual(canonical.dumps(Fraction(-1, 3)), b'{"den":3,"num":-1}')

    def test_float_rejected(self):
        for value in (0.5, {"a": [1.0]}, float("nan")):
            with self.assertRaises(ValueError):
                canonical.dumps(value)

    def test_date_is_string_and_datetime_rejected(self):
        self.assertEqual(canonical.dumps(datetime.date(2026, 12, 22)), b'"2026-12-22"')
        with self.assertRaises(ValueError):
            canonical.dumps(datetime.datetime(2026, 12, 22, 1, 2, 3))

    def test_tuple_is_array_and_bool(self):
        self.assertEqual(canonical.dumps({"t": (1, 2), "b": True}), b'{"b":true,"t":[1,2]}')

    def test_non_string_key_rejected(self):
        with self.assertRaises(ValueError):
            canonical.dumps({1: "a"})

    def test_sha256_is_lower_hex_64(self):
        digest = canonical.sha256({"a": 1})
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertEqual(digest, "015abd7f5cc57a2dd94b7590f04ad8084273905ee33ec5cebeae62276a97f862")


if __name__ == "__main__":
    unittest.main()
