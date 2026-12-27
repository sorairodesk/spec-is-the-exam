import hashlib
import json
import os
import sqlite3
import subprocess
import unittest

from n1.contracts import Forbidden, InvalidRequest, StateConflict
from n1.core import canonical, db, manifest
from helpers import TempDirTest

CONTRACT = "def f():\n    return 1\n".encode("utf-8")
RULES_TEXT = '{"z": 1, "a": "規則"}\n'.encode("utf-8")  # 正準 JSON のハッシュは書式に依らない
RULES_SHA = canonical.sha256({"a": "規則", "z": 1})
EXPECTED = b'{"case":"x"}'

# テスト用の小さな必須集合（既定の REQUIRED_ITEMS は L0 の資産一式を前提にする）
REQ = dict(required_items=("library_contract.py", "rules/ruleset.json"), required_prefixes=("expected/",))


def make_entries(prefix="path:"):
    def ref(path):
        return f"{prefix}materials/{path}"

    return [
        {"item_id": "rules/ruleset.json", "version": "1", "immutable_ref": ref("rules/ruleset.json"),
         "sha256": RULES_SHA, "visibility": "public", "x_hash_basis": "canonical_json"},
        {"item_id": "library_contract.py", "version": "1", "immutable_ref": ref("library_contract.py"),
         "sha256": hashlib.sha256(CONTRACT).hexdigest(), "visibility": "public", "x_hash_basis": "file_bytes"},
        {"item_id": "expected/case1.json", "version": "1", "immutable_ref": ref("expected/case1.json"),
         "sha256": hashlib.sha256(EXPECTED).hexdigest(), "visibility": "staff", "x_hash_basis": "file_bytes"},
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


FILES = {"rules/ruleset.json": RULES_TEXT, "library_contract.py": CONTRACT, "expected/case1.json": EXPECTED}
RESOLVER_DATA = {f"path:materials/{k}": v for k, v in FILES.items()}


def codes(problems):
    return [p.code for p in problems]


def git(repo, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@x", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@x")
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True, env=env).stdout.decode().strip()


class ManifestTest(TempDirTest):
    def build(self, entries=None):
        return manifest.build(make_entries() if entries is None else entries, **parts())

    def make_repo(self, files=FILES):
        repo = self.tmp / "repo"
        repo.mkdir()
        git(repo, "init", "-q")
        for path, data in files.items():
            target = repo / "materials" / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "materials")
        return repo, git(repo, "rev-parse", "HEAD")

    def make_db(self):
        conn = db.connect(self.tmp / "t.sqlite3")
        self.addCleanup(conn.close)
        conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('p1','P','professor','demo')")
        conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('s1','S','student','demo')")
        conn.execute("INSERT INTO courses(course_id, title) VALUES ('c1','C')")
        conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','p1','professor')")
        conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','s1','student')")
        return conn

    # ------------------------------------------------------------ build
    def test_build_sorts_entries_and_is_canonical(self):
        m = self.build()
        self.assertEqual([e["item_id"] for e in m["entries"]], ["expected/case1.json", "library_contract.py", "rules/ruleset.json"])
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

    # ------------------------------------------------------------ verify
    def test_verify_ok(self):
        self.assertEqual(manifest.verify(self.build(), RESOLVER_DATA.get, **REQ), [])

    def test_asset_sha256_by_basis(self):
        self.assertEqual(manifest.asset_sha256(RULES_TEXT, "canonical_json"), RULES_SHA)
        self.assertEqual(manifest.asset_sha256(RULES_TEXT, "file_bytes"), hashlib.sha256(RULES_TEXT).hexdigest())
        with self.assertRaises(ValueError):
            manifest.asset_sha256(b'{"a": 1.5}', "canonical_json")
        with self.assertRaises(ValueError):
            manifest.asset_sha256(b"not json", "canonical_json")
        with self.assertRaises(ValueError):
            manifest.asset_sha256(b"x", "file-bytes")

    def test_verify_detects_problems(self):
        m = self.build()
        tampered = dict(RESOLVER_DATA, **{"path:materials/library_contract.py": CONTRACT + b"x"})
        self.assertEqual(codes(manifest.verify(m, tampered.get, **REQ)), ["sha_mismatch"])
        # canonical_json の資産を書式だけ変えても一致し、値を変えると不一致
        reformatted = dict(RESOLVER_DATA, **{"path:materials/rules/ruleset.json": '{"a":"規則","z":1}'.encode()})
        self.assertEqual(manifest.verify(m, reformatted.get, **REQ), [])
        changed = dict(RESOLVER_DATA, **{"path:materials/rules/ruleset.json": b'{"a":"x","z":1}'})
        self.assertEqual(codes(manifest.verify(m, changed.get, **REQ)), ["sha_mismatch"])
        missing = {k: v for k, v in RESOLVER_DATA.items() if "expected" not in k}
        self.assertEqual(codes(manifest.verify(m, missing.get, **REQ)), ["missing_asset"])
        bad = self.build()
        bad["grading"] = {"p1": 50, "p2": 60, "rounding": "x"}
        self.assertIn("grading_total", codes(manifest.verify(bad, **REQ)))
        bad2 = self.build()
        bad2["entries"][0]["visibility"] = "secret"
        self.assertIn("bad_visibility", codes(manifest.verify(bad2, **REQ)))
        bad3 = self.build()
        del bad3["m9"]
        self.assertIn("missing_key", codes(manifest.verify(bad3, **REQ)))
        bad4 = self.build()
        bad4["entries"].append(dict(bad4["entries"][0]))
        self.assertIn("duplicate", codes(manifest.verify(bad4, **REQ)))

    def test_verify_rejects_bad_ref_and_basis(self):
        entries = make_entries()
        entries[1]["immutable_ref"] = "ref:a"
        self.assertIn("bad_ref", codes(manifest.verify(self.build(entries), RESOLVER_DATA.get, **REQ)))
        for ref in ("path:materials/../secret", "path:other/x", "git:abc:materials/x"):
            entries = make_entries()
            entries[1]["immutable_ref"] = ref
            self.assertIn("bad_ref", codes(manifest.verify(self.build(entries), RESOLVER_DATA.get, **REQ)), ref)
        for basis in (None, "file-bytes", "sha256"):
            entries = make_entries()
            if basis is None:
                del entries[1]["x_hash_basis"]
            else:
                entries[1]["x_hash_basis"] = basis
            self.assertIn("bad_hash_basis", codes(manifest.verify(self.build(entries), RESOLVER_DATA.get, **REQ)), basis)

    def test_verify_empty_entries_and_required(self):
        self.assertIn("no_entries", codes(manifest.verify(self.build([]), RESOLVER_DATA.get, **REQ)))
        only_two = [e for e in make_entries() if e["item_id"] != "library_contract.py"]
        problems = manifest.verify(self.build(only_two), RESOLVER_DATA.get, **REQ)
        self.assertEqual([(p.code, p.item_id) for p in problems], [("missing_required", "library_contract.py")])
        no_expected = [e for e in make_entries() if not e["item_id"].startswith("expected/")]
        problems = manifest.verify(self.build(no_expected), RESOLVER_DATA.get, **REQ)
        self.assertEqual([(p.code, p.item_id) for p in problems], [("missing_required", "expected/")])
        # 既定の必須集合（L0 の資産一式）を満たさなければ欠けたものが並ぶ
        default = [p.item_id for p in manifest.verify(self.build(), RESOLVER_DATA.get) if p.code == "missing_required"]
        self.assertIn("cards/C2.json", default)
        self.assertIn("reference/", default)
        # item_id は materials/ からの相対パス（interfaces §9.1）。契約は public/ の版を要る
        self.assertIn("public/library_contract.py", default)
        self.assertIn("staff/rubric-internal.json", default)
        self.assertNotIn("library_contract.py", default)

    def test_verify_rejects_public_staff_asset(self):
        entries = make_entries()
        entries[2]["visibility"] = "public"  # expected/ を public に
        self.assertIn("visibility_leak", codes(manifest.verify(self.build(entries), RESOLVER_DATA.get, **REQ)))
        staff_public = make_entries() + [{"item_id": "staff/rubric-internal.json", "version": "1", "visibility": "public",
                                          "immutable_ref": "path:materials/staff/rubric-internal.json", "sha256": "0" * 64,
                                          "x_hash_basis": "canonical_json"}]
        problems = manifest.verify(self.build(staff_public), RESOLVER_DATA.get, **REQ)
        self.assertIn(("visibility_leak", "staff/rubric-internal.json"), [(p.code, p.item_id) for p in problems])

    def test_public_view_hides_staff(self):
        view = manifest.public_view(self.build())
        self.assertNotIn("expected/case1.json", [e["item_id"] for e in view["entries"]])
        self.assertNotIn(hashlib.sha256(EXPECTED).hexdigest(), canonical.dumps(view).decode())

    # ------------------------------------------------------------ GitResolver
    def test_git_resolver_reads_commit_not_worktree_and_pins(self):
        repo, commit = self.make_repo()
        (repo / "materials" / "library_contract.py").write_bytes(b"changed in worktree")
        resolver = manifest.GitResolver(repo, commit)
        self.assertEqual(resolver("path:materials/library_contract.py"), CONTRACT)
        self.assertEqual(resolver(f"git:{commit}:materials/library_contract.py"), CONTRACT)
        self.assertIsNone(resolver("path:materials/none.txt"))
        self.assertIsNone(resolver("path:materials/../x"))
        self.assertEqual(resolver.pin("path:materials/a.json"), f"git:{commit}:materials/a.json")
        with self.assertRaises(ValueError):
            manifest.GitResolver(repo, "0" * 40)
        with self.assertRaises(ValueError):
            manifest.GitResolver(repo, "HEAD")

    def test_git_resolver_preload_matches_single_reads(self):
        files = dict(FILES, **{"sub/空白 名.txt": b"a\nb\n", "empty.bin": b"", "nl.bin": b"\n\n"})
        repo, commit = self.make_repo(files)
        loaded = manifest.GitResolver(repo, commit)
        self.assertEqual(loaded.preload(), len(files))
        single = manifest.GitResolver(repo, commit)
        for path, data in files.items():
            ref = f"path:materials/{path}"
            self.assertEqual(loaded(ref), data, path)
            self.assertEqual(single(ref), data, path)
        # 読み込み後に作業ツリーやブランチが変わっても、固定 commit の内容を返す
        (repo / "materials" / "library_contract.py").write_bytes(b"changed")
        git(repo, "commit", "-q", "-am", "change")
        self.assertEqual(manifest.GitResolver(repo, commit)("path:materials/library_contract.py"), CONTRACT)

    def test_ref_path_is_public_and_old_name_remains(self):
        commit = "a" * 40
        self.assertEqual(manifest.ref_path(f"git:{commit}:materials/x.json"), (commit, "materials/x.json"))
        self.assertEqual(manifest.ref_path("path:materials/x.json"), (None, "materials/x.json"))
        for bad in ("path:other/x", "path:materials/../x", "git:HEAD:materials/x", 3, None):
            self.assertIsNone(manifest.ref_path(bad), bad)
        self.assertIs(manifest._ref_path, manifest.ref_path)  # L4 の互換のため

    def test_build_from_assets_takes_entries_rules_grading(self):
        assets = {"manifest_schema": "n1.manifest/v2", "answer_key_version": "K", "x_note": "外枠",
                  "entries": make_entries(), "rules": parts()["rules"], "grading": parts()["grading"]}
        body = manifest.build_from_assets(assets, m9=parts()["m9"], runner=parts()["runner"])
        self.assertEqual(body, self.build())
        self.assertNotIn("x_note", body)
        for broken in ({}, dict(assets, entries={}), dict(assets, rules=None), dict(assets, grading=[])):
            with self.assertRaises(ValueError):
                manifest.build_from_assets(broken, m9=parts()["m9"], runner=parts()["runner"])

    # ------------------------------------------------------------ approve
    def test_approve_requires_resolver_and_professor(self):
        conn = self.make_db()
        manifest.register(conn, exam_version_id="ev1", course_id="c1", manifest=self.build(), selected_card="C2")
        with self.assertRaises(Forbidden):
            manifest.approve(conn, "ev1", "s1")
        with self.assertRaises(InvalidRequest):
            manifest.approve(conn, "ev1", "p1", **REQ)
        # path: の参照を commit に固定できない resolver（dict.get）では承認しない
        with self.assertRaises(InvalidRequest):
            manifest.approve(conn, "ev1", "p1", resolver=RESOLVER_DATA.get, **REQ)
        self.assertIsNone(manifest.get_exam_version(conn, "ev1").approved_by)

    def test_approve_rejects_unverifiable_manifests(self):
        repo, commit = self.make_repo()
        resolver = manifest.GitResolver(repo, commit)
        conn = self.make_db()
        cases = {
            "empty": [],
            "missing_required": [e for e in make_entries() if e["item_id"] != "library_contract.py"],
            "sha": [dict(e, sha256="0" * 64) if e["item_id"] == "library_contract.py" else e for e in make_entries()],
            "missing_asset": make_entries() + [
                {"item_id": "expected/none.json", "version": "1", "immutable_ref": "path:materials/expected/none.json",
                 "sha256": "0" * 64, "visibility": "staff", "x_hash_basis": "file_bytes"}],
            "basis": [dict(e, x_hash_basis="file-bytes") for e in make_entries()],
        }
        for name, entries in cases.items():
            ev = f"ev_{name.replace('_', '')}"
            manifest.register(conn, exam_version_id=ev, course_id="c1", manifest=self.build(entries), selected_card="C2")
            with self.assertRaises(InvalidRequest, msg=name):
                manifest.approve(conn, ev, "p1", resolver=resolver, **REQ)
            self.assertIsNone(manifest.get_exam_version(conn, ev).approved_by, name)

    def test_approve_pins_path_refs_to_git_commit(self):
        repo, commit = self.make_repo()
        conn = self.make_db()
        before = manifest.register(conn, exam_version_id="ev1", course_id="c1", manifest=self.build(), selected_card="C2")
        self.assertIsNone(before.approved_by)
        approved = manifest.approve(conn, "ev1", "p1", resolver=manifest.GitResolver(repo, commit), **REQ)
        self.assertEqual(approved.approved_by, "p1")
        self.assertIsNotNone(approved.approved_at_utc)
        refs = [e["immutable_ref"] for e in approved.manifest["entries"]]
        self.assertTrue(all(r.startswith(f"git:{commit}:materials/") for r in refs), refs)
        self.assertNotEqual(approved.manifest_sha256, before.manifest_sha256)
        self.assertEqual(manifest.manifest_sha(approved.manifest), approved.manifest_sha256)
        # 固定後のマニフェストは、別の commit を指す resolver でも同じ実体を検証できる
        self.assertEqual(manifest.verify(approved.manifest, manifest.GitResolver(repo, commit), **REQ), [])
        audit = conn.execute("SELECT payload_json FROM audit_events WHERE action='exam_version.approve'").fetchone()
        payload = json.loads(audit[0])
        self.assertEqual(payload, {"manifest_sha256": approved.manifest_sha256, "registered_manifest_sha256": before.manifest_sha256})
        with self.assertRaises(StateConflict):
            manifest.approve(conn, "ev1", "p1", resolver=manifest.GitResolver(repo, commit), **REQ)

    def test_approved_manifest_cannot_be_rewritten(self):
        repo, commit = self.make_repo()
        conn = self.make_db()
        manifest.register(conn, exam_version_id="ev1", course_id="c1", manifest=self.build(), selected_card="C2")
        manifest.approve(conn, "ev1", "p1", resolver=manifest.GitResolver(repo, commit), **REQ)
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute("UPDATE exam_versions SET manifest_json='{}' WHERE exam_version_id='ev1'")
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT OR REPLACE INTO exam_versions(exam_version_id, course_id, manifest_schema, manifest_sha256, manifest_json, selected_card)"
                " VALUES ('ev1','c1','n1.manifest/v1','x','{}','C2')"
            )
        self.assertEqual(manifest.get_exam_version(conn, "ev1").approved_by, "p1")


if __name__ == "__main__":
    unittest.main()
