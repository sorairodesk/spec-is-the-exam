import hashlib
import unittest
from fractions import Fraction

from n1.contracts import Forbidden, InvalidRequest, StateConflict
from n1.core import canonical, db, manifest
from helpers import TempDirTest

ASSET = "資産の本文\n".encode("utf-8")


def make_entries():
    return [
        {"item_id": "z/last", "version": "1", "immutable_ref": "ref:z", "sha256": hashlib.sha256(b"z").hexdigest(), "visibility": "staff"},
        {"item_id": "a/first", "version": "1", "immutable_ref": "ref:a", "sha256": hashlib.sha256(ASSET).hexdigest(), "visibility": "public"},
    ]


def parts():
    return dict(
        rules={"ruleset_version": "F", "dictionary_version": "D", "m8_format_rule_ids": ["F01"], "m8_threshold_points": 30,
               "delta_flag_low": -30, "delta_note_high": 20},
        m9={"algorithm": "x", "python_version": "3.12", "min_k": 2, "rate": {"num": 1, "den": 20}, "order": "attempt_id_asc",
            "later_batch_rule": "r"},
        grading={"p1": 40, "p2": 60, "rounding": "display_half_up_2"},
        runner={"image_digest": "d", "limits_id": "L", "scorer_commit": "c"},
    )


RESOLVER_DATA = {"ref:a": ASSET, "ref:z": b"z"}


class ManifestTest(TempDirTest):
    def build(self):
        return manifest.build(make_entries(), **parts())

    def test_build_sorts_entries_and_is_canonical(self):
        m = self.build()
        self.assertEqual([e["item_id"] for e in m["entries"]], ["a/first", "z/last"])
        self.assertEqual(m["manifest_schema"], "n1.manifest/v1")
        self.assertRegex(manifest.manifest_sha(m), r"^[0-9a-f]{64}$")

    def test_build_is_order_independent(self):
        a = manifest.build(make_entries(), **parts())
        b = manifest.build(list(reversed(make_entries())), **parts())
        self.assertEqual(manifest.manifest_sha(a), manifest.manifest_sha(b))

    def test_build_rejects_float_and_duplicates(self):
        p = parts()
        p["grading"] = {"p1": 40.0, "p2": 60, "rounding": "x"}
        with self.assertRaises(ValueError):
            manifest.build(make_entries(), **p)
        with self.assertRaises(ValueError):
            manifest.build(make_entries() + make_entries()[:1], **parts())

    def test_verify_ok(self):
        self.assertEqual(manifest.verify(self.build(), RESOLVER_DATA.get), [])

    def test_verify_detects_problems(self):
        m = self.build()
        tampered = dict(RESOLVER_DATA, **{"ref:a": ASSET + b"x"})
        self.assertEqual([p.code for p in manifest.verify(m, tampered.get)], ["sha_mismatch"])
        missing = {"ref:a": ASSET}
        self.assertEqual([p.code for p in manifest.verify(m, missing.get)], ["missing_asset"])
        bad = self.build()
        bad["grading"] = {"p1": 50, "p2": 60, "rounding": "x"}
        self.assertIn("grading_total", [p.code for p in manifest.verify(bad)])
        bad2 = self.build()
        bad2["entries"][0]["visibility"] = "secret"
        self.assertIn("bad_visibility", [p.code for p in manifest.verify(bad2)])
        bad3 = self.build()
        del bad3["m9"]
        self.assertIn("missing_key", [p.code for p in manifest.verify(bad3)])
        bad4 = self.build()
        bad4["entries"].append(dict(bad4["entries"][0]))
        self.assertIn("duplicate", [p.code for p in manifest.verify(bad4)])

    def test_public_view_hides_staff(self):
        view = manifest.public_view(self.build())
        self.assertEqual([e["item_id"] for e in view["entries"]], ["a/first"])
        self.assertNotIn(hashlib.sha256(b"z").hexdigest(), canonical.dumps(view).decode())

    def test_approve_metadata_is_outside_hash(self):
        conn = db.connect(self.tmp / "t.sqlite3")
        self.addCleanup(conn.close)
        conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('p1','P','professor','demo')")
        conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('s1','S','student','demo')")
        conn.execute("INSERT INTO courses(course_id, title) VALUES ('c1','C')")
        conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','p1','professor')")
        conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','s1','student')")
        m = self.build()
        before = manifest.register(conn, exam_version_id="ev1", course_id="c1", manifest=m, selected_card="C2")
        self.assertIsNone(before.approved_by)
        with self.assertRaises(Forbidden):
            manifest.approve(conn, "ev1", "s1")
        with self.assertRaises(InvalidRequest):
            manifest.approve(conn, "ev1", "p1", resolver={"ref:a": b"wrong", "ref:z": b"z"}.get)
        self.assertIsNone(manifest.get_exam_version(conn, "ev1").approved_by)
        approved = manifest.approve(conn, "ev1", "p1", resolver=RESOLVER_DATA.get)
        self.assertEqual(approved.approved_by, "p1")
        self.assertIsNotNone(approved.approved_at_utc)
        self.assertEqual(approved.manifest_sha256, before.manifest_sha256)
        self.assertEqual(manifest.manifest_sha(approved.manifest), approved.manifest_sha256)
        with self.assertRaises(StateConflict):
            manifest.approve(conn, "ev1", "p1")


if __name__ == "__main__":
    unittest.main()
