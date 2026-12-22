import subprocess
import sys
import textwrap
import unittest

from n1.api.app import Config, make_app
from n1.api.deps import sign_session, verify_session
from n1.api.render import Raw, render
from n1.api.router import Response, Router
from n1.api.testing import Client
from n1.core import canonical
from helpers import TempDirTest

DRAFT = {"schema": "n1.spec/v1", "fields": {"purpose": "貸出期間を管理する", "io": "", "classes": "", "acceptance": "", "tradeoffs": ""}}


class ApiTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.app = make_app(Config(data_dir=self.tmp / "data", secret=b"k" * 32))
        self.student = Client(self.app)
        info = self.student.get("/demo/login?role=student")
        self.assertEqual(info.status, 200)
        self.info = info.json()
        self.aid = self.info["attempt_id"]

    def save(self, client=None, *, doc=DRAFT, req="r1", rev="0", aid=None, headers=None):
        h = {"X-Request-Id": req, "If-Match": rev} if headers is None else headers
        return (client or self.student).post(f"/attempts/{aid or self.aid}/draft", json_body=doc, headers=h)

    # -------------------------------------------------- 認証・デモログイン
    def test_login_validation_and_unauthenticated(self):
        self.assertEqual(Client(self.app).get("/demo/login?role=admin").status, 422)
        self.assertEqual(Client(self.app).get("/demo/login").status, 422)
        anon = Client(self.app)
        self.assertEqual(anon.get(f"/attempts/{self.aid}").status, 401)
        self.assertEqual(anon.post(f"/attempts/{self.aid}/draft", json_body=DRAFT, headers={"X-Request-Id": "r", "If-Match": "0"}).status, 401)
        self.assertEqual(anon.get("/me").status, 401)

    def test_tampered_cookie_is_rejected(self):
        c = Client(self.app)
        c.cookies["n1_session"] = "abc.def"
        self.assertEqual(c.get("/me").status, 401)
        token = self.student.cookies["n1_session"]
        payload, mac = token.split(".")
        c.cookies["n1_session"] = payload + "." + ("A" if mac[0] != "A" else "B") + mac[1:]
        self.assertEqual(c.get("/me").status, 401)

    def test_session_signature_and_expiry(self):
        token = sign_session(b"s", "u1", now=1000)
        self.assertEqual(verify_session(b"s", token, now=1001), "u1")
        self.assertIsNone(verify_session(b"other", token, now=1001))
        self.assertIsNone(verify_session(b"s", token, now=1000 + 13 * 3600))

    def test_cookie_flags(self):
        cookie = Client(self.app).get("/demo/login?role=student").header("Set-Cookie")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)

    def test_each_visitor_gets_separate_course(self):
        other = Client(self.app).get("/demo/login?role=student").json()
        self.assertNotEqual(other["course_id"], self.info["course_id"])
        self.assertNotEqual(other["attempt_id"], self.aid)
        p1 = Client(self.app).get("/demo/login?role=professor").json()
        p2 = Client(self.app).get("/demo/login?role=professor").json()
        self.assertNotEqual(p1["course_id"], p2["course_id"])

    # -------------------------------------------------- 初稿保存
    def test_draft_saves_to_git_and_moves_to_authoring(self):
        r = self.save()
        self.assertEqual(r.status, 200, r.text)
        body = r.json()
        self.assertEqual((body["state"], body["revision"]), ("AUTHORING", 1))
        self.assertEqual(body["spec_sha"], canonical.sha256(DRAFT))
        store = self.app.ctx.evidence
        stored = store.read(body["git_commit"], "spec.json")
        self.assertEqual(stored, canonical.dumps(DRAFT))
        import hashlib

        self.assertEqual(hashlib.sha256(stored).hexdigest(), body["spec_sha"])
        got = self.student.get(f"/attempts/{self.aid}").json()
        self.assertEqual(got["attempt"]["state"], "AUTHORING")
        self.assertEqual(got["snapshots"][0]["spec_sha"], body["spec_sha"])
        self.assertEqual(got["snapshots"][0]["phase"], "DRAFT0")

    def test_draft_key_order_gives_same_sha(self):
        a = self.save(doc={"fields": {"purpose": "x"}, "schema": "n1.spec/v1"}).json()["spec_sha"]
        other = Client(self.app)
        info = other.get("/demo/login?role=student").json()
        b = self.save(other, doc={"schema": "n1.spec/v1", "fields": {"purpose": "x"}}, aid=info["attempt_id"]).json()["spec_sha"]
        self.assertEqual(a, b)

    def test_draft_replay_same_response_and_conflicts(self):
        first = self.save()
        again = self.save()
        self.assertEqual(again.status, 200)
        self.assertEqual(again.json(), first.json())
        self.assertEqual(self.save(doc={**DRAFT, "extra": "y"}).status, 409)  # 本文違いの再送
        self.assertEqual(self.save(req="r2", rev="0").status, 409)  # 版競合（または状態違反）
        self.assertEqual(self.save(req="r2", rev="1").status, 409)  # AUTHORING から再保存は状態違反

    def test_draft_validation_422(self):
        for doc in ({}, {"fields": {"purpose": "   "}}, [], "text", {"n": 0.5, "t": "x"}):
            r = self.save(doc=doc, req="v" + str(id(doc)))
            self.assertEqual(r.status, 422, (doc, r.text))
        self.assertEqual(self.save(headers={"If-Match": "0"}).status, 422)
        self.assertEqual(self.save(headers={"X-Request-Id": "r"}).status, 422)
        self.assertEqual(self.save(rev="abc").status, 422)
        bad = self.student.post(f"/attempts/{self.aid}/draft", body=b"{oops", headers={"X-Request-Id": "r9", "If-Match": "0"})
        self.assertEqual(bad.status, 422)
        self.assertEqual(self.student.get(f"/attempts/{self.aid}").json()["attempt"]["state"], "DRAFT")

    def test_float_in_json_text_is_422(self):
        r = self.student.post(f"/attempts/{self.aid}/draft", body=b'{"a":"x","n":1.5}', headers={"X-Request-Id": "rf", "If-Match": "0"})
        self.assertEqual(r.status, 422)

    # -------------------------------------------------- 2 ロールの閲覧権限
    def test_other_student_forbidden(self):
        other = Client(self.app)
        other.get("/demo/login?role=student")
        self.assertEqual(other.get(f"/attempts/{self.aid}").status, 403)
        self.assertEqual(self.save(other).status, 403)
        self.assertEqual(self.student.get(f"/attempts/{self.aid}").status, 200)

    def test_professor_reads_own_course_only(self):
        prof = Client(self.app)
        joined = prof.get(f"/demo/login?role=professor&course={self.info['course_id']}").json()
        self.assertIn(self.aid, joined["attempt_ids"])
        self.assertEqual(prof.get(f"/attempts/{self.aid}").status, 200)
        # 教授は学生の初稿を保存できない
        self.assertEqual(self.save(prof).status, 403)
        # 別コースの教授は読めない
        stranger = Client(self.app)
        stranger.get("/demo/login?role=professor")
        self.assertEqual(stranger.get(f"/attempts/{self.aid}").status, 403)
        self.assertEqual(prof.get("/attempts").json()["attempt_ids"], [self.aid])

    def test_professor_standalone_login_has_readable_attempt(self):
        prof = Client(self.app)
        info = prof.get("/demo/login?role=professor").json()
        self.assertEqual(len(info["attempt_ids"]), 1)
        self.assertEqual(prof.get(f"/attempts/{info['attempt_ids'][0]}").status, 200)

    def test_student_listing_is_own_only(self):
        self.assertEqual(self.student.get("/attempts").json()["attempt_ids"], [self.aid])

    def test_not_found_and_method(self):
        self.assertEqual(self.student.get("/attempts/nope").status, 404)
        self.assertEqual(self.student.get("/nowhere").status, 404)
        r = self.student.request("DELETE", f"/attempts/{self.aid}")
        self.assertEqual(r.status, 405)

    def test_student_response_has_no_private_fields(self):
        text = self.student.get(f"/attempts/{self.aid}").text
        for word in ("accommodation", "manifest", "answer_key", "expected"):
            self.assertNotIn(word, text)

    def test_security_headers(self):
        r = self.student.get("/healthz")
        self.assertEqual(r.header("Cache-Control"), "no-store")
        self.assertEqual(r.header("X-Content-Type-Options"), "nosniff")

    # -------------------------------------------------- ルーターの動的読み込み
    def test_routers_loaded_only_if_present(self):
        pkg = self.tmp / "extra"
        pkg.mkdir()
        (pkg / "n1_test_routes_present.py").write_text(textwrap.dedent("""
            from n1.api.router import Router, Response
            router = Router()
            @router.get("/ext/{name}")
            def ext(req):
                return Response.json({"name": req.path_params["name"]})
        """), encoding="utf-8")
        (pkg / "n1_test_routes_broken.py").write_text("import module_that_does_not_exist_xyz\n", encoding="utf-8")
        sys.path.insert(0, str(pkg))
        self.addCleanup(sys.path.remove, str(pkg))
        app = make_app(Config(data_dir=self.tmp / "d2", secret=b"k" * 32, routers=["n1_test_routes_missing", "n1_test_routes_present"]))
        c = Client(app)
        self.assertEqual(c.get("/ext/abc").json(), {"name": "abc"})
        self.assertEqual(c.get("/healthz").status, 200)
        # 存在するモジュール内部の import 失敗は隠さない
        with self.assertRaises(ModuleNotFoundError):
            make_app(Config(data_dir=self.tmp / "d3", secret=b"k" * 32, routers=["n1_test_routes_broken"]))

    def test_default_routers_list_and_missing_modules_are_skipped(self):
        from n1.api import app as app_module

        self.assertEqual(app_module.ROUTERS, ["n1.api.routes_spec", "n1.api.routes_change", "n1.api.routes_grading", "n1.api.routes_ui"])
        self.assertEqual(Client(make_app(Config(data_dir=self.tmp / "d4", secret=b"k" * 32))).get("/healthz").status, 200)

    def test_unexpected_exception_is_500_without_detail(self):
        router = Router()

        @router.get("/boom")
        def boom(req):
            raise RuntimeError("secret detail")

        self.app.routers.append(router)
        r = self.student.get("/boom")
        self.assertEqual(r.status, 500)
        self.assertNotIn("secret detail", r.text)


class RenderTest(unittest.TestCase):
    def test_autoescape_and_raw(self):
        self.assertEqual(render("<p>$x</p>", x="<b>&\"'"), "<p>&lt;b&gt;&amp;&quot;&#x27;</p>")
        self.assertEqual(render("<p>$x</p>", x=Raw("<b>ok</b>")), "<p><b>ok</b></p>")
        self.assertEqual(render("${a}-$b", a=1, b=None), "1-")

    def test_missing_key_raises(self):
        with self.assertRaises(KeyError):
            render("$nope")


if __name__ == "__main__":
    unittest.main()
