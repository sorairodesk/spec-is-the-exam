"""G6 附表の T1・T2・T5 のうち、合成デモ（1授業1人）では作れない前提を用意して、本物の HTTP で通す（L7）。

- altered_materials：1つだけ改変した教材の commit をサーバーに読ませ、起動を拒否することを確かめる。
- no_card：適格なカードが0件の教材で試験を始め、Part 2 と総点が保留になることを確かめる。
- classroom：7人の授業を作り、source の混在、複数件の中央値、後続のバッチ、抽選外の FINAL、全員への別解追記を通す。

前提として DB に直接書くのは、授業・名簿・試験版・空の答案（DRAFT）だけ。試験版の登録と承認は製品の関数で行い、
検証を通す。点・状態の遷移・分類・抽選の結果は書かない。書いた行は facts に残す。
"""

from __future__ import annotations

import datetime as dt
import json
import re
import time
from pathlib import Path

import common
import g6
from common import JST, canonical_sha
from g6 import FULL, HALF, PLAN, ZERO, Book, Drive, Server, ServerDown, Stop, Student, ratio, val

BASE = PLAN["base"]
UNMATCHED = {**BASE, "code": "c2-unmatched", "source": "reference", "reason": "ast_unmatched"}
# 1つの試験に、学生版と参照ペアの答案を3件以上ずつ置く。late だけは初回のバッチの締切のあとに READY にする。
CLASS = {
    "m1": BASE,
    "m2": {**BASE, "over": [], "q4b": 0},
    # A4 だけを選ぶ。別解（A1）を足しても「変わる」の一致は0のままなので、点は変わらないが通知は届く
    "m3": {**BASE, "over": [], "picked": ["A4"], "written": (FULL, HALF), "turn": ZERO},
    "m4": {**UNMATCHED, "over": [], "q4b": 0},
    "m5": {**UNMATCHED, "oral": (FULL, ZERO)},
    "m7": {**BASE, "over": [], "code": "p1-no-shared", "source": "reference", "reason": "p2_contract_fail", "f2p": ZERO,
           "spec_revision": ZERO, "turn": ZERO, "craft": ZERO, "delivery": ZERO, "oral": (ZERO, ZERO)},
    "late": {**BASE, "over": [], "written": (FULL, ZERO), "q4b": 0},
}


# ---------------------------------------------------------------- 改変した教材

def clone(src: Path, candidate: str, dest: Path) -> Path:
    """候補の写し。製品は写しのコードで動かす（契約 Run は n1 パッケージのある checkout から教材を読むため）。"""
    common.git(src, "clone", "-q", "--shared", "--no-checkout", str(src), str(dest))
    reset(dest, candidate)
    return dest


def reset(repo: Path, candidate: str) -> None:
    """コードは候補、教材はデモが固定している commit にそろえる。

    候補の教材には固定のあとの変更（CHANGELOG.md など）があり、そのまま新しい commit にすると、改変しなくても拒否される。
    """
    from n1.api.demo import DEFAULT_MATERIALS_COMMIT
    common.git(repo, "checkout", "-q", "--detach", candidate)
    common.git(repo, "checkout", "-q", DEFAULT_MATERIALS_COMMIT, "--", "materials")


def changed(repo: Path, sha: str) -> list[str]:
    """デモが固定している教材から変わったファイル。固定のあとに候補で足されたファイルは数えない。

    改名の検出は切る。似たファイルが足されていると、消したファイルの代わりに足した側の名前が返るため。
    """
    from n1.api.demo import DEFAULT_MATERIALS_COMMIT
    return common.git(repo, "diff", "--name-only", "--no-renames", "--diff-filter=a", DEFAULT_MATERIALS_COMMIT, sha, "--", "materials").split()


def commit(repo: Path, candidate: str, label: str) -> str:
    """materials/ の変更を commit し、候補との差がそこだけであることを確かめる。"""
    common.git(repo, "add", "-A", "--", "materials")
    common.git(repo, "-c", "user.name=n1-l7", "-c", "user.email=l7@invalid", "-c", "commit.gpgsign=false",
               "commit", "-q", "--no-verify", "--allow-empty", "-m", label)
    outside = [p for p in common.git(repo, "diff", "--name-only", candidate, "HEAD").split() if not p.startswith("materials/")]
    if outside:
        raise Stop(f"写しの差が教材の外にある: {outside}")
    return common.git(repo, "rev-parse", "HEAD").strip()


def rewrite(path: Path) -> None:
    """意味のある変更を1つだけ入れる。JSON は正規化しても違う内容にする。"""
    if path.suffix == ".json":
        path.write_text(json.dumps({**json.loads(path.read_text("utf-8")), "g6_altered": 1}, ensure_ascii=False), "utf-8")
    else:
        path.write_text(path.read_text("utf-8") + "\n# altered\n", "utf-8")


ALTERED = (("規則", "rules/ruleset.json"), ("辞書", "rules/ambiguity-dict.json"),
           ("ケース", "cases/mutation/MUT-C2-A2-01-YES.case.json"), ("公開 API のファイル", "public/library_contract.py"))
PROBLEM = re.compile(r"デモの教材の検証に失敗（(\d+) 件）: (.*)")


def rejected(text: str) -> list | None:
    """起動の拒否のログから [(コード, item_id)] を読む。検証の失敗ではない終わり方なら None。"""
    m = PROBLEM.findall(text)
    if not m:
        return None
    n, body = m[-1]
    found = [tuple(x.split(":", 1)) for x in body.strip().split("; ")]
    return found if len(found) == int(n) else None


def altered_materials(b: Book, args, tmp: Path, image: str) -> None:
    c = b.c["G6-T1"]
    repo = clone(args.src, args.candidate, tmp / "altered-src")
    b.facts["altered"] = {}

    def start(label: str, sha: str):
        srv = Server(repo, tmp / f"altered-{label}", image, materials_commit=sha)
        srv.stop()
        b.servers.append(srv)

    # 対照：内容が同じ別の commit なら起動する。これがないと、別の理由の失敗を拒否と読み違える
    sha = commit(repo, args.candidate, "control")
    start("control", sha)
    c.true("内容が同じ別の commit の教材では起動する（対照）", True, sha)
    cases = [(label, item, "sha_mismatch", rewrite) for label, item in ALTERED]
    cases.append(("Git の対象の欠け", ALTERED[2][1], "missing_asset", Path.unlink))
    for i, (label, item, code, change) in enumerate(cases):
        reset(repo, args.candidate)
        change(repo / "materials" / item)
        sha = commit(repo, args.candidate, f"altered {item}")
        c.eq(f"{label}：固定の教材から変えたのは1ファイルだけ", [f"materials/{item}"], changed(repo, sha))
        try:
            start(str(i), sha)
            got = "起動した"
        except ServerDown as down:
            got = rejected(down.text) if down.exited else "時間切れ"
        b.facts["altered"][f"{label}:{code}"] = {"commit": sha, "item": item, "observed": got}
        c.eq(f"{label}だけが違う教材をサーバーに読ませると、起動を拒否する（{item}）", [(code, item)], got)


# ---------------------------------------------------------------- 適格0件

def no_card(b: Book, args, tmp: Path, student: Student, image: str) -> None:
    """設計 §4：適格0件は教材の不備。P1 の点は残し、Part 2（60点）は未判定、総点は確定しない。"""
    c = b.c["G6-T2"]
    repo = clone(args.src, args.candidate, tmp / "no-card-src")
    mat = repo / "materials"
    listing = mat / "MANIFEST-ASSETS.json"
    text = listing.read_text("utf-8")
    for card in ("C1", "C2", "C6"):
        path = mat / f"cards/{card}.json"
        obj = json.loads(path.read_text("utf-8"))
        old = canonical_sha(obj)
        obj["eligibility"]["eligible"] = False
        if text.count(old) != 1:
            raise Stop(f"資産の一覧に cards/{card}.json のハッシュがちょうど1つない")
        text = text.replace(old, canonical_sha(obj))
        path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", "utf-8")
    listing.write_text(text, "utf-8")
    sha = commit(repo, args.candidate, "no eligible card")
    b.facts["no_card"] = {"materials_commit": sha, "changed": changed(repo, sha)}
    c.eq("適格0の教材で変えたのは、カード3枚と資産の一覧だけ",
         ["materials/MANIFEST-ASSETS.json", *(f"materials/cards/{x}.json" for x in ("C1", "C2", "C6"))], b.facts["no_card"]["changed"])
    srv = Server(repo, tmp / "no-card", image, materials_commit=sha)
    try:
        d = Drive(srv, student, "no-card", None)
        g6.until_frozen(b, d, probe=False)
        before = {k: ratio(v) for k, v in d.slots("p1").items()}
        c.true("適格0の試験でも、P1 の契約とトレースの点は出ている",
               all(before.get(k) not in (None, "0") for k in ("P1-CONTRACT", "P1-TRACE")), before)
        st, p = d.prof.post(f"/exam_versions/{d.ev}/change_release", {}, rev=0)
        c.true("適格なカードがないと、変更を公開できない", st == 409, f"HTTP {st} {common.cell(p, 300)}")
        c.eq("公開できないとき、公開の記録・状態", [0, "FROZEN"], [srv.n("change_releases"), d.state])
        st, _ = d.stu.get(d.a("change"))
        c.true("学生に変更カードは出ない", st in (403, 404, 409), f"HTTP {st}")
        st, _ = d.stu.post(d.a("prediction"), {"change_set": ["R3"], "keep_set": ["A8"], "reasons": {"R3": "x", "A8": "x"}}, rev=d.rev)
        c.true("Part 2 へ進めない（予測を受け付けない）", st == 409, f"HTTP {st}")
        cur = d.grade()["current"]
        p2 = {s["slot_id"]: s["value"] for s in cur["slots"] if s["part"] == "p2"}
        c.true("Part 2 の枠は全部未判定で、0点でも満点でもない", p2 and all("num" not in v and v.get("pending") for v in p2.values()), p2)
        c.eq("Part 2 の計と総点は未判定", [None, None], [val(cur["p2"]), val(cur["total"])])
        c.eq("P1 の点は公開の失敗の前と同じ", before, {k: ratio(v) for k, v in d.slots("p1").items()})
        for op in ("ready", "finalize"):
            st, _ = d.prof.post(d.a(op), rev=d.rev)
            c.true(f"適格0の試験の答案は {op} できない", st == 409, f"HTTP {st}")
        c.eq("適格0の試験で READY・FINAL の成績の行はない", 0, srv.n("grades", "state IN ('ready','final')"))
        b.facts["no_card"].update(p1=before, state=d.state)
    finally:
        srv.stop()
        b.logs.extend(srv.log)
        b.servers.append(srv)


# ---------------------------------------------------------------- 複数人の授業

def enroll(srv: Server, src: Path, names: list[str], facts: dict) -> tuple:
    """授業・名簿・試験版・空の答案を用意する。利用者とログインの cookie は、本物のデモログインで作る。"""
    from n1.api.demo import DemoMaterials
    from n1.core import db, manifest

    prof, users = srv.client(), {}
    for name in names:
        who = srv.client()
        st, p = who.get("/demo/login?role=student")
        if st != 200:
            raise Stop(f"{name}: login HTTP {st}")
        users[name] = (who, p["user_id"])
    st, p = prof.get("/demo/login?role=professor")
    if st != 200 or p.get("role") != "professor":
        raise Stop(f"教授の login HTTP {st}")
    pid = p["user_id"]
    demo = DemoMaterials(src)
    course, ev = db.new_id("c_"), db.new_id("ev_")
    until = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    atts = {n: db.new_id("a_") for n in names}
    conn = db.connect(srv.data / "n1.sqlite3")
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT INTO courses(course_id, title, class_size_frozen) VALUES (?,?,?)", (course, "検収の授業", len(names)))
        for uid, role in [(pid, "professor"), *((u, "student") for _, u in users.values())]:
            conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES (?,?,?)", (course, uid, role))
        manifest.register(conn, exam_version_id=ev, course_id=course, manifest=demo.manifest, selected_card=demo.selected_card)
        conn.execute("COMMIT")
        manifest.approve(conn, ev, pid, resolver=demo.resolver)
        conn.execute("BEGIN IMMEDIATE")
        for n in names:
            conn.execute("INSERT INTO attempts(attempt_id, course_id, exam_version_id, student_id, state, revision, deadline_utc)"
                         " VALUES (?,?,?,?,'DRAFT',0,?)", (atts[n], course, ev, users[n][1], until))
        conn.execute("COMMIT")
    finally:
        conn.close()
    facts["written_directly"] = {"courses": 1, "enrollments": len(names) + 1, "exam_versions（製品の register と approve）": 1,
                                 "attempts（DRAFT・revision 0）": len(names)}
    facts["exam_version_id"], facts["course_id"] = ev, course
    return prof, {n: (users[n][0], prof, atts[n]) for n in names}


def classes_of(srv: Server, ev: str) -> dict:
    """答案ごとの (区分, 理由) の列。バッチの順。"""
    out: dict = {}
    for r in srv.q("SELECT c.attempt_id, c.category, c.reason FROM m9_classifications c JOIN m9_batches b USING(batch_id)"
                   " WHERE b.exam_version_id=? ORDER BY c.rowid", ev):
        out.setdefault(r["attempt_id"], []).append((r["category"], r["reason"]))
    return out


def make_batch(b: Book, lead: Drive, cutoff: str, count: int) -> dict:
    st, batch = lead.prof.post(f"/exam_versions/{lead.ev}/m9/batches", {"cutoff_jst": cutoff}, rev=count)
    if st not in (200, 201):
        raise Stop(f"M9 バッチ {count + 1} HTTP {st} {common.cell(batch, 300)}")
    st, again = lead.prof.get(f"/m9/batches/{batch['batch_id']}")
    b.c["G6-T2"].true(f"バッチ {count + 1} の抽選を再現できる",
                      st == 200 and again.get("reproduced") is True, again.get("reproduced") if isinstance(again, dict) else again)
    return lead.s.q("SELECT cutoff_jst, population_json, selected_json FROM m9_batches WHERE batch_id=?", batch["batch_id"])[0]


def strangers(b: Book, ds: dict) -> None:
    """同じ授業の別の学生と、同じ授業の別の答案の版。1授業1人では確かめられない結び付き。"""
    a, z = ds["m1"], ds["m4"]
    for tail in ("", "/spec", "/quizzes", "/change-ticket", "/matrix?phase=P1"):
        st, _ = z.stu.get(f"/attempts/{a.att}{tail}")
        b.denied("G6-T6", f"同じ授業の別の学生の答案を読む {tail or '/'}", st, (403, 404))
    st, _ = z.stu.post(a.a("decisions"), a.data.decision, rev=a.rev)
    b.denied("G6-T6", "同じ授業の別の学生の答案へ書く", st, (403, 404))
    good, other, before = a.oral_body("q1", FULL), z.oral_body("q1", FULL), a.s.n("orals")
    if good["target_code_sha"] == other["target_code_sha"]:
        raise Stop("m1 と m4 の P2 のコードが同じで、別人の版を試せない")
    st, _ = a.prof.post(a.a("orals"), {**good, "target_code_sha": other["target_code_sha"]}, rev=a.rev)
    b.denied("G6-T5", "口頭の対象に、同じ授業の別の人の P2 コードを指す", st, (409, 422))
    b.c["G6-T5"].eq("別の人の版を指した口頭は残らない", before, a.s.n("orals"))


def finals(b: Book, d: Drive, plan: dict, image: str) -> None:
    """確定して、期待点・全区間の結び付きと照合する。"""
    d.do(d.prof, d.a("finalize"))
    c = b.c["G6-T5"]
    c.eq(f"{d.name}: FINAL", "FINAL", d.state)
    row = g6.grade_rows(d)[-1]
    comp = json.loads(row["components_json"])
    c.eq(f"{d.name}: 最後の成績の行は final", "final", row["state"])
    g6.check_points(c, d, plan, comp)
    g6.linkage(c, d, image)
    d.facts["final"] = {k: ratio(val(comp[k])) for k in ("p1", "p2", "total")}


def to_ready(b: Book, d: Drive, plan: dict) -> None:
    g6.grade_drive(b, d, plan, probe=False)
    d.do(d.prof, d.a("ready"))
    b.c["G6-T2"].eq(f"{d.name}: READY", "READY", d.state)


def classroom(b: Book, args, tmp: Path, student: Student, image: str, drives: dict) -> None:
    srv = Server(args.src, tmp / "class", image)
    facts = b.facts["class"] = {}
    try:
        run_class(b, srv, args, student, drives, facts)
    except Exception:
        # G6-T2 は section が FAIL にする。同じ授業で照合するほかの行も、照合が欠けたまま PASS にしない
        for row in ("G6-T1", "G6-T5", "G6-T6"):
            b.c[row].true("複数人の授業を最後まで実行できる", False)
        raise
    finally:
        srv.stop()
        b.logs.extend(srv.log)
        b.servers.append(srv)


def run_class(b: Book, srv: Server, args, student: Student, drives: dict, facts: dict) -> None:
    c, t5 = b.c["G6-T2"], b.c["G6-T5"]
    prof, members = enroll(srv, args.src, list(CLASS), facts)
    ds = {n: Drive(srv, student, f"class-{n}", None, member=m) for n, m in members.items()}
    drives.update({d.name: d for d in ds.values()})
    lead = ds["m1"]
    for d in ds.values():
        g6.until_frozen(b, d, probe=False)
    lead.release()
    for n, d in ds.items():
        g6.after_release(b, d, CLASS[n], probe=False)
    c.eq("同じ授業の全員に同じカード", 1, len({canonical_sha(d.card) for d in ds.values()}))
    c.eq("公開は1回", 1, srv.n("change_releases", "exam_version_id=?", lead.ev))
    strangers(b, ds)

    # 初回のバッチ：late だけが未 READY
    first = [n for n in CLASS if n != "late"]
    for n in first:
        to_ready(b, ds[n], CLASS[n])
    g6.m8_summary(c, lead, [CLASS[n] for n in first])
    time.sleep(2.5)
    cut = (dt.datetime.now(JST) - dt.timedelta(seconds=1)).replace(microsecond=0).isoformat()
    row = make_batch(b, lead, cut, 0)
    pop, chosen = json.loads(row["population_json"]), json.loads(row["selected_json"])
    got = classes_of(srv, lead.ev)
    want = {n: g6.expected_category(CLASS[n]) for n in first} | {"late": "excluded"}
    c.eq("初回のバッチで、全員に M9 の区分がちょうど1つ", {n: [v] for n, v in want.items()},
         {n: [k for k, _ in got.get(d.att, [])] for n, d in ds.items()})
    late_reason = (got.get(ds["late"].att) or [("", "")])[0][1]
    c.true("締切のときに未 READY の答案は、採点待ちの理由を持つ", "採点待ち" in (late_reason or ""), late_reason)
    pool = sorted(ds[n].att for n in first if want[n] == "sample_pool")
    c.eq("抽選の母集団は、要確認のない READY の人だけ", pool, sorted(pop["pool"]))
    k = min(len(pool), max(2, -(-len(CLASS) // 20)))  # min(件数, max(2, ceil(0.05×人数)))
    c.eq("抽選の人数", k, len(set(chosen)))
    c.true("当選者は母集団の中の人", set(chosen) <= set(pool), chosen)

    # 抽選に外れた人も、同じ尺度で確定できる
    missed = [n for n in first if ds[n].att in pool and ds[n].att not in chosen]
    t5.true("抽選に外れた人がいる", missed, missed)
    for n in first:
        finals(b, ds[n], CLASS[n], args.image_digest)
    t5.eq("抽選に外れた人も全員 FINAL", ["FINAL"] * len(missed), [ds[n].state for n in missed])
    facts["first_batch"] = {"classes": want, "selected": [n for n in first if ds[n].att in chosen], "missed": missed, "k": k}

    # 後続のバッチ：締切のあとに READY になった late は、次のバッチに1度だけ入る
    to_ready(b, ds["late"], CLASS["late"])
    g6.before_m9(c, ds["late"])
    g6.m8_summary(c, lead, list(CLASS.values()))
    day = dt.datetime.now(JST).replace(hour=0, minute=0, second=0, microsecond=0)
    st, _ = prof.post(f"/exam_versions/{lead.ev}/m9/batches", {"cutoff_jst": (day + dt.timedelta(days=1)).isoformat()}, rev=1)
    c.true("まだ来ていない締切のバッチは作れない", st == 409, f"HTTP {st}")
    srv.restart(shift_hours=72)
    facts["clock"] = "後続のバッチ2回の間だけ、サーバーの datetime.now() を72時間進めた（serve_shifted.py）。DB には書いていない"
    later = [make_batch(b, lead, (day + dt.timedelta(days=i)).isoformat(), i) for i in (1, 2)]
    srv.restart()
    after = {n: [k for k, _ in classes_of(srv, lead.ev).get(d.att, [])] for n, d in ds.items()}
    c.eq("後続のバッチのあとの区分（late は次のバッチに1度だけ、ほかの人は増えない）",
         {n: [v] for n, v in want.items() if n != "late"} | {"late": ["excluded", g6.expected_category(CLASS["late"])]}, after)
    c.eq("後続の2回の母集団", [[ds["late"].att], []], [json.loads(r["population_json"])["pool"] for r in later])
    facts["later_batches"] = [{"cutoff_jst": r["cutoff_jst"], "selected": json.loads(r["selected_json"])} for r in later]
    finals(b, ds["late"], CLASS["late"], args.image_digest)

    # 全員が FINAL の試験への別解追記
    g6.amend(b, [(ds[n], CLASS[n]) for n in CLASS], [])
