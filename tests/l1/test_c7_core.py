"""C7（延滞料の導入）の本体：登録・承認の必須資産、古い DB、デモのカード指定。C2 は変わらないこと。"""

from n1.api import serve
from n1.api.app import Config, make_app
from n1.api.demo import DEFAULT_MATERIALS_COMMIT, DEMO_CARD_COMMITS, DemoMaterials, DemoMaterialsError
from n1.api.testing import Client
from n1.contracts import InvalidRequest
from n1.core import db, manifest

from helpers import TempDirTest
from test_api import REPO

C7_ITEMS = ("cards/C7.json", "ledger/c7.json")


def _old_schema_db(path):
    """CHECK に C7 がない、以前の形の DB を作る。"""
    import sqlite3

    old = db.SCHEMA_PATH.read_text(encoding="utf-8").replace(",'C7'", "")
    assert "'C7'" not in old
    conn = sqlite3.connect(path)
    conn.executescript(old)
    conn.close()


def _course(conn):
    conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('p1','教授','professor','demo')")
    conn.execute("INSERT INTO courses(course_id, title, class_size_frozen) VALUES ('c1','C',1)")
    conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','p1','professor')")


class C7ManifestTest(TempDirTest):
    @classmethod
    def setUpClass(cls):
        cls.c7 = DemoMaterials(REPO, card="C7")

    def setUp(self):
        super().setUp()
        self.conn = db.connect(self.tmp / "n1.sqlite3")
        self.addCleanup(self.conn.close)
        _course(self.conn)

    def _approve(self, ev, body, card):
        manifest.register(self.conn, exam_version_id=ev, course_id="c1", manifest=body, selected_card=card)
        return manifest.approve(self.conn, ev, "p1", resolver=self.c7.resolver)

    def _without(self, *items):
        entries = [e for e in self.c7.manifest["entries"] if e["item_id"] not in items]
        return {**self.c7.manifest, "entries": entries}

    def test_c7_requires_its_card_and_ledger_addendum(self):
        for i, item in enumerate(C7_ITEMS):
            with self.subTest(item=item), self.assertRaisesRegex(InvalidRequest, "missing_required:" + item):
                self._approve(f"missing{i}", self._without(item), "C7")
        self.assertEqual(self._approve("ok", self.c7.manifest, "C7").selected_card, "C7")

    def test_c2_is_approved_without_c7_assets(self):
        self.assertEqual(self._approve("c2", self._without(*C7_ITEMS), "C2").selected_card, "C2")

    def test_c7_folder_is_staff_only(self):
        leaked = [{**e, "visibility": "public"} if e["item_id"].startswith("c7/") else e
                  for e in self.c7.manifest["entries"]]
        self.assertTrue(any(e["item_id"].startswith("c7/") for e in leaked))
        codes = {p.code for p in manifest.verify({**self.c7.manifest, "entries": leaked})}
        self.assertEqual(codes, {"visibility_leak"})

    def test_unknown_card_is_still_rejected(self):
        with self.assertRaisesRegex(InvalidRequest, "selected_card"):
            manifest.register(self.conn, exam_version_id="x", course_id="c1", manifest=self.c7.manifest,
                              selected_card="C9")


class C7OldDatabaseTest(TempDirTest):
    def test_old_database_refuses_c7_with_a_clear_message_and_keeps_c2(self):
        data = self.tmp / "data"
        data.mkdir(mode=0o700)
        _old_schema_db(data / "n1.sqlite3")
        conn = db.connect(data / "n1.sqlite3")
        self.addCleanup(conn.close)
        _course(conn)
        body = DemoMaterials(REPO, card="C7").manifest
        with self.assertRaisesRegex(InvalidRequest, "新しいデータフォルダ"):
            manifest.register(conn, exam_version_id="e7", course_id="c1", manifest=body, selected_card="C7")
        manifest.register(conn, exam_version_id="e2", course_id="c1", manifest=body, selected_card="C2")
        with self.assertRaisesRegex(DemoMaterialsError, "新しいデータフォルダ"):
            make_app(Config(data_dir=data, secret=b"k" * 32, demo_materials_repo=REPO, demo_card="C7"))
        make_app(Config(data_dir=data, secret=b"k" * 32, demo_materials_repo=REPO))  # C2 は起動する


class C7DemoTest(TempDirTest):
    def test_card_commits(self):
        self.assertEqual(DEMO_CARD_COMMITS["C2"], DEFAULT_MATERIALS_COMMIT)
        self.assertRegex(DEMO_CARD_COMMITS["C7"], r"^[0-9a-f]{40}$")
        demo = DemoMaterials(REPO, card="C7")
        self.assertEqual((demo.commit, demo.selected_card), (DEMO_CARD_COMMITS["C7"], "C7"))
        self.assertEqual(demo.manifest["runner"]["scorer_commit"], DEMO_CARD_COMMITS["C7"])
        default = DemoMaterials(REPO)
        self.assertEqual((default.commit, default.selected_card), (DEFAULT_MATERIALS_COMMIT, "C2"))
        self.assertEqual(default.manifest["runner"]["scorer_commit"], DEFAULT_MATERIALS_COMMIT)

    def test_serve_flags(self):
        base = ["--data", str(self.tmp)]
        _, config = serve.parse_args(base)
        self.assertEqual((config.demo_card, config.demo_materials_commit), ("C2", None))
        _, config = serve.parse_args(base + ["--demo-card", "C7", "--materials-commit", "a" * 40])
        self.assertEqual((config.demo_card, config.demo_materials_commit), ("C7", "a" * 40))

    def test_materials_without_c7_refuse_c7(self):
        with self.assertRaises(DemoMaterialsError):
            DemoMaterials(REPO, DEFAULT_MATERIALS_COMMIT, "C7")
        with self.assertRaisesRegex(DemoMaterialsError, "C9"):
            DemoMaterials(REPO, card="C9")

    def test_demo_login_creates_a_c7_course(self):
        app = make_app(Config(data_dir=self.tmp / "data", secret=b"k" * 32, demo_materials_repo=REPO, demo_card="C7"))
        self.assertEqual(Client(app).get("/demo/login?role=student").status, 200)
        conn = app.ctx.connect()
        self.addCleanup(conn.close)
        self.assertEqual([r[0] for r in conn.execute("SELECT selected_card FROM exam_versions")], ["C7"])
