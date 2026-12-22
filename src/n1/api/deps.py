"""アプリの共有部品: 設定、DB 接続、署名付き cookie の認証、必須ヘッダの読み取り。"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from n1.api.router import Request
from n1.contracts import InvalidRequest, Unauthenticated
from n1.core import db
from n1.core.evidence import EvidenceStore

COOKIE_NAME = "n1_session"
SESSION_TTL_SECONDS = 12 * 3600

ROUTERS = ["n1.api.routes_spec", "n1.api.routes_change", "n1.api.routes_grading", "n1.api.routes_ui"]


@dataclass
class Config:
    data_dir: Path
    secret: bytes | None = None
    secure_cookies: bool = False
    routers: list[str] = field(default_factory=lambda: list(ROUTERS))
    max_body_bytes: int = 1 << 20

    def __post_init__(self) -> None:
        self.data_dir = Path(self.data_dir).expanduser()


@dataclass(frozen=True)
class User:
    user_id: str
    role: str
    display_name: str


class AppContext:
    def __init__(self, config: Config):
        self.config = config
        config.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = config.data_dir / "n1.sqlite3"
        self.evidence = EvidenceStore(config.data_dir / "evidence.git")
        self.secret = config.secret or self._load_secret(config.data_dir / "secret.key")
        with contextlib.closing(db.connect(self.db_path)):
            pass  # スキーマを先に適用しておく

    @staticmethod
    def _load_secret(path: Path) -> bytes:
        if path.exists():
            return path.read_bytes()
        key = secrets.token_bytes(32)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(key)
        return key

    def connect(self) -> sqlite3.Connection:
        return db.connect(self.db_path)


# ---------------------------------------------------------------- 署名付き cookie

def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign_session(secret: bytes, user_id: str, *, now: float | None = None) -> str:
    payload = _b64(json.dumps({"uid": user_id, "iat": int(now if now is not None else time.time())}, separators=(",", ":")).encode())
    mac = _b64(hmac.new(secret, payload.encode(), hashlib.sha256).digest())
    return f"{payload}.{mac}"


def verify_session(secret: bytes, token: str, *, now: float | None = None) -> str | None:
    try:
        payload, mac = token.split(".", 1)
        expected = _b64(hmac.new(secret, payload.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(mac, expected):
            return None
        data = json.loads(_unb64(payload))
        if (now if now is not None else time.time()) - int(data["iat"]) > SESSION_TTL_SECONDS:
            return None
        uid = data["uid"]
        return uid if isinstance(uid, str) and uid else None
    except (ValueError, KeyError, TypeError):
        return None


def session_cookie_header(ctx: AppContext, user_id: str) -> tuple[str, str]:
    value = sign_session(ctx.secret, user_id)
    attrs = f"{COOKIE_NAME}={value}; Path=/; HttpOnly; SameSite=Lax; Max-Age={SESSION_TTL_SECONDS}"
    if ctx.config.secure_cookies:
        attrs += "; Secure"
    return ("Set-Cookie", attrs)


# ---------------------------------------------------------------- 認証・DB

def current_user(req: Request, conn: sqlite3.Connection) -> User | None:
    token = req.cookies.get(COOKIE_NAME)
    if not token:
        return None
    uid = verify_session(req.ctx.secret, token)
    if uid is None:
        return None
    row = conn.execute("SELECT user_id, role, display_name FROM users WHERE user_id=?", (uid,)).fetchone()
    return User(row["user_id"], row["role"], row["display_name"]) if row else None


def require_user(req: Request, conn: sqlite3.Connection) -> User:
    user = current_user(req, conn)
    if user is None:
        raise Unauthenticated("ログインが必要")
    return user


@contextlib.contextmanager
def open_db(req: Request):
    conn = req.ctx.connect()
    try:
        yield conn
    finally:
        conn.close()


# ---------------------------------------------------------------- 状態を変える要求の必須ヘッダ

def mutation_headers(req: Request) -> tuple[str, int]:
    """(X-Request-Id, If-Match の revision)。欠落・不正は 422。"""
    request_id = (req.header("x-request-id") or "").strip()
    if not request_id or len(request_id) > 200:
        raise InvalidRequest("X-Request-Id が必要")
    raw = (req.header("if-match") or "").strip().strip('"')
    if not raw.isdigit():
        raise InvalidRequest("If-Match に revision（整数）が必要")
    return request_id, int(raw)
