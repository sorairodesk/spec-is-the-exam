import subprocess
import threading
import unittest

from n1.core.evidence import EvidenceError, EvidenceStore, RefExists, ref_name
from helpers import TempDirTest


class EvidenceTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.store = EvidenceStore(self.tmp / "evidence.git")

    def git(self, *args):
        return subprocess.run(["git", "--git-dir", str(self.store.repo), *args], capture_output=True, text=True)

    def test_same_content_same_sha(self):
        self.assertEqual(self.store.put_blob(b"hello"), self.store.put_blob(b"hello"))
        self.assertNotEqual(self.store.put_blob(b"hello"), self.store.put_blob(b"hellp"))
        t1 = self.store.put_tree({"spec.json": b"{}", "a/b.txt": b"x"})
        t2 = self.store.put_tree({"a/b.txt": b"x", "spec.json": b"{}"})
        self.assertEqual(t1, t2)

    def test_blob_matches_git_hash(self):
        # "hello\n" の既知の Git blob SHA
        self.assertEqual(self.store.put_blob(b"hello\n"), "ce013625030ba8dba906f756967f9e9ca394464a")

    def test_commit_and_read_back(self):
        tree = self.store.put_tree({"spec.json": "日本語".encode()})
        commit = self.store.commit("att1", tree, None, "m", phase="DRAFT0")
        self.assertEqual(self.store.resolve(ref_name("att1", "DRAFT0")), commit)
        self.assertEqual(self.store.read(commit, "spec.json"), "日本語".encode())
        self.assertEqual(self.store.read(ref_name("att1", "DRAFT0"), "spec.json"), "日本語".encode())

    def test_commit_is_deterministic_for_same_input(self):
        tree = self.store.put_tree({"a": b"1"})
        c1 = self.store.commit("att1", tree, None, "m")
        c2 = self.store.commit("att1", tree, None, "m")
        self.assertEqual(c1, c2)

    def test_ref_is_immutable(self):
        t1 = self.store.put_tree({"a": b"1"})
        t2 = self.store.put_tree({"a": b"2"})
        c1 = self.store.commit("att1", t1, None, "m")
        with self.assertRaises(RefExists):
            self.store.commit("att1", t2, None, "m")
        self.assertEqual(self.store.resolve(ref_name("att1", "DRAFT0")), c1)

    def test_git_refuses_overwrite_directly(self):
        t1 = self.store.put_tree({"a": b"1"})
        c1 = self.store.commit("att1", t1, None, "m")
        t2 = self.store.put_tree({"a": b"2"})
        c2 = self.store.commit("att2", t2, None, "m")
        proc = self.git("update-ref", ref_name("att1", "DRAFT0"), c2, "0" * 40)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(self.store.resolve(ref_name("att1", "DRAFT0")), c1)

    def test_no_index_or_worktree_is_used(self):
        self.store.commit("att1", self.store.put_tree({"a": b"1"}), None, "m")
        self.assertFalse((self.store.repo / "index").exists())
        self.assertEqual(self.git("rev-parse", "--is-bare-repository").stdout.strip(), "true")

    def test_parent_chain(self):
        t1 = self.store.put_tree({"a": b"1"})
        c1 = self.store.commit("att1", t1, None, "p1", phase="P1")
        c2 = self.store.commit("att1", self.store.put_tree({"a": b"2"}), c1, "p2", phase="P2")
        self.assertEqual(self.git("rev-parse", c2 + "^").stdout.strip(), c1)

    def test_rejects_unsafe_names(self):
        tree = self.store.put_tree({"a": b"1"})
        for bad in ("../x", "a b", "", "a/b", "-x"):
            with self.assertRaises(EvidenceError, msg=bad):
                self.store.commit(bad, tree, None, "m")
        for bad in ({"../x": b""}, {"a//b": b""}, {".git/x": b""}):
            with self.assertRaises(EvidenceError):
                self.store.put_tree(bad)

    def test_make_commit_creates_no_ref(self):
        tree = self.store.put_tree({"a": b"1"})
        commit = self.store.make_commit(tree, None, "m")
        self.assertEqual(self.store.resolve(commit), commit)
        self.assertEqual(self.git("for-each-ref").stdout.strip(), "")
        with self.assertRaises(EvidenceError):
            self.store.make_commit("zz", None, "m")

    def test_publish_ref_is_idempotent_and_immutable(self):
        c1 = self.store.make_commit(self.store.put_tree({"a": b"1"}), None, "m")
        c2 = self.store.make_commit(self.store.put_tree({"a": b"2"}), None, "m")
        self.assertEqual(self.store.publish_ref("att1", "DRAFT0", c1), c1)
        self.assertEqual(self.store.publish_ref("att1", "DRAFT0", c1), c1)
        with self.assertRaises(RefExists):
            self.store.publish_ref("att1", "DRAFT0", c2)
        self.assertEqual(self.store.resolve(ref_name("att1", "DRAFT0")), c1)
        with self.assertRaises(EvidenceError):  # リポジトリにない commit
            self.store.publish_ref("att2", "DRAFT0", "1" * 40)
        self.assertIsNone(self.store.resolve(ref_name("att2", "DRAFT0")))

    def test_restore_refs_from_db_records(self):
        from n1.core import db, evidence
        from helpers import seed

        conn = db.connect(self.tmp / "t.sqlite3")
        self.addCleanup(conn.close)
        seed(conn)
        c0 = self.store.make_commit(self.store.put_tree({"spec.json": b"{}"}), None, "m")
        conn.execute("INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, git_ref) VALUES ('s0','a1','DRAFT0','x',?)", (c0,))
        self.assertIsNone(self.store.resolve(ref_name("a1", "DRAFT0")))
        self.assertEqual(evidence.restore_refs(conn, self.store, "a1"), [ref_name("a1", "DRAFT0")])
        self.assertEqual(self.store.resolve(ref_name("a1", "DRAFT0")), c0)
        self.assertEqual(evidence.restore_refs(conn, self.store, "a1"), [])  # 2 回目は何もしない

    def test_concurrent_same_commit_is_safe(self):
        tree = self.store.put_tree({"a": b"1"})
        results, errors = [], []

        def run():
            try:
                results.append(self.store.commit("att9", tree, None, "m"))
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=run) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(set(results)), 1)


if __name__ == "__main__":
    unittest.main()
