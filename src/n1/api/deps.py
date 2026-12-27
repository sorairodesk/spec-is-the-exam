"""アプリの共有部品: 設定、DB 接続、署名付き cookie の認証、必須ヘッダの読み取り。"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from n1.api.demo import DEMO_SELECTED_CARD, DemoMaterials, DemoMaterialsError
from n1.api.router import Request
from n1.contracts import RUNNER_MODES, InvalidRequest, Unauthenticated
from n1.core import db, manifest
from n1.core.evidence import EvidenceStore
from n1.runner import service as runner_service

if TYPE_CHECKING:
    from n1.api.auth_google import GoogleConfig

COOKIE_NAME = "n1_session"
SESSION_TTL_SECONDS = 12 * 3600

ROUTERS = ["n1.api.routes_spec", "n1.api.routes_change", "n1.api.routes_grading", "n1.api.routes_ui"]


@dataclass
class Config:
    data_dir: Path
    secret: bytes | None = None
    secure_cookies: bool = False
    routers: list[str] = field(default_factory=lambda: list(ROUTERS))
    # 12 MiB：ZIP（8 MiB まで）の multipart と、URL エンコードした貼り付けが入る大きさ（interfaces §9.8）
    max_body_bytes: int = 12 << 20
    # 合成デモ（n1.api.demo）。止めるのは demo_enabled=False のときだけ。
    # 教材のリポジトリは None なら n1 パッケージの位置から探す（src/n1 の 2 つ上）。
    # commit は None ならカードごとの固定 commit（n1.api.demo の DEMO_CARD_COMMITS）。
    demo_enabled: bool = True
    demo_materials_repo: Path | None = None
    demo_materials_commit: str | None = None
    demo_card: str = DEMO_SELECTED_CARD
    # 契約 Run の実行方式（interfaces §9.6）。テストで Podman を要らないよう、ここの既定は fake。
    # 本番の起動（serve.py）の既定は podman。
    runner_mode: str = "fake"
    # Google ログイン（n1.api.auth_google）。None なら無効で、デモログインだけが動く。
    # 環境変数からの読み込みは serve.py が load_google_config() で行う（テストが環境に左右されないように）。
    google: "GoogleConfig | None" = None
    # トークン交換の関数 (GoogleConfig, code) -> 応答の dict。None なら本物の Google へ通信する。テストで差し替える。
    google_exchange: "Callable[[GoogleConfig, str], dict] | None" = None
    # 記述の「主張の確かめ」（AI の判定）。off｜replay。live は未実装なので起動時に止める。
    # claim_checker が None なら保存済みの結果の再生（n1.grading.claims.replay_checker）。テストで差し替える。
    claim_checks: str = "replay"
    claim_checker: "Callable[[dict], dict] | None" = None

    def __post_init__(self) -> None:
        if self.runner_mode not in RUNNER_MODES:
            raise ValueError(f"runner_mode は {RUNNER_MODES} のどれか: {self.runner_mode!r}")
        if self.claim_checks not in ("off", "replay"):
            raise ValueError(f"claim_checks は off か replay（live は未実装）: {self.claim_checks!r}")
        self.data_dir = Path(self.data_dir).expanduser()
        if self.demo_materials_repo is not None:
            self.demo_materials_repo = Path(self.demo_materials_repo).expanduser()


@dataclass(frozen=True)
class User:
    user_id: str
    role: str
    display_name: str


class AppContext:
    def __init__(self, config: Config):
        self.config = config
        self.google = config.google
        config.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db_path = config.data_dir / "n1.sqlite3"
        self.evidence = EvidenceStore(config.data_dir / "evidence.git")
        if config.secret is not None:
            self.secret = _check_secret(config.secret, "Config.secret")
        else:
            self.secret = self._load_secret(config.data_dir / "secret.key")
        with contextlib.closing(db.connect(self.db_path)) as conn:  # スキーマを先に適用しておく
            if config.demo_enabled:
                try:
                    manifest.check_card_storable(conn, config.demo_card)
                except InvalidRequest as exc:
                    raise DemoMaterialsError(str(exc)) from exc
        # contract_run(runner=None) の実行方式を決める（interfaces §9.6）。
        # 呼ばなければ L2 の既定の fake のままになり、本番でも Podman を使わない。
        runner_service.configure(config.runner_mode)
        # 教材を読めなければ DemoMaterialsError で起動を止める
        self.demo: DemoMaterials | None = None
        if config.demo_enabled:
            self.demo = DemoMaterials(config.demo_materials_repo, config.demo_materials_commit, config.demo_card)

    @staticmethod
    def _load_secret(path: Path) -> bytes:
        """署名鍵を読む。なければ一時ファイルに書き終えてから原子的に置く。

        置くのは os.link（既存なら失敗する）で、同時起動で先に置かれた鍵を上書きしない。
        既存の鍵が短い（32 バイト未満）か、権限が 0600 でなければ起動を拒否する（自動レビュー PR #3 P1）。
        """
        if not path.exists():
            _create_secret(path)
        return _read_secret(path)

    def connect(self) -> sqlite3.Connection:
        return db.connect(self.db_path)


MIN_SECRET_BYTES = 32


class SecretKeyError(RuntimeError):
    """署名鍵ファイルが使えない（起動を止める）。"""


def _check_secret(secret: bytes, where: str) -> bytes:
    if not isinstance(secret, bytes) or len(secret) < MIN_SECRET_BYTES:
        raise SecretKeyError(f"{where}: 署名鍵が {MIN_SECRET_BYTES} バイト未満")
    return secret


def _read_secret(path: Path) -> bytes:
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode):
        raise SecretKeyError(f"{path}: 通常のファイルではない")
    if stat.S_IMODE(st.st_mode) != 0o600:
        raise SecretKeyError(f"{path}: 権限が 0600 ではない（{oct(stat.S_IMODE(st.st_mode))}）")
    if st.st_uid != os.getuid():
        raise SecretKeyError(f"{path}: 所有者が実行ユーザーではない")
    return _check_secret(path.read_bytes(), str(path))


def _create_secret(path: Path) -> None:
    key = secrets.token_bytes(MIN_SECRET_BYTES)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(key)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)  # umask に左右されない
        # 同時起動で先に置かれていれば、そちらを使う（上書きしない）
        try:
            os.link(tmp, path)
        except FileExistsError:
            pass
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
    dir_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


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
    if not request_id or len(request_id) > 200 or not request_id.isascii() or not request_id.isprintable():
        raise InvalidRequest("X-Request-Id が必要")
    raw = (req.header("if-match") or "").strip()
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        raw = raw[1:-1]
    # ASCII の数字だけ・9 桁まで（isdigit は全角数字や上付き数字も通し、長い桁は int() が失敗する）
    if not _REVISION.fullmatch(raw):
        raise InvalidRequest("If-Match に revision（9 桁までの整数）が必要")
    try:
        return request_id, int(raw)
    except ValueError as exc:
        raise InvalidRequest("If-Match の revision を整数にできない") from exc


_REVISION = re.compile(r"[0-9]{1,9}")
