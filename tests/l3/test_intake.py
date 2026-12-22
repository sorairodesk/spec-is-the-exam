"""学生のプロジェクトの取り込み（interfaces §9.8「取り込み（L3）」）。

ZIP はメモリ上で作って渡し、ファイルシステムには展開しない。GitHub は fetch を差し替え、ネットワークを使わない。
学生のファイルは読むだけで、import も実行もしない。
"""

from __future__ import annotations

import hashlib
import io
import json
import stat
import struct
import unittest
import zipfile
from unittest import mock

from n1.contracts import InvalidRequest
from n1.specgate import intake
from n1.specgate.intake import IntakeError, from_entries, from_github, from_zip

SHA = "0123456789abcdef0123456789abcdef01234567"

PROJECT = {
    "library_submission.py": "from ops.loans import borrow\n",
    "ops/__init__.py": "",
    "ops/loans.py": "def borrow(state, copy_id, borrower_id, *, on):\n    return state\n",
    "tests/test_loans.py": "def test_borrow():\n    assert True\n",
    "tests/unit/check_more.py": "def test_more():\n    assert 1\n",
    "loans_test.py": "def test_x():\n    assert 1\n",
    "README.md": "# readme\n",
    ".git/config": "[core]\n",
    ".github/workflows/ci.py": "print('x')\n",
    "ops/__pycache__/loans.cpython-312.pyc": "\0\0",
}


def entries(files: dict, prefix: str = "") -> list[tuple[str, bytes]]:
    return [(prefix + p, t.encode("utf-8")) for p, t in files.items()]


def make_zip(items, *, dirs=()) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for d in dirs:
            zf.writestr(zipfile.ZipInfo(d), b"")
        for item in items:
            if isinstance(item, zipfile.ZipInfo):
                zf.writestr(item, b"target.py")
            else:
                zf.writestr(item[0], item[1])
    return buf.getvalue()


def patch_central(data: bytes, offset: int, fmt: str, value) -> bytes:
    """最初の中央ディレクトリのヘッダーの値を書き換える（細工した ZIP を作るため）。"""
    at = data.index(b"PK\x01\x02") + offset
    return data[:at] + struct.pack(fmt, value) + data[at + struct.calcsize(fmt):]


class EntriesTest(unittest.TestCase):
    def test_project_is_split_into_code_tests_and_skipped(self):
        sub = from_entries(entries(PROJECT, "myproj/"))
        self.assertEqual(sorted(sub["code_files"]), ["library_submission.py", "ops/__init__.py", "ops/loans.py"])
        self.assertEqual(sorted(sub["test_files"]), ["loans_test.py", "tests/test_loans.py", "tests/unit/check_more.py"])
        self.assertEqual(sub["skipped"], sorted([".git/config", ".github/workflows/ci.py", "README.md",
                                                 "ops/__pycache__/loans.cpython-312.pyc"]))
        self.assertEqual(sub["code_files"]["ops/loans.py"], PROJECT["ops/loans.py"])
        no_just = {"justfile": False, "recipes": {"setup": False, "run": False}}  # justfile の静的な確認の結果
        self.assertEqual(sub["source"], {"kind": "folder", **no_just})
        self.assertEqual(from_entries(entries(PROJECT), source={"kind": "x"})["source"], {"kind": "x", **no_just})

    def test_top_folder_is_removed_only_when_shared(self):
        self.assertIn("library_submission.py", from_entries(entries(PROJECT, "a/"))["code_files"])
        mixed = entries(PROJECT, "a/") + [("b/other.py", b"x = 1\n")]
        with self.assertRaises(IntakeError) as ctx:  # 最上位が2つなので外さず、入口が見つからない
            from_entries(mixed)
        self.assertIn("library_submission.py", ctx.exception.reason)

    def test_single_file_submission(self):
        sub = from_entries([("library_submission.py", b"def borrow():\n    pass\n"),
                            ("test_a.py", b"def test_a():\n    assert 1\n")])
        self.assertEqual(sub["code_files"], {"library_submission.py": "def borrow():\n    pass\n"})
        self.assertEqual(sub["test_files"], {"test_a.py": "def test_a():\n    assert 1\n"})
        self.assertEqual(sub["skipped"], [])

    def test_bom_is_removed(self):
        sub = from_entries([("library_submission.py", b"\xef\xbb\xbfX = 1\n")])
        self.assertEqual(sub["code_files"]["library_submission.py"], "X = 1\n")

    def test_bad_paths_are_rejected(self):
        good = ("library_submission.py", b"X = 1\n")
        for path in ("/etc/passwd.py", "../up.py", "a/../b.py", "a//b.py", "./a.py", "a/./b.py", "a\\b.py",
                     "C:/x.py", "a\0b.py", "", "a/"):
            with self.subTest(path=path), self.assertRaises(IntakeError):
                from_entries([good, (path, b"X = 1\n")])

    def test_bad_contents_are_rejected(self):
        for name, data in (("nul", b"X = 1\0\n"), ("latin1", "X = 'é'\n".encode("latin-1"))):
            with self.subTest(name), self.assertRaises(IntakeError):
                from_entries([("library_submission.py", data)])
        with self.assertRaises(IntakeError):  # 中身がバイト列でない
            from_entries([("library_submission.py", "X = 1\n")])
        with self.assertRaises(IntakeError):  # 同じパスが2回
            from_entries([("library_submission.py", b""), ("library_submission.py", b"")])
        with self.assertRaises(IntakeError):
            from_entries([])

    def test_entry_must_be_at_top(self):
        with self.assertRaises(IntakeError):
            from_entries([("x/library_submission.py", b""), ("y.py", b"")])
        with self.assertRaises(IntakeError):  # テストのフォルダの下は入口にならない
            from_entries([("tests/library_submission.py", b""), ("y.py", b"")])

    def test_limits(self):
        base = [("library_submission.py", b"X = 1\n")]
        from_entries(base + [(f"m{i}.py", b"") for i in range(intake.FILE_LIMIT - 1)])
        with self.assertRaises(IntakeError):
            from_entries(base + [(f"m{i}.py", b"") for i in range(intake.FILE_LIMIT)])
        from_entries(base + [(f"test_{i}.py", b"") for i in range(intake.FILE_LIMIT)])
        with self.assertRaises(IntakeError):
            from_entries(base + [(f"test_{i}.py", b"") for i in range(intake.FILE_LIMIT + 1)])
        from_entries(base + [("big.py", b"#" * intake.FILE_BYTES)])
        with self.assertRaises(IntakeError):
            from_entries(base + [("big.py", b"#" * (intake.FILE_BYTES + 1))])
        many = [(f"b{i}.py", b"#" * intake.FILE_BYTES) for i in range(intake.TOTAL_PY_BYTES // intake.FILE_BYTES)]
        with self.assertRaises(IntakeError) as ctx:
            from_entries(base + many)
        self.assertIn("合計", ctx.exception.reason)
        # .py 以外は数に入れない（skipped）
        sub = from_entries(base + [("data.bin", b"\0" * (intake.FILE_BYTES * 2))])
        self.assertEqual(sub["skipped"], ["data.bin"])

    def test_error_is_422(self):
        with self.assertRaises(InvalidRequest) as ctx:
            from_entries([("../x.py", b"")])
        self.assertEqual(ctx.exception.status, 422)


class ZipTest(unittest.TestCase):
    def test_zip_project(self):
        data = make_zip(entries(PROJECT, "proj-main/"), dirs=("proj-main/", "proj-main/ops/"))
        sub = from_zip(data)
        self.assertEqual(sorted(sub["code_files"]), ["library_submission.py", "ops/__init__.py", "ops/loans.py"])
        self.assertIn("tests/unit/check_more.py", sub["test_files"])
        self.assertEqual(sub["source"], {"kind": "zip", "sha256": hashlib.sha256(data).hexdigest(),
                                         "justfile": False, "recipes": {"setup": False, "run": False}})

    def test_traversal_and_absolute_names_are_rejected(self):
        for name in ("../evil.py", "proj/../../evil.py", "/abs.py", "C:/abs.py", "a\\..\\b.py"):
            with self.subTest(name=name), self.assertRaises(IntakeError):
                from_zip(make_zip([("library_submission.py", b"X = 1\n"), (name, b"X = 1\n")]))

    def test_symlink_is_rejected(self):
        link = zipfile.ZipInfo("link.py")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        with self.assertRaises(IntakeError) as ctx:
            from_zip(make_zip([("library_submission.py", b"X = 1\n"), link]))
        self.assertIn("シンボリックリンク", ctx.exception.reason)

    def test_bomb_is_rejected(self):
        bomb = make_zip([("library_submission.py", b"X = 1\n"),
                         ("data.bin", b"\0" * (intake.UNZIPPED_BYTES + 1))])
        self.assertLess(len(bomb), 1024 * 1024)  # 圧縮すると小さい
        with self.assertRaises(IntakeError) as ctx:
            from_zip(bomb)
        self.assertIn("展開後", ctx.exception.reason)

    def test_bomb_with_forged_size_is_rejected(self):
        """宣言のサイズを小さく偽っても、宣言を超えて展開しない（読めない ZIP として拒否する）。"""
        data = make_zip([("big.py", b"\0" * (intake.UNZIPPED_BYTES + 1)), ("library_submission.py", b"X = 1\n")])
        forged = patch_central(data, 24, "<I", 10)  # 最初のエントリの中央ディレクトリの uncompressed size
        with self.assertRaises(IntakeError) as ctx:
            from_zip(forged)
        self.assertIn("big.py", ctx.exception.reason)

    def test_too_many_entries_are_rejected(self):
        ok = make_zip([("library_submission.py", b"")] + [(f"d{i}.txt", b"") for i in range(intake.ZIP_ENTRIES - 1)])
        self.assertEqual(len(from_zip(ok)["skipped"]), intake.ZIP_ENTRIES - 1)
        over = make_zip([("library_submission.py", b"")] + [(f"d{i}.txt", b"") for i in range(intake.ZIP_ENTRIES)])
        with self.assertRaises(IntakeError) as ctx:
            from_zip(over)
        self.assertIn("エントリ", ctx.exception.reason)

    def test_encrypted_is_rejected(self):
        data = patch_central(make_zip([("library_submission.py", b"X = 1\n")]), 8, "<H", 0x1)
        with self.assertRaises(IntakeError) as ctx:
            from_zip(data)
        self.assertIn("暗号化", ctx.exception.reason)

    def test_too_large_or_broken_zip_is_rejected(self):
        with self.assertRaises(IntakeError):
            from_zip(b"\0" * (intake.ZIP_BYTES + 1))
        with self.assertRaises(IntakeError):
            from_zip(b"not a zip")
        with self.assertRaises(IntakeError):
            from_zip("text")


class FakeGitHub:
    """fetch の差し替え。URL → (status, headers, body)。呼ばれた URL を順に残す。"""

    def __init__(self, routes: dict):
        self.routes = routes
        self.calls = []

    def __call__(self, url):
        self.calls.append(url)
        if url not in self.routes:
            return 404, {}, b""
        value = self.routes[url]
        if isinstance(value, BaseException):
            raise value
        return value


def github_routes(ref="main", sha=SHA, files=PROJECT, owner="alice", repo="lib"):
    data = make_zip(entries(files, f"{repo}-{sha}/"), dirs=(f"{repo}-{sha}/",))
    return {
        f"https://api.github.com/repos/{owner}/{repo}/commits/{ref}": (200, {}, json.dumps({"sha": sha}).encode()),
        f"https://codeload.github.com/{owner}/{repo}/zip/{sha}": (200, {}, data),
    }, data


class GitHubTest(unittest.TestCase):
    def test_public_repo_at_branch(self):
        routes, data = github_routes()
        fetch = FakeGitHub(routes)
        sub = from_github("https://github.com/alice/lib.git/", "main", fetch=fetch)
        self.assertEqual(fetch.calls, list(routes))
        self.assertEqual(sub["source"], {"kind": "github", "repo": "alice/lib", "ref": "main", "commit_sha": SHA,
                                         "zip_sha256": hashlib.sha256(data).hexdigest(),
                                         "justfile": False, "recipes": {"setup": False, "run": False}})
        self.assertEqual(sorted(sub["code_files"]), ["library_submission.py", "ops/__init__.py", "ops/loans.py"])
        self.assertIn(".git/config", sub["skipped"])

    def test_commit_sha_ref(self):
        routes, _ = github_routes(ref=SHA.upper(), sha=SHA)
        self.assertEqual(from_github("https://github.com/alice/lib", SHA.upper(), fetch=FakeGitHub(routes))
                         ["source"]["commit_sha"], SHA)
        other = "f" * 40
        routes, _ = github_routes(ref=other, sha=SHA)
        with self.assertRaises(IntakeError):  # 応答のコミットが指定と違う
            from_github("https://github.com/alice/lib", other, fetch=FakeGitHub(routes))

    def test_bad_urls_are_rejected_without_fetching(self):
        fetch = FakeGitHub({})
        for url in ("http://github.com/alice/lib", "https://gitlab.com/alice/lib", "https://github.com.evil.com/a/b",
                    "https://evil.com/github.com/a/b", "https://user@github.com/alice/lib",
                    "https://github.com:8443/alice/lib", "https://github.com/alice", "https://github.com/alice/lib/tree/main",
                    "https://github.com/al ice/lib", "https://github.com/alice/li%62", "https://github.com/../lib",
                    "https://github.com/alice/..", "https://github.com/alice/lib?x=1", "https://github.com/alice/lib#x",
                    "https://github.com/al;ice/lib", "github.com/alice/lib", None):
            with self.subTest(url=url), self.assertRaises(IntakeError):
                from_github(url, "main", fetch=fetch)
        for ref in ("", " ", "-x", "a..b", "main;rm", "a b", "/main", "main/", "x.lock", "../x", "a//b"):
            with self.subTest(ref=ref), self.assertRaises(IntakeError):
                from_github("https://github.com/alice/lib", ref, fetch=fetch)
        self.assertEqual(fetch.calls, [])

    def test_redirects_stay_inside_github(self):
        routes, _ = github_routes()
        api = "https://api.github.com/repos/alice/lib/commits/main"
        moved = "https://api.github.com/repositories/42/commits/main"
        routes[moved] = routes[api]
        routes[api] = (301, {"Location": moved}, b"")
        sub = from_github("https://github.com/alice/lib", "main", fetch=FakeGitHub(routes))
        self.assertEqual(sub["source"]["commit_sha"], SHA)

        for target in ("https://evil.example/x", "http://api.github.com/repos/alice/lib/commits/main",
                       "https://objects.githubusercontent.com/x", "https://user:pw@api.github.com/x",
                       "//evil.example/x"):
            routes, _ = github_routes()
            routes[api] = (302, {"location": target}, b"")
            fetch = FakeGitHub(routes)
            with self.subTest(target=target), self.assertRaises(IntakeError) as ctx:
                from_github("https://github.com/alice/lib", "main", fetch=fetch)
            self.assertEqual(fetch.calls, [api])  # 外へは取りに行かない
            self.assertIn("リダイレクト", ctx.exception.reason)

        routes, _ = github_routes()
        archive = f"https://codeload.github.com/alice/lib/zip/{SHA}"
        routes[archive] = (307, {"Location": "https://evil.example/a.zip"}, b"")
        with self.assertRaises(IntakeError):
            from_github("https://github.com/alice/lib", "main", fetch=FakeGitHub(routes))

        loop = {api: (302, {"Location": api}, b"")}
        with self.assertRaises(IntakeError):
            from_github("https://github.com/alice/lib", "main", fetch=FakeGitHub(loop))

    def test_private_missing_and_errors_are_rejected(self):
        api = "https://api.github.com/repos/alice/lib/commits/main"
        for status in (404, 401, 403, 500):
            routes, _ = github_routes()
            routes[api] = (status, {}, b"")
            with self.subTest(status=status), self.assertRaises(IntakeError):
                from_github("https://github.com/alice/lib", "main", fetch=FakeGitHub(routes))
        for body in (b"not json", b"{}", b'{"sha": "xyz"}', b"[]"):
            routes, _ = github_routes()
            routes[api] = (200, {}, body)
            with self.subTest(body=body), self.assertRaises(IntakeError):
                from_github("https://github.com/alice/lib", "main", fetch=FakeGitHub(routes))
        for exc in (TimeoutError("t"), OSError("down")):
            routes, _ = github_routes()
            routes[api] = exc
            with self.subTest(exc=exc), self.assertRaises(IntakeError):
                from_github("https://github.com/alice/lib", "main", fetch=FakeGitHub(routes))

    def test_archive_limits_and_attacks(self):
        archive = f"https://codeload.github.com/alice/lib/zip/{SHA}"
        routes, _ = github_routes()
        routes[archive] = (200, {}, b"\0" * (intake.ZIP_BYTES + 1))
        with self.assertRaises(IntakeError):
            from_github("https://github.com/alice/lib", "main", fetch=FakeGitHub(routes))
        routes, _ = github_routes()
        routes[archive] = (200, {}, make_zip([("lib-x/library_submission.py", b""), ("lib-x/../../evil.py", b"")]))
        with self.assertRaises(IntakeError):
            from_github("https://github.com/alice/lib", "main", fetch=FakeGitHub(routes))

    def test_total_timeout(self):
        routes, _ = github_routes()
        clock = iter([0.0, 1.0, 2.0, 31.0, 31.0, 31.0])
        with mock.patch.object(intake.time, "monotonic", lambda: next(clock)):
            with self.assertRaises(IntakeError) as ctx:
                from_github("https://github.com/alice/lib", "main", fetch=FakeGitHub(routes))
        self.assertIn("時間切れ", ctx.exception.reason)


class DefaultFetchTest(unittest.TestCase):
    """既定の fetch は、トークンを送らず、リダイレクトを自分では追わない（ネットワークは使わない）。"""

    def test_request_shape(self):
        seen = {}

        class Resp:
            status = 302

            def getheaders(self):
                return [("Location", "https://evil.example/")]

        class Conn:
            def __init__(self, host, timeout):
                seen["host"], seen["timeout"] = host, timeout

            def request(self, method, path, headers):
                seen.update(method=method, path=path, headers=headers)

            def getresponse(self):
                return Resp()

            def close(self):
                seen["closed"] = True

        with mock.patch.object(intake.http.client, "HTTPSConnection", Conn):
            fetch = intake._default_fetch(intake.time.monotonic() + 30, 100)
            status, headers, body = fetch("https://api.github.com/repos/a/b/commits/main")
        self.assertEqual((status, headers["location"], body), (302, "https://evil.example/", b""))
        self.assertEqual((seen["host"], seen["method"], seen["path"]), ("api.github.com", "GET", "/repos/a/b/commits/main"))
        self.assertNotIn("authorization", {k.lower() for k in seen["headers"]})
        self.assertNotIn("cookie", {k.lower() for k in seen["headers"]})
        self.assertTrue(seen["closed"])
        self.assertLessEqual(seen["timeout"], 30)


if __name__ == "__main__":
    unittest.main()
