import json
import subprocess
import sys
import textwrap
import unittest

from n1.api.app import Config, make_app
from n1.api.demo import DEFAULT_MATERIALS_COMMIT, DemoMaterialsError
from n1.api.deps import sign_session, verify_session
from n1.api.render import Raw, render
from n1.api.router import Response, Router
from n1.api.testing import Client
from n1.core import canonical, manifest
from helpers import REPO, TempDirTest

DRAFT = {"schema": "n1.spec/v1", "fields": {"purpose": "貸出期間を管理する", "io": "", "classes": "", "acceptance": "", "tradeoffs": ""}}


class ApiTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.app = make_app(Config(data_dir=self.tmp / "data", secret=b"k" * 32, demo_materials_repo=REPO))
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
        empty_fields = {k: "" for k in ("purpose", "io", "classes", "acceptance", "tradeoffs")}
        for doc in (
            {}, [], "text", {"n": 0.5, "t": "x"},
            {"fields": {"purpose": "   "}},
            {"schema": "n1.spec/v1", "fields": empty_fields},  # 5 欄すべて空（P0-2）
            {"schema": "n1.spec/v1", "fields": dict(empty_fields, purpose=" \n\t　")},  # 空白だけ
            {"schema": "n1.spec/v1", "fields": {}},
            {"schema": "n1.spec/v1", "fields": {"other": "本文"}},  # 5 欄以外にだけ本文
            {"schema": "n1.spec/v1", "title": "本文", "fields": empty_fields},  # fields の外にだけ本文
            {"schema": "n1.spec/v1", "fields": "本文"},
            {"schema": "n1.spec/v1", "fields": {"purpose": ["本文"]}},
            {"schema": "n1.spec/v1", "fields": {"purpose": 1}},
            {"schema": "n1.spec/v2", "fields": {"purpose": "本文"}},
        ):
            r = self.save(doc=doc, req="v" + str(id(doc)))
            self.assertEqual(r.status, 422, (doc, r.text))
        self.assertEqual(self.save(headers={"If-Match": "0"}).status, 422)
        self.assertEqual(self.save(headers={"X-Request-Id": "r"}).status, 422)
        self.assertEqual(self.save(rev="abc").status, 422)
        bad = self.student.post(f"/attempts/{self.aid}/draft", body=b"{oops", headers={"X-Request-Id": "r9", "If-Match": "0"})
        self.assertEqual(bad.status, 422)
        self.assertEqual(self.student.get(f"/attempts/{self.aid}").json()["attempt"]["state"], "DRAFT")
        # 1 欄でも本文があれば受け付ける
        self.assertEqual(self.save(doc={"schema": "n1.spec/v1", "fields": dict(empty_fields, tradeoffs="速さ優先")}).status, 200)

    def test_float_in_json_text_is_422(self):
        r = self.student.post(f"/attempts/{self.aid}/draft", body=b'{"a":"x","n":1.5}', headers={"X-Request-Id": "rf", "If-Match": "0"})
        self.assertEqual(r.status, 422)

    def test_huge_integer_in_json_is_422_not_500(self):
        body = b'{"schema":"n1.spec/v1","fields":{"purpose":"x"},"n":' + b"9" * 5000 + b"}"
        r = self.student.post(f"/attempts/{self.aid}/draft", body=body, headers={"X-Request-Id": "rh", "If-Match": "0"})
        self.assertEqual(r.status, 422, r.text)

    def test_if_match_and_request_id_are_bounded_422(self):
        """If-Match は ASCII 数字 9 桁まで。変換の失敗は 500 でなく 422（P2-11）。"""
        for rev in ("9" * 4301, "1" * 10, "１", "²", "-1", "+1", "1e3", " ", '""', "0x1", "1_0"):
            self.assertEqual(self.save(rev=rev).status, 422, rev)
        for rid in ("x" * 201, "日本語", "a\x01b"):
            self.assertEqual(self.save(req=rid).status, 422, rid)
        self.assertEqual(self.student.get(f"/attempts/{self.aid}").json()["attempt"]["revision"], 0)
        self.assertEqual(self.save(rev='"0"').status, 200)  # 引用符付きの ETag の形は受け付ける

    # -------------------------------------------------- 初稿保存の確定順序と再送（P1-4・P1-8）
    def test_db_failure_leaves_no_ref_and_allows_different_resubmission(self):
        from unittest import mock

        from n1.core import attempts as attempts_module
        from n1.core.evidence import ref_name

        with mock.patch.object(attempts_module, "transition", side_effect=RuntimeError("db down")):
            self.assertEqual(self.save(req="r1").status, 500)
        store = self.app.ctx.evidence
        self.assertIsNone(store.resolve(ref_name(self.aid, "DRAFT0")))  # ref は DB の確定後にだけ張る
        other = {"schema": "n1.spec/v1", "fields": {"purpose": "別の内容"}}
        r = self.save(doc=other, req="r1")
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual(store.resolve(ref_name(self.aid, "DRAFT0")), r.json()["git_commit"])
        self.assertEqual(store.read(r.json()["git_commit"], "spec.json"), canonical.dumps(other))

    def test_ref_failure_after_commit_is_restored_on_read_and_replay(self):
        from unittest import mock

        from n1.core.evidence import EvidenceError, EvidenceStore, ref_name

        store = self.app.ctx.evidence
        ref = ref_name(self.aid, "DRAFT0")
        with mock.patch.object(EvidenceStore, "publish_ref", side_effect=EvidenceError("update-ref 失敗")):
            first = self.save()
        self.assertEqual(first.status, 200, first.text)  # DB が正本なので成功
        self.assertIsNone(store.resolve(ref))
        # 再送で張り直す
        again = self.save()
        self.assertEqual(again.json(), first.json())
        self.assertEqual(again.header("Idempotent-Replay"), "true")
        self.assertEqual(store.resolve(ref), first.json()["git_commit"])

        # 読み出しでも張り直す（別の Attempt で確かめる）
        other = Client(self.app)
        aid2 = other.get("/demo/login?role=student").json()["attempt_id"]
        with mock.patch.object(EvidenceStore, "publish_ref", side_effect=EvidenceError("update-ref 失敗")):
            saved = self.save(other, aid=aid2)
        self.assertIsNone(store.resolve(ref_name(aid2, "DRAFT0")))
        self.assertEqual(other.get(f"/attempts/{aid2}").status, 200)
        self.assertEqual(store.resolve(ref_name(aid2, "DRAFT0")), saved.json()["git_commit"])

    def test_concurrent_resend_returns_committed_response_to_both(self):
        """同じ初稿を同時に再送しても、両方に取引で確定した同じ snapshot_id を返す（P1-4）。"""
        import threading
        from unittest import mock

        from n1.core import attempts as attempts_module

        real = attempts_module.transition
        barrier = threading.Barrier(2, timeout=10)

        def both_reach_transition(*args, **kwargs):
            barrier.wait()  # 両方が取引の外の再送確認を通り過ぎてから進める
            return real(*args, **kwargs)

        results = []

        def send():
            c = Client(self.app)
            c.cookies = dict(self.student.cookies)
            results.append(self.save(c))

        with mock.patch.object(attempts_module, "transition", side_effect=both_reach_transition):
            threads = [threading.Thread(target=send) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual([r.status for r in results], [200, 200], [r.text for r in results])
        a, b = (r.json() for r in results)
        self.assertEqual(a, b)
        got = self.student.get(f"/attempts/{self.aid}").json()
        self.assertEqual([s["snapshot_id"] for s in got["snapshots"]], [a["snapshot_id"]])
        self.assertEqual(sorted(r.header("Idempotent-Replay") or "" for r in results), ["", "true"])

    # -------------------------------------------------- 2 ロールの閲覧権限
    def test_other_student_forbidden(self):
        other = Client(self.app)
        other.get("/demo/login?role=student")
        self.assertEqual(other.get(f"/attempts/{self.aid}").status, 403)
        self.assertEqual(self.save(other).status, 403)
        self.assertEqual(self.student.get(f"/attempts/{self.aid}").status, 200)

    def switch(self, client, role):
        return client.get(f"/demo/switch?role={role}")

    def test_professor_reads_own_course_only(self):
        prof = Client(self.app)
        prof.cookies = dict(self.student.cookies)
        joined = self.switch(prof, "professor")
        self.assertEqual(joined.status, 200, joined.text)
        joined = joined.json()
        self.assertEqual(joined["course_id"], self.info["course_id"])
        self.assertIn(self.aid, joined["attempt_ids"])
        self.assertEqual(prof.get(f"/attempts/{self.aid}").status, 200)
        # 教授は学生の初稿を保存できない
        self.assertEqual(self.save(prof).status, 403)
        # 別コースの教授は読めない
        stranger = Client(self.app)
        stranger.get("/demo/login?role=professor")
        self.assertEqual(stranger.get(f"/attempts/{self.aid}").status, 403)
        self.assertEqual(prof.get("/attempts").json()["attempt_ids"], [self.aid])

    def test_login_with_other_course_id_does_not_enter_it(self):
        """他人の course_id を知っていても、ログインでそのコースに入れない（P0-1）。"""
        victim = self.info["course_id"]
        for role in ("professor", "student"):
            c = Client(self.app)
            r = c.get(f"/demo/login?role={role}&course={victim}")
            self.assertEqual(r.status, 200)
            self.assertNotEqual(r.json()["course_id"], victim)
            self.assertNotIn(self.aid, r.json()["attempt_ids"])
            self.assertEqual(c.get(f"/attempts/{self.aid}").status, 403)
            # 切り替えに course を付けても、自分の合成コースのまま
            s = c.get(f"/demo/switch?role=professor&course={victim}")
            self.assertEqual(s.status, 200)
            self.assertNotEqual(s.json()["course_id"], victim)
            self.assertEqual(c.get(f"/attempts/{self.aid}").status, 403)
            self.assertEqual(c.get("/attempts").json()["attempt_ids"], s.json()["attempt_ids"])

    def test_switch_round_trip_within_own_course(self):
        c = Client(self.app)
        c.cookies = dict(self.student.cookies)
        prof = self.switch(c, "professor").json()
        self.assertEqual((prof["role"], prof["course_id"]), ("professor", self.info["course_id"]))
        self.assertEqual(c.get("/me").json()["role"], "professor")
        back = self.switch(c, "student").json()
        self.assertEqual((back["user_id"], back["attempt_id"]), (self.info["user_id"], self.aid))
        self.assertEqual(c.get("/me").json()["user_id"], self.info["user_id"])
        self.assertEqual(self.switch(c, "student").json()["user_id"], self.info["user_id"])  # 同じロールへも可

    def test_switch_requires_demo_login(self):
        self.assertEqual(Client(self.app).get("/demo/switch?role=professor").status, 401)
        self.assertEqual(self.switch(self.student, "admin").status, 422)
        self.assertEqual(self.student.get("/demo/switch").status, 422)
        # 合成デモでない利用者は切り替えられない
        from n1.api.deps import sign_session

        import contextlib

        with contextlib.closing(self.app.ctx.connect()) as conn:
            conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('g1','G','student','google')")
            conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES (?, 'g1', 'student')", (self.info["course_id"],))
        g = Client(self.app)
        g.cookies["n1_session"] = sign_session(self.app.ctx.secret, "g1")
        self.assertEqual(g.get("/me").status, 200)
        self.assertEqual(self.switch(g, "professor").status, 403)
        self.assertEqual(g.get("/me").json()["user_id"], "g1")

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


class DemoMaterialsTest(TempDirTest):
    """合成デモの ExamVersion は、L0 の固定 commit の資産を正規の approve で承認したもの（L4 の 409 対策）。"""

    def make(self, **kw):
        kw.setdefault("demo_materials_repo", REPO)
        return make_app(Config(data_dir=self.tmp / "data", secret=b"k" * 32, **kw))

    def exam_version(self, app, course_id):
        import contextlib

        with contextlib.closing(app.ctx.connect()) as conn:
            row = conn.execute("SELECT exam_version_id FROM exam_versions WHERE course_id=?", (course_id,)).fetchall()
            self.assertEqual(len(row), 1)
            ev = manifest.get_exam_version(conn, row[0]["exam_version_id"])
            prof = conn.execute("SELECT user_id FROM enrollments WHERE course_id=? AND role='professor'", (course_id,)).fetchone()["user_id"]
            att = conn.execute("SELECT exam_version_id FROM attempts WHERE course_id=?", (course_id,)).fetchall()
            audit = conn.execute(
                "SELECT actor_id FROM audit_events WHERE action='exam_version.approve' AND target=?", (ev.exam_version_id,)
            ).fetchall()
        return ev, prof, [r["exam_version_id"] for r in att], [r["actor_id"] for r in audit]

    def test_login_course_uses_approved_exam_version_with_l0_assets(self):
        app = self.make()
        info = Client(app).get("/demo/login?role=student").json()
        ev, prof, att_evs, approvers = self.exam_version(app, info["course_id"])
        # そのコースのデモ教授が承認し、監査にも残る。Attempt は承認済みの版を指す
        self.assertEqual(ev.approved_by, prof)
        self.assertIsNotNone(ev.approved_at_utc)
        self.assertEqual(approvers, [prof])
        self.assertEqual(att_evs, [ev.exam_version_id])
        self.assertEqual(ev.manifest_sha256, manifest.manifest_sha(ev.manifest))
        # L0 の資産一覧の entries がすべて入り、参照は固定 commit に固定されている
        resolver = manifest.GitResolver(REPO, DEFAULT_MATERIALS_COMMIT)
        assets = json.loads(resolver(manifest.ASSET_LIST_REF))
        self.assertEqual(sorted(e["item_id"] for e in ev.manifest["entries"]), sorted(e["item_id"] for e in assets["entries"]))
        for entry in ev.manifest["entries"]:
            self.assertEqual(manifest.ref_path(entry["immutable_ref"])[0], DEFAULT_MATERIALS_COMMIT)
        self.assertEqual(ev.manifest["rules"], assets["rules"])
        self.assertEqual(ev.manifest["grading"], assets["grading"])
        # 実行イメージは教材でなく L1 が決める（DEMO_RUNNER）。承認済みの版の SHA はそれを含めて計算される
        from n1.api.demo import DEMO_RUNNER

        self.assertNotIn("runner", assets)
        self.assertEqual(ev.manifest["runner"], DEMO_RUNNER)
        # 承認の既定の検査（必須資産・公開範囲・実体のハッシュ）をそのまま満たす
        self.assertEqual(manifest.verify(ev.manifest, resolver), [])
        cards = {e["item_id"]: e["visibility"] for e in ev.manifest["entries"] if e["item_id"].startswith("cards/")}
        self.assertEqual(cards, {"cards/C1.json": "staff", "cards/C2.json": "staff", "cards/C6.json": "staff"})
        self.assertEqual(ev.selected_card, "C2")
        # 学生の応答に manifest は出ない
        self.assertNotIn("manifest", Client(app).get("/demo/login?role=student").text)

    def test_demo_manifest_has_rubric_v2_and_proposals(self):
        """新しいデモの授業のマニフェストは rubric v2 と提案の再生データを含み、SHA が合い、L5 が v2 として読む。"""
        from n1.grading import rubric

        self.assertEqual(DEFAULT_MATERIALS_COMMIT, "8b77f707a0dc82e7c8f9cc85e95dba76b54bcc75")
        app = self.make()
        info = Client(app).get("/demo/login?role=student").json()
        ev, _, _, _ = self.exam_version(app, info["course_id"])
        entries = {e["item_id"]: e for e in ev.manifest["entries"]}
        v2 = entries["staff/rubric-internal-v2.json"]
        self.assertEqual(v2["visibility"], "staff")
        self.assertEqual(manifest.ref_path(v2["immutable_ref"]), (DEFAULT_MATERIALS_COMMIT, "materials/staff/rubric-internal-v2.json"))
        proposals = sorted(i for i in entries if i.startswith("grading/proposals/"))
        # 設計意図 4 件（demo・dev-1〜3）と選定理由 3 件（dev-1〜3）。資産一覧の件数と同じ
        self.assertEqual(len(proposals), 7, proposals)
        self.assertIn("grading/proposal-prompt.md", entries)
        resolver = manifest.GitResolver(REPO, DEFAULT_MATERIALS_COMMIT)
        # 実体の SHA が封印と合う（承認済みの版の検証）
        self.assertEqual(manifest.verify(ev.manifest, resolver), [])
        loaded = rubric.load(ev.manifest, resolver)
        self.assertEqual(loaded.version, "v2")
        self.assertEqual(sum(loaded.items.values()), 100)
        # 実行イメージは変えない
        self.assertEqual(ev.manifest["runner"]["image_digest"], "sha256:b36b2ccc547e8508084370a903c0abff888e15fa95f256a6875b73b7d4b77688")

    def test_old_materials_commit_stays_v1(self):
        """古い教材の commit（a68ffde）で作った版には v2 の項目がなく、L5 は v1 のまま採点する。"""
        from n1.api.demo import DemoMaterials
        from n1.grading import rubric

        old = "a68ffdeeb1b87ac09dd52845d25d4871b5ec6bce"
        demo = DemoMaterials(REPO, old)
        self.assertNotIn("staff/rubric-internal-v2.json", {e["item_id"] for e in demo.manifest["entries"]})
        self.assertEqual(rubric.load(demo.manifest, demo.resolver).version, "v1")

    def test_demo_manifest_has_a68ffde_assets(self):
        """a68ffde で L0 が足した再生データ・デモの仕様・build_v3・MUT-*.v3 が、承認済みの版に固定されて入る。"""
        app = self.make()
        info = Client(app).get("/demo/login?role=student").json()
        ev, _, _, _ = self.exam_version(app, info["course_id"])
        entries = {e["item_id"]: e for e in ev.manifest["entries"]}
        added = [
            "generation/replay/default.json",
            "generation/replay/demo-c2-p2.json",
            "generation/replay/dev1-p1.json",
            "fixtures/demo/spec-c2-p2.json",
            "tools/build_v3.py",
        ]
        for item_id in added:
            self.assertIn(item_id, entries)
            self.assertEqual(entries[item_id]["visibility"], "staff", item_id)
        mut_v3 = sorted(e["path"] for e in entries.values() if e["path"].startswith("mutation/templates/MUT-") and e["path"].endswith(".v3.json"))
        self.assertEqual(len(mut_v3), 6, mut_v3)
        for entry in entries.values():
            self.assertEqual(manifest.ref_path(entry["immutable_ref"]), (DEFAULT_MATERIALS_COMMIT, "materials/" + entry["path"]))

    def test_approval_is_not_relaxed_for_demo(self):
        """起動後に登録用のマニフェストが壊れても、approve が検査して承認しない（ログインも出さない）。"""
        import contextlib

        app = self.make()
        broken = json.loads(json.dumps(app.ctx.demo.manifest))
        broken["entries"][0]["sha256"] = "0" * 64
        app.ctx.demo.manifest = broken
        r = Client(app).get("/demo/login?role=student")
        self.assertEqual(r.status, 422)
        self.assertIsNone(r.header("Set-Cookie"))
        with contextlib.closing(app.ctx.connect()) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM exam_versions WHERE approved_by IS NOT NULL").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)

    def test_default_config_enables_demo_from_this_repo(self):
        """Config に教材の指定がなくても、n1 パッケージのあるリポジトリからデモを用意する（他層のテストの前提）。"""
        from n1.api import demo

        self.assertEqual(demo.default_repo(), REPO)
        app = make_app(Config(data_dir=self.tmp / "default", secret=b"k" * 32))
        self.assertIsNotNone(app.ctx.demo)
        info = Client(app).get("/demo/login?role=student")
        self.assertEqual(info.status, 200)
        ev, prof, _, _ = self.exam_version(app, info.json()["course_id"])
        self.assertEqual(ev.approved_by, prof)

    def test_second_login_reuses_verified_hashes_but_still_checks(self):
        """2 回目以降のログインは資産の SHA-256 を計算し直さない。照合（approve）は毎回行う。"""
        from unittest import mock

        app = self.make()
        Client(app).get("/demo/login?role=student")
        with mock.patch.object(manifest, "asset_sha256", wraps=manifest.asset_sha256) as spy:
            r = Client(app).get("/demo/login?role=student")
            self.assertEqual(r.status, 200)
            self.assertEqual(spy.call_count, 0)
            other = make_app(Config(data_dir=self.tmp / "other", secret=b"k" * 32))
            self.assertIs(other.ctx.demo.resolver, app.ctx.demo.resolver)
            self.assertEqual(spy.call_count, 0)
        with mock.patch.object(manifest, "verify", wraps=manifest.verify) as spy_verify:
            Client(app).get("/demo/login?role=student")
            self.assertEqual(spy_verify.call_count, 2)  # approve が固定の前と後に照合する

    def test_demo_disabled_returns_404(self):
        app = make_app(Config(data_dir=self.tmp / "off", secret=b"k" * 32, demo_enabled=False))
        self.assertIsNone(app.ctx.demo)
        c = Client(app)
        self.assertEqual(c.get("/demo/login?role=student").status, 404)
        self.assertEqual(c.get("/demo/switch?role=professor").status, 404)
        self.assertEqual(c.get("/healthz").status, 200)

    def test_unreadable_materials_stop_startup(self):
        empty_repo = self.tmp / "empty"
        empty_repo.mkdir()
        subprocess.run(["git", "init", "-q", str(empty_repo)], check=True)
        subprocess.run(
            ["git", "-C", str(empty_repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
             "commit", "-q", "--allow-empty", "-m", "empty"],
            check=True,
        )
        empty_commit = subprocess.run(["git", "-C", str(empty_repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        cases = {
            "not_a_repo": dict(demo_materials_repo=self.tmp / "nowhere"),
            "unknown_commit": dict(demo_materials_commit="0" * 40),
            "bad_commit_text": dict(demo_materials_commit="HEAD"),
            "no_asset_list": dict(demo_materials_repo=empty_repo, demo_materials_commit=empty_commit),
        }
        for name, kw in cases.items():
            with self.assertRaises(DemoMaterialsError, msg=name):
                self.make(**kw)


class RunnerModeTest(TempDirTest):
    """契約 Run の実行方式：Config の既定は fake、serve.py の既定は podman（interfaces §9.6）。"""

    def test_config_default_is_fake_and_rejects_unknown(self):
        self.assertEqual(Config(data_dir=self.tmp).runner_mode, "fake")
        self.assertEqual(Config(data_dir=self.tmp, runner_mode="podman").runner_mode, "podman")
        with self.assertRaises(ValueError):
            Config(data_dir=self.tmp, runner_mode="docker")

    def test_serve_default_is_podman_and_runner_flag_switches(self):
        import contextlib
        import io

        from n1.api import serve

        _, config = serve.parse_args(["--data", str(self.tmp)])
        self.assertEqual(config.runner_mode, "podman")
        _, config = serve.parse_args(["--data", str(self.tmp), "--runner", "fake"])
        self.assertEqual(config.runner_mode, "fake")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            serve.parse_args(["--data", str(self.tmp), "--runner", "docker"])

    def test_app_start_configures_contract_run_runner(self):
        """make_app が Config.runner_mode を L2 の configure に渡す。渡さないと本番でも fake で動く。"""
        from n1.runner import service as runner_service

        before = runner_service.current_mode()
        try:
            make_app(Config(data_dir=self.tmp / "p", secret=b"k" * 32, demo_enabled=False, runner_mode="podman"))
            self.assertEqual(runner_service.current_mode(), "podman")
            make_app(Config(data_dir=self.tmp / "f", secret=b"k" * 32, demo_enabled=False))
            self.assertEqual(runner_service.current_mode(), "fake")
        finally:
            runner_service.configure(before)

    def test_demo_manifest_image_is_d3_podman_image_id(self):
        """デモの image_digest は d3 の podman Image ID（manifest digest ではない。interfaces §9.6）。"""
        from n1.api.demo import DEMO_RUNNER

        self.assertEqual(
            DEMO_RUNNER["image_digest"],
            "sha256:b36b2ccc547e8508084370a903c0abff888e15fa95f256a6875b73b7d4b77688",
        )

    def test_demo_m9_later_batch_rule_is_p2_7_decision(self):
        """デモの m9.later_batch_rule は P2-7 で決めた値（L5 の m9 が後続のバッチで要求する）。"""
        from n1.api.demo import DEMO_M9
        from n1.grading import m9

        self.assertEqual(DEMO_M9["later_batch_rule"], "later_bernoulli_initial_rate")
        self.assertEqual(DEMO_M9["later_batch_rule"], m9.RULE_LATER)


class SecretKeyTest(TempDirTest):
    """署名鍵は 32 バイト以上・権限 0600・本人所有の通常ファイルでなければ起動しない（P1-9）。"""

    def key_path(self, data_dir):
        return data_dir / "secret.key"

    def write_key(self, name, data, mode):
        import os

        data_dir = self.tmp / name
        data_dir.mkdir(mode=0o700)
        path = self.key_path(data_dir)
        path.write_bytes(data)
        os.chmod(path, mode)
        return data_dir

    def test_first_start_creates_0600_32_byte_key_and_reuses_it(self):
        import os
        import stat

        data_dir = self.tmp / "fresh"
        app = make_app(Config(data_dir=data_dir))
        st = os.stat(self.key_path(data_dir))
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o600)
        self.assertEqual(st.st_size, 32)
        self.assertEqual(stat.S_IMODE(os.stat(data_dir).st_mode), 0o700)
        self.assertEqual(make_app(Config(data_dir=data_dir)).ctx.secret, app.ctx.secret)
        self.assertEqual([p.name for p in data_dir.iterdir() if p.name.endswith(".tmp")], [])

    def test_bad_key_files_refuse_to_start(self):
        import os

        from n1.api.deps import SecretKeyError

        cases = {
            "empty": (b"", 0o600),
            "short": (b"k" * 31, 0o600),
            "world_readable": (b"k" * 32, 0o644),
            "group_readable": (b"k" * 32, 0o640),
            "executable": (b"k" * 32, 0o700),
        }
        for name, (data, mode) in cases.items():
            with self.assertRaises(SecretKeyError, msg=name):
                make_app(Config(data_dir=self.write_key(name, data, mode)))
        # 鍵の場所がシンボリックリンク
        target = self.write_key("target", b"k" * 32, 0o600)
        link_dir = self.tmp / "link"
        link_dir.mkdir(mode=0o700)
        os.symlink(self.key_path(target), self.key_path(link_dir))
        with self.assertRaises(SecretKeyError):
            make_app(Config(data_dir=link_dir))
        # 設定で渡す鍵も 32 バイト以上
        with self.assertRaises(SecretKeyError):
            make_app(Config(data_dir=self.tmp / "cfg", secret=b"short"))
        # 正しい鍵は読める
        good = make_app(Config(data_dir=self.write_key("good", b"g" * 40, 0o600)))
        self.assertEqual(good.ctx.secret, b"g" * 40)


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
