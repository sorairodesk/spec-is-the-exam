"""学生のプロジェクトの取り込み（interfaces §9.8「取り込み（L3）」）。

提出の方法（フォルダ、ZIP、GitHub の公開リポジトリ）を、凍結に渡す同じ形にそろえる。

    Submission = {"code_files": {path: str}, "test_files": {path: str}, "source": dict, "skipped": [path]}

学生のファイルはバイト列として読むだけで、展開先のディレクトリも作らない。import も実行もせず、
ZIP の中の hook・submodule・LFS・スクリプトも動かさない。拒否は IntakeError（HTTP と画面では 422）で、
reason をそのまま見せる。
"""

from __future__ import annotations

import hashlib
import http.client
import io
import json
import re
import stat
import socket
import threading
import time
import zipfile
import zlib
from typing import Callable, Iterable
from urllib.parse import quote, urljoin, urlsplit

from n1.contracts import InvalidRequest

SUBMISSION_FILE = "library_submission.py"

FILE_LIMIT = 64                     # コード・テストそれぞれのファイル数（凍結の FILE_LIMIT と同じ）
FILE_BYTES = 256 * 1024             # .py の1ファイル
TOTAL_PY_BYTES = 2 * 1024 * 1024    # .py の合計
ZIP_BYTES = 8 * 1024 * 1024         # ZIP そのもの
UNZIPPED_BYTES = 16 * 1024 * 1024   # 展開後の合計
ZIP_ENTRIES = 2000                  # ZIP のエントリ数（ディレクトリも数える）
GITHUB_TIMEOUT = 30.0               # GitHub からの取得の合計（秒）
API_BYTES = 1024 * 1024             # commits API の応答
MAX_REDIRECTS = 5

GITHUB_HOST = "github.com"
API_HOST = "api.github.com"
CODELOAD_HOST = "codeload.github.com"
# リダイレクトで移ってよい先。どれも GitHub の中で、ほかのホストへは移らない。
REDIRECT_HOSTS = frozenset({GITHUB_HOST, API_HOST, CODELOAD_HOST})

_NAME = re.compile(r"[A-Za-z0-9_.-]+")
_SHA = re.compile(r"[0-9a-fA-F]{40}")
_REF = re.compile(r"[A-Za-z0-9._/-]+")
_GITHUB_URL = re.compile(r"https://github\.com/([^/?#]+)/([^/?#]+?)(?:\.git)?/?")


class IntakeError(InvalidRequest):
    """取り込みの拒否。reason は学生にそのまま見せる文。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


Fetch = Callable[[str], tuple]


# ---------------------------------------------------------------- フォルダ・展開後の共通の入口

def _check_path(path) -> list[str]:
    """パスを要素に分ける。絶対パス、`..`・`.`・空の要素、NUL、バックスラッシュは拒否する。"""
    if not isinstance(path, str) or not path:
        raise IntakeError("ファイルのパスが空")
    if "\0" in path:
        raise IntakeError(f"ファイルのパスに NUL がある: {path!r}")
    if "\\" in path:
        raise IntakeError(f"ファイルのパスにバックスラッシュがある（/ 区切りにする）: {path}")
    if path.startswith("/") or re.match(r"[A-Za-z]:", path):
        raise IntakeError(f"絶対パスは使えない: {path}")
    parts = path.split("/")
    for part in parts:
        if part == "..":
            raise IntakeError(f"パスに .. は使えない: {path}")
        if part in ("", "."):
            raise IntakeError(f"パスに空の要素か . がある: {path}")
    return parts


def _is_ignored(parts: list[str]) -> bool:
    """__pycache__、.git、隠しフォルダ・隠しファイル（. で始まる要素）。"""
    return any(p.startswith(".") or p == "__pycache__" for p in parts)


def _is_test(parts: list[str]) -> bool:
    name = parts[-1]
    return "tests" in parts[:-1] or name.startswith("test_") or name.endswith("_test.py")


def _decode(path: str, data: bytes) -> str:
    if b"\0" in data:
        raise IntakeError(f"{path} に NUL がある（テキストのファイルではない）")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise IntakeError(f"{path} が UTF-8 で読めない（{exc.start} バイト目）") from exc
    return text[1:] if text.startswith("﻿") else text


JUSTFILE_NAMES = ("justfile", "Justfile")
JUSTFILE_BYTES = 64 * 1024          # justfile を読む上限（超えたら recipes は調べない）
_RECIPES = ("setup", "run")


def _recipe_pattern(name: str) -> re.Pattern:
    # 行頭の recipe 定義。`name:`・`name *args:`・`name port="8000":`・`@name:`。`name := 値`（変数）は除く。
    return re.compile(rf"^@?{name}(?!\s*:=)(?=[ \t:])[^\n]*?:(?!=)", re.MULTILINE)


_RECIPE_PATTERNS = {name: _recipe_pattern(name) for name in _RECIPES}
# コメント・文字列・括弧・行の区切り。閉じていない文字列は末尾まで続くとみなす（\Z）。
# 二重引用符は \ のエスケープがあり、単一引用符（と '''）は just では raw。どれも複数行になりうる。
_JUST_TOKEN = re.compile(
    r"""(?P<comment>\#[^\n]*)
    |(?P<string>\"\"\"(?:\\.|[^\\])*?(?:\"\"\"|\\?\Z)
        |\'\'\'.*?(?:\'\'\'|\Z)
        |```.*?(?:```|\Z)
        |"(?:\\.|[^"\\])*(?:"|\\?\Z)
        |'[^']*(?:'|\Z)
        |`[^`]*(?:`|\Z))
    |(?P<open>[(\[{])
    |(?P<close>[)\]}])
    |(?P<continued>\\\r?\n)
    |(?P<newline>\n)
    |(?P<other>[^\#"'`()\[\]{}\\\n]+|.)""",
    re.DOTALL | re.VERBOSE,
)


def _without_strings(text: str) -> str:
    """コメントを消し、文字列の中身を空にする。recipe の本体の行は、引用符を解釈せずに捨てる。"""
    out: list[str] = []
    pos, depth, line_start = 0, 0, True
    while pos < len(text):
        if line_start and depth == 0 and text[pos] in " \t":  # 本体の行（シェルの引用符は対とは限らない）
            end = text.find("\n", pos)
            pos = len(text) if end < 0 else end
            line_start = False
            continue
        m = _JUST_TOKEN.match(text, pos)
        pos = m.end()
        kind = m.lastgroup
        line_start = kind == "newline"
        if kind == "open":
            depth += 1
        elif kind == "close":
            depth = max(depth - 1, 0)
        if kind == "string":
            out.append('""')
        elif kind == "continued":
            out.append(" ")
        elif kind != "comment":
            out.append(m.group())
    return "".join(out)


def inspect_justfile(items: list[tuple[list[str], bytes]]) -> dict:
    """最上位の justfile を静的に調べる。読むだけで、実行も just の呼び出しもしない。

    {"justfile": bool, "recipes": {"setup": bool, "run": bool} | None}。
    recipes が None なのは、justfile はあるが大きすぎるか UTF-8 で読めず、調べていないとき。
    """
    found = [(parts, data) for parts, data in items if len(parts) == 1 and parts[0] in JUSTFILE_NAMES]
    if len(found) > 1:  # 入力の順で結果が変わらないよう、曖昧な提出は拒否する
        raise IntakeError("最上位に justfile と Justfile の両方がある（どちらか1つにする）")
    if found:
        data = found[0][1]
        if len(data) > JUSTFILE_BYTES:
            return {"justfile": True, "recipes": None}
        try:
            text = _without_strings(data.decode("utf-8"))
        except UnicodeDecodeError:
            return {"justfile": True, "recipes": None}
        return {"justfile": True, "recipes": {n: bool(p.search(text)) for n, p in _RECIPE_PATTERNS.items()}}
    return {"justfile": False, "recipes": {n: False for n in _RECIPES}}


def from_entries(entries: Iterable[tuple[str, bytes]], *, source: dict | None = None) -> dict:
    """フォルダのアップロードと ZIP の展開後の共通の入口。entries は (相対パス, 中身のバイト列)。

    - 全員が同じ最上位のフォルダの下にあれば、その1段を外す（GitHub の ZIP の repo-sha/ もこれで外れる）。
    - .py だけを取る。ほかと、__pycache__・.git・隠しフォルダの下のものは skipped に入れる。
    - tests フォルダの下か、test_*.py・*_test.py ならテスト、それ以外はコード。
    - 最上位に library_submission.py がなければ拒否する。
    """
    items: list[tuple[list[str], bytes]] = []
    seen: set[str] = set()
    for path, data in entries:
        parts = _check_path(path)
        if not isinstance(data, (bytes, bytearray)):
            raise IntakeError(f"{path} の中身がバイト列ではない")
        if path in seen:
            raise IntakeError(f"同じパスが2回ある: {path}")
        seen.add(path)
        items.append((parts, bytes(data)))
    if not items:
        raise IntakeError("ファイルが1つもない")

    tops = {parts[0] for parts, _ in items}
    if len(tops) == 1 and all(len(parts) > 1 for parts, _ in items) and not _is_ignored([next(iter(tops))]):
        items = [(parts[1:], data) for parts, data in items]

    code: dict[str, str] = {}
    tests: dict[str, str] = {}
    skipped: list[str] = []
    total = 0
    for parts, data in sorted(items, key=lambda x: x[0]):
        path = "/".join(parts)
        if _is_ignored(parts) or not parts[-1].endswith(".py"):
            skipped.append(path)
            continue
        if len(data) > FILE_BYTES:
            raise IntakeError(f"{path} が大きすぎる（1ファイル {FILE_BYTES // 1024} KiB まで）")
        total += len(data)
        if total > TOTAL_PY_BYTES:
            raise IntakeError(f".py の合計が大きすぎる（{TOTAL_PY_BYTES // (1024 * 1024)} MiB まで）")
        (tests if _is_test(parts) else code)[path] = _decode(path, data)

    if len(code) > FILE_LIMIT:
        raise IntakeError(f"コードのファイルが多すぎる（{len(code)} 個。{FILE_LIMIT} 個まで）")
    if len(tests) > FILE_LIMIT:
        raise IntakeError(f"テストのファイルが多すぎる（{len(tests)} 個。{FILE_LIMIT} 個まで）")
    if SUBMISSION_FILE not in code:
        raise IntakeError(f"最上位に {SUBMISSION_FILE} がない（採点の入口として必要）")
    out_source = dict(source) if source is not None else {"kind": "folder"}
    out_source.update(inspect_justfile(items))
    return {
        "code_files": code,
        "test_files": tests,
        "source": out_source,
        "skipped": skipped,
    }


# ---------------------------------------------------------------- ZIP

def _zip_entries(data: bytes) -> list[tuple[str, bytes]]:
    """ZIP を検査しながらメモリ上で展開する。ファイルシステムには書かない。"""
    if not isinstance(data, (bytes, bytearray)):
        raise IntakeError("ZIP の中身がバイト列ではない")
    if len(data) > ZIP_BYTES:
        raise IntakeError(f"ZIP が大きすぎる（{ZIP_BYTES // (1024 * 1024)} MiB まで）")
    try:
        zf = zipfile.ZipFile(io.BytesIO(bytes(data)))
    except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError, EOFError) as exc:
        raise IntakeError("ZIP として読めない") from exc
    with zf:
        infos = zf.infolist()
        if len(infos) > ZIP_ENTRIES:
            raise IntakeError(f"ZIP のエントリが多すぎる（{ZIP_ENTRIES} 個まで）")
        # 先にすべての名前と属性を調べる（1つでも危ないものがあれば、何も展開しない）
        for info in infos:
            name = info.orig_filename
            if "\0" in name:
                raise IntakeError("ZIP のエントリ名に NUL がある")
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise IntakeError(f"この圧縮方式の ZIP は使えない（無圧縮か deflate だけ）: {name}")
            if info.flag_bits & 0x1:
                raise IntakeError("暗号化した ZIP は使えない")
            if stat.S_ISLNK(info.external_attr >> 16):
                raise IntakeError(f"ZIP にシンボリックリンクがある: {name}")
            _check_path(name[:-1] if info.is_dir() and name.endswith("/") else name)
        if sum(i.file_size for i in infos) > UNZIPPED_BYTES:
            raise IntakeError(f"展開後の合計が大きすぎる（{UNZIPPED_BYTES // (1024 * 1024)} MiB まで）")

        out: list[tuple[str, bytes]] = []
        total = 0
        for info in infos:
            if info.is_dir():
                continue
            chunks = []
            try:
                with zf.open(info) as f:  # 宣言のサイズは信じず、読んだ量で止める
                    while True:
                        chunk = f.read(64 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > UNZIPPED_BYTES:
                            raise IntakeError(
                                f"展開後の合計が大きすぎる（{UNZIPPED_BYTES // (1024 * 1024)} MiB まで）")
                        chunks.append(chunk)
            except IntakeError:
                raise
            except (zipfile.BadZipFile, NotImplementedError, RuntimeError, ValueError, EOFError, OSError, zlib.error) as exc:
                raise IntakeError(f"ZIP のエントリを読めない: {info.orig_filename}") from exc
            out.append((info.orig_filename, b"".join(chunks)))
    return out


def from_zip(data: bytes) -> dict:
    """ZIP の提出。source は {"kind": "zip", "sha256": ZIP の sha256}。"""
    entries = _zip_entries(data)
    return from_entries(entries, source={"kind": "zip", "sha256": hashlib.sha256(bytes(data)).hexdigest()})


# ---------------------------------------------------------------- GitHub

def parse_github_url(url) -> tuple[str, str]:
    """https://github.com/<owner>/<repo>（末尾の / と .git は許す）から (owner, repo)。"""
    if not isinstance(url, str):
        raise IntakeError("GitHub の URL が文字列ではない")
    m = _GITHUB_URL.fullmatch(url.strip())
    if m is None:
        raise IntakeError("URL は https://github.com/<owner>/<repo> の形だけを受け付ける")
    owner, repo = m.group(1), m.group(2)
    for label, value in (("owner", owner), ("repo", repo)):
        if not _NAME.fullmatch(value) or value in (".", ".."):
            raise IntakeError(f"{label} に使えない文字がある（英数字と _ . - だけ）")
    return owner, repo


def _check_ref(ref) -> str:
    """ブランチ・タグ・40桁の SHA。git の参照名として危ないものは拒否する。"""
    if not isinstance(ref, str) or not ref.strip():
        raise IntakeError("ブランチ・タグ・コミットのどれかを指定する")
    ref = ref.strip()
    if (len(ref) > 255 or not _REF.fullmatch(ref) or ".." in ref or "//" in ref
            or ref.startswith(("/", "-", ".")) or ref.endswith(("/", ".", ".lock"))):
        raise IntakeError("ブランチ・タグ・コミットの名前に使えない文字がある")
    return ref


def _header(headers, name: str):
    if headers is None:
        return None
    items = headers.items() if hasattr(headers, "items") else headers
    for key, value in items:
        if str(key).lower() == name:
            return value
    return None


def _check_target(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in REDIRECT_HOSTS or parts.username or parts.password \
            or parts.port not in (None, 443):
        raise IntakeError("GitHub の外へのリダイレクトは受け付けない")


def _default_fetch(deadline: float, limit: int) -> Fetch:
    """http.client で1回だけ取る（リダイレクトは追わない。from_github が許す先だけ追う）。トークンは送らない。"""

    def fetch(url: str):
        parts = urlsplit(url)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("時間切れ")
        conn = http.client.HTTPSConnection(parts.hostname, timeout=remaining)
        expired = threading.Event()

        def cut() -> None:  # 期限が来たら、読み出しで待っているソケットを閉じて起こす
            expired.set()
            sock = getattr(conn, "sock", None)
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        timer = threading.Timer(remaining, cut)
        timer.daemon = True
        timer.start()
        try:
            path = parts.path + (f"?{parts.query}" if parts.query else "")
            conn.request("GET", path or "/", headers={
                "User-Agent": "n1-intake", "Accept": "*/*", "Accept-Encoding": "identity",
            })
            resp = conn.getresponse()
            headers = {k.lower(): v for k, v in resp.getheaders()}
            if resp.status != 200:
                return resp.status, headers, b""
            chunks, size = [], 0
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError("時間切れ")
                sock = getattr(conn, "sock", None)
                if sock is not None:
                    sock.settimeout(left)
                chunk = resp.read1(64 * 1024)  # 1回の recv だけ。read(n) は n バイト揃うまで待つ
                if not chunk:
                    break
                size += len(chunk)
                chunks.append(chunk)
                if size > limit:  # 上限を1バイトでも超えたら読むのをやめる（呼び出し側が拒否する）
                    break
            return resp.status, headers, b"".join(chunks)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            if expired.is_set() and not isinstance(exc, TimeoutError):
                raise TimeoutError("時間切れ") from exc
            raise
        finally:
            timer.cancel()
            conn.close()

    return fetch


def _get(url: str, *, fetch: Fetch | None, deadline: float, limit: int, what: str) -> bytes:
    for _ in range(MAX_REDIRECTS + 1):
        _check_target(url)
        if time.monotonic() > deadline:
            raise IntakeError("GitHub からの取得が時間切れ（合計 30 秒まで）")
        getter = fetch or _default_fetch(deadline, limit)
        try:
            status, headers, body = getter(url)
        except TimeoutError as exc:
            raise IntakeError("GitHub からの取得が時間切れ（合計 30 秒まで）") from exc
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise IntakeError(f"GitHub から{what}を取得できない") from exc
        if time.monotonic() > deadline:
            raise IntakeError("GitHub からの取得が時間切れ（合計 30 秒まで）")
        if status in (301, 302, 303, 307, 308):
            location = _header(headers, "location")
            if not location:
                raise IntakeError(f"GitHub から{what}を取得できない（リダイレクト先がない）")
            url = urljoin(url, str(location))
            continue
        if status == 404:
            raise IntakeError("リポジトリか ref が見つからない（公開リポジトリだけを受け付ける）")
        if status in (401, 403, 451):
            raise IntakeError("リポジトリを読めない（公開リポジトリだけを受け付ける。アクセスの制限の可能性もある）")
        if status != 200:
            raise IntakeError(f"GitHub から{what}を取得できない（HTTP {status}）")
        body = bytes(body or b"")
        if len(body) > limit:
            raise IntakeError(f"{what}が大きすぎる（{limit // (1024 * 1024)} MiB まで）")
        return body
    raise IntakeError("リダイレクトが多すぎる")


def from_github(url: str, ref: str, *, fetch: Fetch | None = None) -> dict:
    """GitHub の公開リポジトリから取り込む。

    commits API で ref をコミットの SHA に決め、codeload からその SHA の ZIP を取って from_zip と同じ検査を通す。
    source に commit_sha と zip_sha256 を残すので、提出のあとに push されても凍結した版は変わらない。
    fetch(url) -> (status, headers, body) は差し替え口（テストはネットワークを使わない）。
    """
    owner, repo = parse_github_url(url)
    ref = _check_ref(ref)
    deadline = time.monotonic() + GITHUB_TIMEOUT

    api = f"https://{API_HOST}/repos/{owner}/{repo}/commits/{quote(ref, safe='/')}"
    body = _get(api, fetch=fetch, deadline=deadline, limit=API_BYTES, what="コミット")
    try:
        sha = json.loads(body.decode("utf-8")).get("sha")
    except (UnicodeDecodeError, ValueError, AttributeError) as exc:
        raise IntakeError("GitHub の応答を読めない") from exc
    if not isinstance(sha, str) or not _SHA.fullmatch(sha):
        raise IntakeError("GitHub の応答にコミットの SHA がない")
    sha = sha.lower()
    if _SHA.fullmatch(ref) and ref.lower() != sha:
        raise IntakeError("指定したコミットと GitHub の応答のコミットが違う")

    archive = f"https://{CODELOAD_HOST}/{owner}/{repo}/zip/{sha}"
    data = _get(archive, fetch=fetch, deadline=deadline, limit=ZIP_BYTES, what="ZIP")
    entries = _zip_entries(data)
    return from_entries(entries, source={
        "kind": "github",
        "repo": f"{owner}/{repo}",
        "ref": ref,
        "commit_sha": sha,
        "zip_sha256": hashlib.sha256(data).hexdigest(),
    })
