"""Google ログイン（n1.api.auth_google）。Google へは通信せず、トークン交換の関数を偽物に差し替える。"""

import base64
import contextlib
import json
import sqlite3
import ssl
import time
import unittest
import unittest.mock
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlsplit

from n1.api import auth_google
from n1.api.app import Config, make_app
from n1.api.auth_google import GoogleConfig, load_google_config, register_google_user
from n1.api.testing import Client
from n1.core import db
from helpers import REPO, TempDirTest

CLIENT_ID = "test-client-id.apps.example"
CLIENT_SECRET = "test-secret-value-xyz"
CFG = GoogleConfig(CLIENT_ID, CLIENT_SECRET, "https://exam.example/auth/google/callback")


def _b64(obj) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")


def make_id_token(claims: dict) -> str:
    return f"{_b64({'alg': 'RS256'})}.{_b64(claims)}.sig"


class FakeGoogle:
    """トークン交換の偽物。start で作った nonce を、あとから教える。"""

    def __init__(self):
        self.nonce = None
        self.overrides: dict = {}
        self.calls = []
        self.fail = False

    def __call__(self, cfg, code):
        self.calls.append(code)
        if self.fail:
            raise RuntimeError("boom " + cfg.client_secret)
        claims = {
            "iss": "https://accounts.google.com",
            "aud": cfg.client_id,
            "exp": int(time.time()) + 3600,
            "nonce": self.nonce,
            "sub": "sub-student-1",
            "email": "someone@example.com",
        }
        claims.update(self.overrides)
        claims = {k: v for k, v in claims.items() if v is not ...}
        return {"id_token": make_id_token(claims)}


class GoogleLoginTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.fake = FakeGoogle()
        self.config = Config(
            data_dir=self.tmp / "data", secret=b"k" * 32, demo_materials_repo=REPO, google=CFG, google_exchange=self.fake
        )
        self.app = make_app(self.config)
        self.db_path = self.app.ctx.db_path
        with contextlib.closing(db.connect(self.db_path)) as conn:
            conn.execute("INSERT INTO courses(course_id, title, class_size_frozen) VALUES ('c1','C',1)")
            self.student_uid = register_google_user(conn, sub="sub-student-1", display_name="Ann", role="student", course_id="c1")
            self.prof_uid = register_google_user(conn, sub="sub-prof-1", display_name="Prof", role="professor", course_id="c1")

    def start(self, client):
        r = client.get("/auth/google/start")
        self.assertEqual(r.status, 302)
        loc = urlsplit(r.header("Location"))
        q = {k: v[0] for k, v in parse_qs(loc.query).items()}
        self.fake.nonce = q["nonce"]
        return r, q

    def callback(self, client, q, *, state=None, code="code-1"):
        return client.get(f"/auth/google/callback?state={state or q['state']}&code={code}")

    # ------------------------------------------------ 認可 URL
    def test_start_redirects_with_state_nonce_and_minimal_scope(self):
        r, q = self.start(Client(self.app))
        self.assertTrue(r.header("Location").startswith(auth_google.AUTH_ENDPOINT))
        self.assertEqual(q["scope"], "openid email profile")
        self.assertEqual(q["client_id"], CLIENT_ID)
        self.assertEqual(q["redirect_uri"], CFG.redirect_uri)
        self.assertEqual(q["response_type"], "code")
        self.assertGreaterEqual(len(q["state"]), 32)
        self.assertGreaterEqual(len(q["nonce"]), 32)
        self.assertNotIn(CLIENT_SECRET, r.header("Location"))
        cookie = [v for k, v in r.headers if k == "Set-Cookie"][0]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)

    # ------------------------------------------------ 成功
    def test_registered_student_logs_in_by_sub(self):
        c = Client(self.app)
        _, q = self.start(c)
        r = self.callback(c, q)
        self.assertEqual(r.status, 303)
        self.assertEqual(r.header("Location"), "/ui/")
        me = c.get("/me").json()
        self.assertEqual(me["user_id"], self.student_uid)
        self.assertEqual(me["role"], "student")

    def test_registered_professor_gets_professor_role_from_app_registration(self):
        c = Client(self.app)
        _, q = self.start(c)
        self.fake.overrides = {"sub": "sub-prof-1"}
        self.assertEqual(self.callback(c, q).status, 303)
        self.assertEqual(c.get("/me").json()["role"], "professor")

    def test_role_claims_from_google_are_ignored(self):
        c = Client(self.app)
        _, q = self.start(c)
        self.fake.overrides = {"role": "professor", "hd": "prof.example"}
        self.callback(c, q)
        self.assertEqual(c.get("/me").json()["role"], "student")

    def test_email_is_not_used_to_match(self):
        with contextlib.closing(db.connect(self.db_path)) as conn:
            register_google_user(conn, sub="other-sub", display_name="Other", role="student")
        c = Client(self.app)
        _, q = self.start(c)
        # 別の sub が、登録済みの人と同じメールを名乗っても、sub が違えば入れない
        self.fake.overrides = {"sub": "unregistered-sub", "email": "someone@example.com"}
        self.assertEqual(self.callback(c, q).status, 403)

    # ------------------------------------------------ 失敗
    def test_unregistered_sub_is_forbidden_and_gets_no_session(self):
        c = Client(self.app)
        _, q = self.start(c)
        self.fake.overrides = {"sub": "stranger"}
        r = self.callback(c, q)
        self.assertEqual(r.status, 403)
        self.assertIn("Not registered", r.text)
        self.assertEqual(c.get("/me").status, 401)

    def test_state_mismatch(self):
        c = Client(self.app)
        _, q = self.start(c)
        r = self.callback(c, q, state="wrong-state")
        self.assertEqual(r.status, 400)
        self.assertEqual(self.fake.calls, [])  # code を交換しない
        self.assertEqual(c.get("/me").status, 401)

    def test_missing_state_cookie(self):
        c = Client(self.app)
        _, q = self.start(Client(self.app))  # 別のブラウザで始めた state
        self.assertEqual(self.callback(c, q).status, 400)

    def test_state_is_single_use(self):
        c = Client(self.app)
        _, q = self.start(c)
        self.assertEqual(self.callback(c, q).status, 303)
        self.assertEqual(self.callback(c, q).status, 400)

    def test_expired_state_cookie(self):
        c = Client(self.app)
        _, q = self.start(c)
        c.cookies[auth_google.OAUTH_COOKIE] = auth_google.sign_oauth_state(b"k" * 32, q["state"], q["nonce"], now=time.time() - 3600)
        self.assertEqual(self.callback(c, q).status, 400)

    def test_tampered_state_cookie(self):
        c = Client(self.app)
        _, q = self.start(c)
        c.cookies[auth_google.OAUTH_COOKIE] = auth_google.sign_oauth_state(b"x" * 32, q["state"], q["nonce"])
        self.assertEqual(self.callback(c, q).status, 400)

    def assert_rejected(self, overrides, status=401):
        c = Client(self.app)
        _, q = self.start(c)
        self.fake.overrides = overrides
        r = self.callback(c, q)
        self.assertEqual(r.status, status, overrides)
        self.assertEqual(c.get("/me").status, 401)

    def test_nonce_mismatch(self):
        self.assert_rejected({"nonce": "attacker-nonce"})

    def test_nonce_missing(self):
        self.assert_rejected({"nonce": ...})

    def test_wrong_audience(self):
        self.assert_rejected({"aud": "someone-elses-client"})

    def test_audience_list_requires_azp(self):
        self.assert_rejected({"aud": [CLIENT_ID, "other"]})

    def test_wrong_issuer(self):
        self.assert_rejected({"iss": "https://evil.example"})

    def test_expired_id_token(self):
        self.assert_rejected({"exp": int(time.time()) - 10})

    def test_missing_exp_or_sub(self):
        self.assert_rejected({"exp": ...})
        self.assert_rejected({"sub": ...})

    def test_issuer_without_scheme_is_accepted(self):
        c = Client(self.app)
        _, q = self.start(c)
        self.fake.overrides = {"iss": "accounts.google.com"}
        self.assertEqual(self.callback(c, q).status, 303)

    def test_google_error_param(self):
        c = Client(self.app)
        _, q = self.start(c)
        r = c.get(f"/auth/google/callback?state={q['state']}&error=access_denied")
        self.assertEqual(r.status, 403)
        self.assertEqual(self.fake.calls, [])

    def test_exchange_failure_does_not_leak_secret(self):
        c = Client(self.app)
        _, q = self.start(c)
        self.fake.fail = True
        r = self.callback(c, q)
        self.assertEqual(r.status, 502)
        self.assertNotIn(CLIENT_SECRET, r.text)
        self.assertEqual(c.get("/me").status, 401)

    def test_callback_without_code(self):
        c = Client(self.app)
        _, q = self.start(c)
        self.assertEqual(c.get(f"/auth/google/callback?state={q['state']}").status, 422)

    def test_secret_never_in_responses(self):
        c = Client(self.app)
        r, q = self.start(c)
        for resp in (r, self.callback(c, q), c.get("/ui/login")):
            self.assertNotIn(CLIENT_SECRET, resp.text)
            self.assertNotIn(CLIENT_SECRET, json.dumps(resp.headers))
        self.assertNotIn(CLIENT_SECRET, repr(CFG))

    # ------------------------------------------------ ボタン・デモログインとの共存
    def test_button_shown_when_configured(self):
        self.assertIn("/auth/google/start", Client(self.app).get("/ui/login").text)

    def test_demo_login_still_works_alongside(self):
        c = Client(self.app)
        self.assertEqual(c.get("/demo/login?role=student").status, 200)
        self.assertEqual(c.get("/me").json()["display_name"], "Demo Student")


class GoogleHardeningTest(GoogleLoginTest):
    """レビュー（P2）の指摘への対応。GoogleLoginTest の setUp を使う（継承のテストも再実行される）。"""

    def test_replayed_state_cookie_is_rejected(self):
        c = Client(self.app)
        _, q = self.start(c)
        old = c.cookies[auth_google.OAUTH_COOKIE]
        self.assertEqual(self.callback(c, q).status, 303)
        c.cookies[auth_google.OAUTH_COOKIE] = old  # 署名も期限も正しい古い cookie を送り直す
        self.assertEqual(self.callback(c, q).status, 400)
        # 使用済みの記録はハッシュだけ
        with contextlib.closing(db.connect(self.db_path)) as conn:
            rows = [r[0] for r in conn.execute("SELECT state_hash FROM google_used_states")]
        self.assertEqual(len(rows), 1)
        self.assertNotIn(q["state"], rows)

    def test_missing_code_clears_cookie_and_shows_page(self):
        c = Client(self.app)
        _, q = self.start(c)
        r = c.get(f"/auth/google/callback?state={q['state']}")
        self.assertEqual(r.status, 422)
        self.assertIn("text/html", r.header("Content-Type"))
        self.assertIn("Max-Age=0", [v for k, v in r.headers if k == "Set-Cookie"][0])

    def test_unregistered_page_shows_sub_but_not_email(self):
        c = Client(self.app)
        _, q = self.start(c)
        self.fake.overrides = {"sub": "sub-unknown-77", "email": "who@example.com"}
        r = self.callback(c, q)
        self.assertEqual(r.status, 403)
        self.assertIn("sub-unknown-77", r.text)
        self.assertNotIn("who@example.com", r.text)

    def test_audience_list_with_correct_azp_passes(self):
        c = Client(self.app)
        _, q = self.start(c)
        self.fake.overrides = {"aud": [CLIENT_ID, "other"], "azp": CLIENT_ID}
        self.assertEqual(self.callback(c, q).status, 303)

    def test_cookies_secure_when_public_url_is_https(self):
        c = Client(self.app)
        r, q = self.start(c)
        self.assertIn("Secure", [v for k, v in r.headers if k == "Set-Cookie"][0].split("; "))
        ok = self.callback(c, q)
        cookies = [v for k, v in ok.headers if k == "Set-Cookie"]
        self.assertEqual(len(cookies), 2)
        for value in cookies:
            self.assertIn("Secure", value.split("; "))

    def test_cookies_not_forced_secure_on_http(self):
        http_cfg = GoogleConfig(CLIENT_ID, CLIENT_SECRET, "http://localhost:8765/auth/google/callback")
        app = make_app(Config(data_dir=self.tmp / "d2", secret=b"k" * 32, demo_materials_repo=REPO, google=http_cfg, google_exchange=self.fake))
        r = Client(app).get("/auth/google/start")
        self.assertNotIn("Secure", [v for k, v in r.headers if k == "Set-Cookie"][0].split("; "))

    def test_demo_login_cookie_unchanged_without_secure_flag(self):
        r = Client(self.app).get("/demo/login?role=student")
        self.assertNotIn("Secure", r.header("Set-Cookie").split("; "))

    def test_secret_not_logged_on_failures(self):
        c = Client(self.app)
        _, q = self.start(c)
        self.fake.fail = True
        with self.assertLogs("n1.api.auth_google", level="DEBUG") as logs:
            self.callback(c, q)
        self.assertNotIn(CLIENT_SECRET, "\n".join(logs.output))

    def test_secret_file_with_wide_permissions_warns_without_value(self):
        f = self.tmp / "wide.txt"
        f.write_text("wide-secret-value\n")
        f.chmod(0o644)
        env = {"N1_GOOGLE_CLIENT_ID": "id", "N1_GOOGLE_CLIENT_SECRET_FILE": str(f), "N1_PUBLIC_BASE_URL": "https://x.example"}
        with self.assertLogs("n1.api.auth_google", level="WARNING") as logs:
            self.assertIsNotNone(load_google_config(env))
        text = "\n".join(logs.output)
        self.assertIn("0600", text)
        self.assertNotIn("wide-secret-value", text)
        f.chmod(0o600)
        with self.assertNoLogs("n1.api.auth_google", level="WARNING"):
            load_google_config(env)


class ExchangeCodeTest(unittest.TestCase):
    class _Resp:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n=-1):
            return self.body

    def test_fixed_url_post_and_no_custom_tls_context(self):
        seen = {}

        class Opener:
            def open(self, request, timeout=None):
                seen["url"] = request.full_url
                seen["method"] = request.get_method()
                seen["data"] = request.data
                return ExchangeCodeTest._Resp(b'{"id_token": "x"}')

        with unittest.mock.patch.object(auth_google, "_build_opener", return_value=Opener()):
            self.assertEqual(auth_google.exchange_code(CFG, "c0de"), {"id_token": "x"})
        self.assertEqual(seen["url"], "https://oauth2.googleapis.com/token")
        self.assertEqual(seen["method"], "POST")
        self.assertIn(b"code=c0de", seen["data"])
        # 本物の opener：リダイレクトに従わず、TLS の context を差し替えていない（既定の検証のまま）
        opener = auth_google._build_opener()
        self.assertTrue(any(isinstance(h, auth_google._NoRedirect) for h in opener.handlers))
        for h in opener.handlers:
            if isinstance(h, urllib.request.HTTPSHandler):
                ctx = h._context  # 既定の context（証明書とホスト名を検証する）。緩めていない
                if ctx is not None:
                    self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
                    self.assertTrue(ctx.check_hostname)
        self.assertIsNone(auth_google._NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://evil.example/"))

    def test_redirect_is_failure_without_secret_in_message(self):
        class Opener:
            def open(self, request, timeout=None):
                raise urllib.error.HTTPError(request.full_url, 302, "Found", {}, None)

        with unittest.mock.patch.object(auth_google, "_build_opener", return_value=Opener()):
            with self.assertRaises(auth_google.GoogleLoginError) as cm:
                auth_google.exchange_code(CFG, "c0de")
        self.assertNotIn(CLIENT_SECRET, str(cm.exception))


class GoogleDisabledTest(TempDirTest):
    def test_without_config_starts_and_hides_google(self):
        app = make_app(Config(data_dir=self.tmp / "data", secret=b"k" * 32, demo_materials_repo=REPO))
        c = Client(app)
        self.assertNotIn("/auth/google/start", c.get("/ui/login").text)
        self.assertEqual(c.get("/auth/google/start").status, 404)
        self.assertEqual(c.get("/auth/google/callback?state=a&code=b").status, 404)
        self.assertEqual(c.get("/demo/login?role=professor").status, 200)
        self.assertEqual(c.get("/me").json()["display_name"], "Demo Professor")


class RegistrationAndConfigTest(TempDirTest):
    def conn(self):
        c = db.connect(self.tmp / "n1.sqlite3")
        self.addCleanup(c.close)
        return c

    def test_registration_table_has_created_at_and_rejects_duplicates(self):
        conn = self.conn()
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(google_identities)")]
        self.assertIn("created_at_utc", cols)
        register_google_user(conn, sub="s1", display_name="A", role="student")
        with self.assertRaises(sqlite3.IntegrityError):
            register_google_user(conn, sub="s1", display_name="B", role="professor")
        # 失敗した登録は users にも残らない
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], 1)

    def test_invalid_role_rejected(self):
        with self.assertRaises(ValueError):
            register_google_user(self.conn(), sub="s", display_name="A", role="admin")

    def test_load_config_from_env(self):
        env = {"N1_GOOGLE_CLIENT_ID": "id", "N1_GOOGLE_CLIENT_SECRET": "sec", "N1_PUBLIC_BASE_URL": "https://x.example/"}
        cfg = load_google_config(env)
        self.assertEqual(cfg.redirect_uri, "https://x.example/auth/google/callback")
        self.assertNotIn("sec", repr(cfg))

    def test_load_config_secret_from_file(self):
        f = self.tmp / "secret.txt"
        f.write_text("file-secret\n")
        env = {"N1_GOOGLE_CLIENT_ID": "id", "N1_GOOGLE_CLIENT_SECRET_FILE": str(f), "N1_PUBLIC_BASE_URL": "https://x.example"}
        self.assertEqual(load_google_config(env).client_secret, "file-secret")

    def test_load_config_missing_parts_disables(self):
        self.assertIsNone(load_google_config({}))
        self.assertIsNone(load_google_config({"N1_GOOGLE_CLIENT_ID": "id", "N1_PUBLIC_BASE_URL": "https://x.example"}))
        self.assertIsNone(load_google_config({"N1_GOOGLE_CLIENT_ID": "id", "N1_GOOGLE_CLIENT_SECRET_FILE": str(self.tmp / "nope"), "N1_PUBLIC_BASE_URL": "https://x.example"}))


if __name__ == "__main__":
    unittest.main()
