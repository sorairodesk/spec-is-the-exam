"""Google ログイン（OpenID Connect の認可コードフロー。サーバー側、標準ライブラリだけ）。

    GET /auth/google/start     Google の認可 URL へ 302。state・nonce を作り、署名付きの短命 cookie に持つ
    GET /auth/google/callback  state を照合し、code を ID トークンに交換し、claims を確かめてログインさせる

- 取る scope は `openid email profile` だけ。利用者の識別は `sub`。メールアドレスでは照合しない。
- 教授か学生かは Google の情報ではなく、アプリ側の登録（google_identities と users.role）で決める。
  登録のない sub は授業に入れない（403 の画面）。登録は `register_google_user`（CLI は下の main）。
- client_id・client_secret は環境変数か、Git の対象外のファイル（パスを環境変数で示す）から読む。
  ログ・画面・例外の文には出さない（GoogleConfig の repr にも出さない）。
- 設定がなければ GoogleConfig は None になり、この 2 つの経路は 404。デモログインだけが動く。
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from n1.api import deps
from n1.web.render import escape
from n1.api.router import Request, Response, Router
from n1.contracts import InvalidRequest, NotFound
from n1.core import db
from n1.core.db import new_id

log = logging.getLogger(__name__)

router = Router()

AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")
SCOPE = "openid email profile"
CALLBACK_PATH = "/auth/google/callback"
START_PATH = "/auth/google/start"

OAUTH_COOKIE = "n1_oauth"
OAUTH_TTL_SECONDS = 600

ENV_CLIENT_ID = "N1_GOOGLE_CLIENT_ID"
ENV_CLIENT_SECRET = "N1_GOOGLE_CLIENT_SECRET"
ENV_CLIENT_SECRET_FILE = "N1_GOOGLE_CLIENT_SECRET_FILE"
ENV_PUBLIC_BASE_URL = "N1_PUBLIC_BASE_URL"


class GoogleLoginError(Exception):
    """ID トークンの検証に失敗した。message は固定の文だけにする（ログに出る。画面には出さない）。"""


# ---------------------------------------------------------------- 設定

@dataclass(frozen=True)
class GoogleConfig:
    client_id: str
    client_secret: str = field(repr=False)  # repr・ログに出さない
    redirect_uri: str

    def __post_init__(self) -> None:
        if not (self.client_id and self.client_secret and self.redirect_uri):
            raise ValueError("GoogleConfig の client_id・client_secret・redirect_uri は空にできない")


def redirect_uri_for(public_base_url: str) -> str:
    """Google Cloud の「承認済みのリダイレクト URI」に登録する値。"""
    return public_base_url.rstrip("/") + CALLBACK_PATH


def load_google_config(env: Mapping[str, str] | None = None) -> GoogleConfig | None:
    """環境変数から設定を作る。1 つでも足りなければ None（Google ログインを出さない）。

    client_secret は N1_GOOGLE_CLIENT_SECRET か、N1_GOOGLE_CLIENT_SECRET_FILE が示すファイルから読む。
    """
    env = os.environ if env is None else env
    client_id = (env.get(ENV_CLIENT_ID) or "").strip()
    base_url = (env.get(ENV_PUBLIC_BASE_URL) or "").strip()
    secret = (env.get(ENV_CLIENT_SECRET) or "").strip()
    secret_file = (env.get(ENV_CLIENT_SECRET_FILE) or "").strip()
    if not secret and secret_file:
        try:
            path = Path(secret_file).expanduser()
            if os.stat(path).st_mode & 0o077:
                log.warning("%s のファイルの権限が 0600 より広い。chmod 600 を推奨", ENV_CLIENT_SECRET_FILE)
            secret = path.read_text(encoding="utf-8").strip()
        except OSError:
            log.warning("%s のファイルを読めない。Google ログインは無効", ENV_CLIENT_SECRET_FILE)
            return None
    if not (client_id and secret and base_url):
        if client_id or secret or secret_file:
            log.warning("Google ログインの設定が足りない（%s・%s か %s・%s が要る）。Google ログインは無効",
                        ENV_CLIENT_ID, ENV_CLIENT_SECRET, ENV_CLIENT_SECRET_FILE, ENV_PUBLIC_BASE_URL)
        return None
    return GoogleConfig(client_id, secret, redirect_uri_for(base_url))


# ---------------------------------------------------------------- state・nonce の cookie

def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _mac(secret: bytes, payload: str) -> str:
    # セッション cookie の署名と取り違えないよう、別の用途の接頭辞を付ける
    return _b64(hmac.new(secret, b"n1-oauth:" + payload.encode(), hashlib.sha256).digest())


def sign_oauth_state(secret: bytes, state: str, nonce: str, *, now: float | None = None) -> str:
    exp = int((time.time() if now is None else now)) + OAUTH_TTL_SECONDS
    payload = _b64(json.dumps({"s": state, "n": nonce, "exp": exp}, separators=(",", ":")).encode())
    return f"{payload}.{_mac(secret, payload)}"


def verify_oauth_state(secret: bytes, token: str, *, now: float | None = None) -> tuple[str, str] | None:
    try:
        payload, mac = token.split(".", 1)
        if not hmac.compare_digest(mac, _mac(secret, payload)):
            return None
        data = json.loads(_unb64(payload))
        if (time.time() if now is None else now) > int(data["exp"]):
            return None
        state, nonce = data["s"], data["n"]
        return (state, nonce) if isinstance(state, str) and isinstance(nonce, str) and state and nonce else None
    except (ValueError, KeyError, TypeError):
        return None


def _oauth_cookie(ctx: deps.AppContext, value: str, max_age: int) -> tuple[str, str]:
    attrs = f"{OAUTH_COOKIE}={value}; Path=/auth/google; HttpOnly; SameSite=Lax; Max-Age={max_age}"
    if _secure(ctx):
        attrs += "; Secure"
    return ("Set-Cookie", attrs)


def _secure(ctx: deps.AppContext) -> bool:
    """--secure-cookies か、公開 URL（戻り先）が https のとき Secure にする。"""
    return ctx.config.secure_cookies or (ctx.google is not None and ctx.google.redirect_uri.startswith("https://"))


# ---------------------------------------------------------------- Google との通信（テストでは差し替える）

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """3xx に従わない（client_secret を含む POST を別の場所へ送らない）。3xx は HTTPError になり失敗扱い。"""

    def redirect_request(self, *args, **kwargs):
        return None


def _build_opener() -> urllib.request.OpenerDirector:
    # 既定の TLS の検証（証明書とホスト名）のまま。プロキシの環境変数などは既定の動作に従う。
    return urllib.request.build_opener(_NoRedirect)


def exchange_code(cfg: GoogleConfig, code: str) -> dict[str, Any]:
    """認可コードをトークンのエンドポイントで交換し、応答の JSON を返す。例外の文に secret は入れない。"""
    body = urllib.parse.urlencode(
        {
            "code": code,
            "client_id": cfg.client_id,
            "client_secret": cfg.client_secret,
            "redirect_uri": cfg.redirect_uri,
            "grant_type": "authorization_code",
        }
    ).encode()
    request = urllib.request.Request(
        TOKEN_ENDPOINT, data=body, method="POST", headers={"Content-Type": "application/x-www-form-urlencoded"}
    )
    try:
        with _build_opener().open(request, timeout=10) as resp:
            data = json.loads(resp.read(1 << 20).decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError):
        raise GoogleLoginError("Google との通信に失敗した") from None
    if not isinstance(data, dict):
        raise GoogleLoginError("Google の応答が不正")
    return data


# ---------------------------------------------------------------- ID トークンの検証

def decode_id_token_claims(id_token: Any) -> dict[str, Any]:
    """ID トークンの payload を読む。署名は検証しない。

    OIDC Core 3.1.3.7 の 6：ID トークンを、トークンのエンドポイントから TLS で直接受け取った場合は、
    TLS のサーバー検証を署名の検証の代わりにしてよい。ここで読むのは、そのエンドポイントの応答の
    id_token だけで、ブラウザなど第三者を通ってきたトークンは受け取らない。
    """
    try:
        _header, payload, _sig = id_token.split(".")
        claims = json.loads(_unb64(payload))
    except (ValueError, AttributeError, TypeError):
        raise GoogleLoginError("ID トークンが読めない") from None
    if not isinstance(claims, dict):
        raise GoogleLoginError("ID トークンが読めない")
    return claims


def validate_claims(claims: dict[str, Any], cfg: GoogleConfig, nonce: str, *, now: float | None = None) -> str:
    """iss・aud・exp・nonce を確かめ、sub を返す。"""
    now = time.time() if now is None else now
    if claims.get("iss") not in ISSUERS:
        raise GoogleLoginError("ID トークンの発行者が違う")
    aud = claims.get("aud")
    audiences = aud if isinstance(aud, list) else [aud]
    if cfg.client_id not in audiences:
        raise GoogleLoginError("ID トークンの宛先が違う")
    if len(audiences) > 1 and claims.get("azp") != cfg.client_id:
        raise GoogleLoginError("ID トークンの宛先が違う")
    exp = claims.get("exp")
    if isinstance(exp, bool) or not isinstance(exp, (int, float)) or now >= exp:
        raise GoogleLoginError("ID トークンの期限が切れている")
    got_nonce = claims.get("nonce")
    if not isinstance(got_nonce, str) or not hmac.compare_digest(got_nonce, nonce):
        raise GoogleLoginError("nonce が一致しない")
    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub:
        raise GoogleLoginError("ID トークンに sub がない")
    return sub


# ---------------------------------------------------------------- 登録

def register_google_user(conn, *, sub: str, display_name: str, role: str, course_id: str | None = None) -> str:
    """sub をアプリの利用者として登録する（users と google_identities、course_id があれば enrollments）。user_id を返す。"""
    if not sub or not display_name or role not in ("student", "professor"):
        raise ValueError("sub・display_name・role（student か professor）が要る")
    user_id = new_id("u_")
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES (?,?,?, 'google')", (user_id, display_name, role))
        conn.execute("INSERT INTO google_identities(sub, user_id) VALUES (?,?)", (sub, user_id))
        if course_id is not None:
            conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES (?,?,?)", (course_id, user_id, role))
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return user_id


def _consume_state(conn, state: str) -> bool:
    """state を使用済みにする。初めてなら True、すでに使っていれば False。ハッシュだけを保存する。"""
    try:
        conn.execute("INSERT INTO google_used_states(state_hash) VALUES (?)", (hashlib.sha256(state.encode()).hexdigest(),))
    except sqlite3.IntegrityError:
        return False
    return True


def _registered_user_id(conn, sub: str) -> str | None:
    row = conn.execute(
        "SELECT g.user_id FROM google_identities g JOIN users u ON u.user_id=g.user_id"
        " WHERE g.sub=? AND u.auth_kind='google'",
        (sub,),
    ).fetchone()
    return row["user_id"] if row else None


# ---------------------------------------------------------------- 経路

def _require_google(req: Request) -> GoogleConfig:
    cfg = getattr(req.ctx, "google", None)
    if cfg is None:
        raise NotFound("Google ログインは設定されていない")
    return cfg


def _page(status: int, title: str, message: str, headers: list[tuple[str, str]] | None = None) -> Response:
    body = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f"<title>{escape(title)}</title></head><body>"
        f"<h1>{escape(title)}</h1><p>{escape(message)}</p>"
        '<p><a href="/ui/login">Back to login</a></p></body></html>'
    )
    return Response.html(body, status, headers)


@router.get(START_PATH)
def google_start(req: Request) -> Response:
    cfg = _require_google(req)
    state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    query = urllib.parse.urlencode(
        {
            "client_id": cfg.client_id,
            "redirect_uri": cfg.redirect_uri,
            "response_type": "code",
            "scope": SCOPE,
            "state": state,
            "nonce": nonce,
        }
    )
    cookie = _oauth_cookie(req.ctx, sign_oauth_state(req.ctx.secret, state, nonce), OAUTH_TTL_SECONDS)
    return Response(302, b"", "text/plain; charset=utf-8", [("Location", f"{AUTH_ENDPOINT}?{query}"), cookie])


@router.get(CALLBACK_PATH)
def google_callback(req: Request) -> Response:
    cfg = _require_google(req)
    clear = _oauth_cookie(req.ctx, "", 0)  # state は 1 回だけ使う
    saved = verify_oauth_state(req.ctx.secret, req.cookies.get(OAUTH_COOKIE, ""))
    state = req.query_one("state")
    if saved is None or not state or not hmac.compare_digest(state, saved[0]):
        return _page(400, "Login failed", "The login request expired or did not match. Start again.", [clear])
    # state は DB にも使用済みとして記録し、同じ cookie の送り直し（再生）を拒む
    with deps.open_db(req) as conn:
        fresh = _consume_state(conn, state)
    if not fresh:
        return _page(400, "Login failed", "The login request expired or did not match. Start again.", [clear])
    if req.query_one("error"):
        return _page(403, "Login cancelled", "Google did not approve the login.", [clear])
    code = req.query_one("code")
    if not code:
        return _page(422, "Login failed", "Google did not return a login code. Start again.", [clear])
    exchange = req.ctx.config.google_exchange or exchange_code
    try:
        tokens = exchange(cfg, code)
        sub = validate_claims(decode_id_token_claims(tokens.get("id_token")), cfg, saved[1])
    except GoogleLoginError as exc:
        log.info("Google ログインを拒否: %s", exc)
        return _page(401, "Login failed", "Google could not confirm your identity. Start again.", [clear])
    except Exception:  # noqa: BLE001 - 交換の関数の失敗は詳細を出さない（secret を含みうる）
        log.warning("Google のトークン交換に失敗した")
        return _page(502, "Login failed", "Could not complete the login with Google.", [clear])
    with deps.open_db(req) as conn:
        user_id = _registered_user_id(conn, sub)
    if user_id is None:
        # sub（不変の識別子。メールではない）を見せ、教授が register できるようにする
        return _page(403, "Not registered", f"This Google account is not registered for the course. Your account ID (sub): {sub}", [clear])
    name, value = deps.session_cookie_header(req.ctx, user_id)
    if _secure(req.ctx) and "; Secure" not in value:
        value += "; Secure"
    return Response(303, b"", "text/plain; charset=utf-8", [("Location", "/ui/"), (name, value), clear])


# ---------------------------------------------------------------- 登録の CLI

def main(argv: list[str] | None = None) -> int:
    """python3 -m n1.api.auth_google register --data DIR --sub SUB --name NAME --role student|professor [--course C]"""
    parser = argparse.ArgumentParser(description="Google アカウント（sub）をアプリの利用者として登録する")
    sub_parsers = parser.add_subparsers(dest="command", required=True)
    reg = sub_parsers.add_parser("register")
    reg.add_argument("--data", required=True)
    reg.add_argument("--sub", required=True)
    reg.add_argument("--name", required=True)
    reg.add_argument("--role", required=True, choices=("student", "professor"))
    reg.add_argument("--course", default=None, help="所属させるコースの ID")
    args = parser.parse_args(argv)
    path = Path(args.data).expanduser() / "n1.sqlite3"
    with contextlib.closing(db.connect(path)) as conn:
        user_id = register_google_user(conn, sub=args.sub, display_name=args.name, role=args.role, course_id=args.course)
    print(user_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
