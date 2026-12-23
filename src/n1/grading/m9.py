"""M9 の分類・バッチ・抽選（設計 §6.2、P2-7・P3-2・P3-7）。精読の範囲だけを決め、得点には使わない。

    run_batch(conn, exam_version_id, cutoff_jst, *, actor_id, now_utc=None) -> dict
    m9_draw(conn, batch_id) -> dict        保存した母集団と seed から抽選を再生し、保存結果と照合する
    batch_view(conn, batch_id) -> dict
    classification(conn, attempt_id) -> dict | None   ①か②に入った区分（無ければ最新の③）
    ready_at_utc(conn, attempt_id) -> str | None       READY の時刻（遷移の監査のサーバー時刻、P3-7）

分類（優先順）：
- ① flag：READY（か FINAL）で、M8 の②が算出でき、M8 の①か②が「要確認」。全件精読。
- ② sample_pool：READY で②が算出でき、「要確認」が無い（①が N/A でも入る）。抽選の母集団。
- ③ excluded：それ以外（採点待ち・②が算出できない・M8 が無い）。理由を残し、後のバッチで①②へ移れる。

バッチ：初回は授業共通の集計締切（任意の時刻、JST）。以降は毎日 00:00 JST。Attempt は、適格になった時刻
（②を算出できた最初の M8 の記録の時刻＝ふつうは READY の時刻）以降（同時刻を含む）の最初のバッチに一度だけ
入る（P3-2）。時刻はどれもサーバーが書き、利用者は指定できない。取り直し（refresh_ready）や RubricAmendment の
再計算で M8 を書き足しても、適格になった時刻は後ろへずれない（P3-7）。
バッチは追記のみで、同じ締切で呼び直しても引き直さず、保存したものを返す。RubricAmendment の再計算でも
引き直さない（P3-4。区分が変わる答案は amend が教授の確認に回す）。

抽選：seed はサーバーが初回のバッチを作るときに自動で作り、ExamVersion ごとに一度だけ保存する。
- 初回の抽選（②が1件以上ある最初のバッチ）：正規 JSON {"cutoff_jst", "seed"} の SHA-256 を整数にして
  `random.Random` を初期化し、Attempt ID 昇順の②から `sample` を1回呼ぶ。
  人数は min(②の件数, max(min_k, ceil(rate × クラス人数)))（クラス人数は courses.class_size_frozen）。
- 後続の抽選（P2-7 の修正）：各答案を初回の当選率 p0 = k0 / n0 で独立に選ぶ。乱数は正規 JSON
  {"attempt_id", "cutoff_jst", "seed"} の SHA-256 を [0, 1) の値にしたもので、値 < p0 なら当選。
  下限 min_k は後続には適用しない。これで後続バッチの答案の当選率は初回の当選率を超えない。
  マニフェストの m9.later_batch_rule が "later_bernoulli_initial_rate" でなければ、後続の抽選は 409。
"""

from __future__ import annotations

import datetime
import hashlib
import json
import math
import random
import secrets
import sqlite3
import sys
from fractions import Fraction
from typing import Any, Mapping

from n1.contracts import Forbidden, InvalidRequest, NotFound, RevisionConflict, StateConflict
from n1.core import attempts, canonical
from n1.core.db import new_id, utc_now
from n1.core.manifest import get_exam_version
from n1.grading import m8 as m8_mod

JST = datetime.timezone(datetime.timedelta(hours=9))
ALGORITHM = "python-random.Random.sample"
ORDER = "attempt_id_asc"
RULE_INITIAL = "initial_sample"
RULE_LATER = "later_bernoulli_initial_rate"   # P2-7
RULE_NONE = "no_draw"                          # ②が0件
FLAG, SAMPLE, EXCLUDED = "flag", "sample_pool", "excluded"


# ---------------------------------------------------------------- 時刻・設定

def parse_cutoff(cutoff_jst: str) -> datetime.datetime:
    if not isinstance(cutoff_jst, str):
        raise InvalidRequest("cutoff_jst は文字列")
    try:
        dt = datetime.datetime.fromisoformat(cutoff_jst)
    except ValueError as exc:
        raise InvalidRequest(f"cutoff_jst を読めない: {exc}") from exc
    if dt.utcoffset() != datetime.timedelta(hours=9):
        raise InvalidRequest("cutoff_jst は +09:00 の時刻で書く")
    return dt


def _utc(ts: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(ts)


def m9_config(manifest: Mapping) -> dict:
    cfg = manifest.get("m9") or {}
    if cfg.get("algorithm") != ALGORITHM or cfg.get("order") != ORDER:
        raise StateConflict("マニフェストの m9 の algorithm・order が実装と一致しない")
    running = f"{sys.version_info.major}.{sys.version_info.minor}"
    if cfg.get("python_version") != running:
        raise StateConflict(f"マニフェストの m9.python_version が実行中の Python {running} と一致しない")
    min_k, rate = cfg.get("min_k"), cfg.get("rate")
    if isinstance(min_k, bool) or not isinstance(min_k, int) or min_k < 0:
        raise StateConflict("マニフェストの m9.min_k が不正")
    if not isinstance(rate, Mapping) or not all(isinstance(rate.get(k), int) for k in ("num", "den")) or rate["den"] <= 0:
        raise StateConflict("マニフェストの m9.rate が不正")
    # 後続の抽選の規則（P2-7）。初回の抽選だけなら照らさず、後続の抽選をするときに一致を求める
    return {"min_k": min_k, "rate": Fraction(rate["num"], rate["den"]), "later_batch_rule": cfg.get("later_batch_rule")}


# ---------------------------------------------------------------- 抽選（純粋）

def _sha_int(obj: Any) -> int:
    return int.from_bytes(hashlib.sha256(canonical.dumps(obj)).digest(), "big")


def initial_k(pool_size: int, class_size: int, *, min_k: int, rate: Fraction) -> int:
    return min(pool_size, max(min_k, math.ceil(rate * class_size)))


def draw_initial(seed: str, cutoff_jst: str, pool: list[str], k: int) -> list[str]:
    rng = random.Random(_sha_int({"seed": seed, "cutoff_jst": cutoff_jst}))
    return rng.sample(sorted(pool), k)


def draw_later(seed: str, cutoff_jst: str, pool: list[str], p0: Fraction) -> list[str]:
    out = []
    for aid in sorted(pool):
        u = _sha_int({"seed": seed, "cutoff_jst": cutoff_jst, "attempt_id": aid})
        if u < p0 * (1 << 256):
            out.append(aid)
    return out


# ---------------------------------------------------------------- 分類

READY_ACTION = "attempt.transition:ORAL_PENDING->READY"


def ready_at_utc(conn: sqlite3.Connection, attempt_id: str) -> str | None:
    """READY になった時刻（P3-7）。遷移の取引が書いた監査の server_time_utc（サーバー時刻）で、利用者は指定できない。"""
    row = conn.execute(
        "SELECT server_time_utc FROM audit_events WHERE target=? AND action=? ORDER BY rowid LIMIT 1",
        (attempt_id, READY_ACTION),
    ).fetchone()
    return None if row is None else row["server_time_utc"]


def _ready_m8_rows(conn: sqlite3.Connection, attempt_id: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT m.* FROM m8_results m JOIN grades g ON g.grade_id=m.grade_id"
        " WHERE m.attempt_id=? AND g.state='ready' ORDER BY m.rowid", (attempt_id,),
    ).fetchall()


def _classify(conn: sqlite3.Connection, att: sqlite3.Row, cutoff: datetime.datetime) -> tuple[str, str, str | None]:
    """(区分, 理由, 適格になった時刻)。

    区分は最新の READY の成績に対する M8 で決める。適格になった時刻は、②を算出できた最初の M8 の記録の
    時刻（サーバー時刻。ふつうは READY の時刻）。取り直しや RubricAmendment の再計算で M8 を書き足しても
    後ろへずれない（P3-7）。
    """
    if att["state"] not in ("READY", "FINAL"):
        return EXCLUDED, f"採点待ち（{att['state']}）", None
    rows = _ready_m8_rows(conn, att["attempt_id"])
    if not rows:
        return EXCLUDED, "M8 の記録がない", None
    # 区分は締切以前の最新の M8 で決める（締切後に追加された M8 は、締切時点の母集団を変えない。設計 §6.2）。
    # 締切後の変更は RubricAmendment の再計算が needs_review として教授の確認に回す。
    before = [r for r in rows if _utc(r["created_at_utc"]) <= cutoff]

    def available(r) -> bool:
        return m8_mod.delta_available({"delta": json.loads(r["delta_json"] or "{}")})

    if not before:
        first = next((r for r in rows if available(r)), None)
        if first is None:
            delta = json.loads(rows[-1]["delta_json"] or "{}")
            return EXCLUDED, f"M8 の②を算出できない（{delta.get('na') or '理由なし'}）", None
        return EXCLUDED, "締切より後に READY になった（次のバッチ）", first["created_at_utc"]
    row = before[-1]
    delta = json.loads(row["delta_json"] or "{}")
    if not available(row):
        return EXCLUDED, f"M8 の②を算出できない（{delta.get('na') or '理由なし'}）", None
    eligible_at = next(r["created_at_utc"] for r in before if available(r))
    result = {"format_gap": json.loads(row["format_gap_json"] or "{}"), "delta": json.loads(row["delta_json"])}
    if m8_mod.needs_review(result):
        which = [name for key, name in (("format_gap", "①"), ("delta", "②"))
                 if result[key].get("status") == m8_mod.FLAG]
        return FLAG, "M8 " + "・".join(which) + " が要確認", eligible_at
    return SAMPLE, "要確認なし", eligible_at


def category_for(m8_result: Mapping | None) -> str:
    """M8 の結果だけから決まる区分（締切を考えない）。RubricAmendment の差分の表示に使い、M9 には書かない。"""
    if not m8_result or not m8_mod.delta_available(m8_result):
        return EXCLUDED
    return FLAG if m8_mod.needs_review(m8_result) else SAMPLE


def _placed(conn: sqlite3.Connection, exam_version_id: str) -> set[str]:
    """すでに①か②に入った Attempt。"""
    return {r[0] for r in conn.execute(
        "SELECT c.attempt_id FROM m9_classifications c JOIN m9_batches b ON b.batch_id=c.batch_id"
        " WHERE b.exam_version_id=? AND c.category IN ('flag','sample_pool')", (exam_version_id,),
    )}


# ---------------------------------------------------------------- バッチ

def _seed(conn: sqlite3.Connection, exam_version_id: str) -> str:
    conn.execute("INSERT OR IGNORE INTO m9_seeds(exam_version_id, seed) VALUES (?,?)",
                 (exam_version_id, secrets.token_hex(32)))
    return conn.execute("SELECT seed FROM m9_seeds WHERE exam_version_id=?", (exam_version_id,)).fetchone()["seed"]


def _initial_rate(conn: sqlite3.Connection, exam_version_id: str) -> Fraction | None:
    """初回の抽選の当選率 k0 / n0。まだ抽選していなければ None。"""
    rows =conn.execute("SELECT cutoff_jst, population_json FROM m9_batches WHERE exam_version_id=?",
                        (exam_version_id,)).fetchall()
    for row in sorted(rows, key=lambda r: parse_cutoff(r["cutoff_jst"])):
        pop = json.loads(row["population_json"])
        if pop.get("rule") == RULE_INITIAL:
            return Fraction(pop["k"], len(pop["pool"]))
    return None


def _class_size(conn: sqlite3.Connection, course_id: str) -> int:
    row = conn.execute("SELECT class_size_frozen FROM courses WHERE course_id=?", (course_id,)).fetchone()
    size = row["class_size_frozen"] if row else None
    if not isinstance(size, int) or size <= 0:
        raise StateConflict("コースの開講時のクラス人数（class_size_frozen）が固定されていない")
    return size


BATCH_OPERATION = "m9.batch"


def batch_scope(exam_version_id: str) -> str:
    """X-Request-Id の scope（Attempt ではなく ExamVersion ごと）。"""
    return f"m9_batch:{exam_version_id}"


def batch_count(conn: sqlite3.Connection, exam_version_id: str) -> int:
    """ExamVersion のバッチの数。HTTP では If-Match の版として使う。"""
    return conn.execute("SELECT COUNT(*) FROM m9_batches WHERE exam_version_id=?", (exam_version_id,)).fetchone()[0]


def list_batches(conn: sqlite3.Connection, exam_version_id: str) -> list[dict]:
    rows = conn.execute("SELECT batch_id, cutoff_jst FROM m9_batches WHERE exam_version_id=?", (exam_version_id,)).fetchall()
    return [batch_view(conn, r["batch_id"]) for r in sorted(rows, key=lambda r: parse_cutoff(r["cutoff_jst"]))]


def _record_request(conn, exam_version_id: str, request: tuple[str, str] | None, actor_id: str, batch_id: str) -> None:
    if request is None:
        return
    stored = {"response": {"batch_id": batch_id}, "actor_id": actor_id, "operation": BATCH_OPERATION}
    conn.execute("INSERT INTO idempotency(scope, request_id, body_sha, response_json) VALUES (?,?,?,?)",
                 (batch_scope(exam_version_id), request[0], request[1], json.dumps(stored, ensure_ascii=False)))


def run_batch(
    conn: sqlite3.Connection,
    exam_version_id: str,
    cutoff_jst: str,
    *,
    actor_id: str,
    now_utc: str | None = None,
    request_id: str | None = None,
    expected_count: int | None = None,
) -> tuple[dict, bool]:
    """締切 cutoff_jst のバッチを作り、分類と抽選を同じ取引で固定する。(バッチ, 既存か)。

    request_id を渡すと X-Request-Id として冪等に記録する（同じ ID で締切が違えば 409、別の利用者なら 403）。
    expected_count を渡すと、新しいバッチを作る前に既存のバッチの数と照らす（違えば 409）。
    同じ締切のバッチが既にあれば、数を問わず保存したものを返す。
    """
    cutoff = parse_cutoff(cutoff_jst)
    ev = get_exam_version(conn, exam_version_id)
    if not attempts.is_course_professor(conn, ev.course_id, actor_id):
        raise Forbidden("M9 のバッチを作れるのはコースの教授だけ")
    if conn.in_transaction:
        raise RuntimeError("run_batch は取引の外から呼ぶ")
    request = None
    if request_id is not None:
        body_sha = canonical.sha256({"operation": BATCH_OPERATION, "exam_version_id": exam_version_id,
                                     "cutoff_jst": cutoff_jst})
        request = (request_id, body_sha)
    now = _utc(now_utc or utc_now())
    if cutoff > now:
        raise StateConflict("締切がまだ来ていない")
    conn.execute("BEGIN IMMEDIATE")
    try:
        if request is not None:
            replay = attempts.find_replay(conn, batch_scope(exam_version_id), request[0], request[1],
                                          actor_id=actor_id, operation=BATCH_OPERATION)
            if replay is not None:
                conn.execute("ROLLBACK")
                return batch_view(conn, replay["response"]["batch_id"]), True
        existing = conn.execute(
            "SELECT batch_id, cutoff_jst FROM m9_batches WHERE exam_version_id=?", (exam_version_id,)
        ).fetchall()
        for row in existing:
            if parse_cutoff(row["cutoff_jst"]) == cutoff:
                _record_request(conn, exam_version_id, request, actor_id, row["batch_id"])
                conn.execute("COMMIT")
                return batch_view(conn, row["batch_id"]), True
        if expected_count is not None and expected_count != len(existing):
            raise RevisionConflict(f"バッチの数が一致しない（現在 {len(existing)}）")
        if existing:
            last = max(parse_cutoff(r["cutoff_jst"]) for r in existing)
            if cutoff <= last:
                raise StateConflict("締切は前のバッチより後にする（引き直さない）")
            local = cutoff.astimezone(JST)
            if (local.hour, local.minute, local.second, local.microsecond) != (0, 0, 0, 0):
                raise InvalidRequest("後続のバッチの締切は 00:00 JST")
        cfg = m9_config(ev.manifest)
        class_size = _class_size(conn, ev.course_id)
        placed = _placed(conn, exam_version_id)
        rows = conn.execute(
            "SELECT attempt_id, state FROM attempts WHERE exam_version_id=? ORDER BY attempt_id", (exam_version_id,)
        ).fetchall()
        batch_id = new_id("m9b_")
        classes: dict[str, list] = {FLAG: [], SAMPLE: [], EXCLUDED: []}
        effects = []
        for att in rows:
            if att["attempt_id"] in placed:
                continue
            category, reason, ready_at = _classify(conn, att, cutoff)
            classes[category].append(att["attempt_id"])
            effects.append((att["attempt_id"], category, reason, ready_at))

        seed = _seed(conn, exam_version_id)
        pool = sorted(classes[SAMPLE])
        p0 = _initial_rate(conn, exam_version_id)
        if not pool:
            rule, k, selected = RULE_NONE, 0, []
        elif p0 is None:
            rule = RULE_INITIAL
            k = initial_k(len(pool), class_size, min_k=cfg["min_k"], rate=cfg["rate"])
            selected = draw_initial(seed, cutoff_jst, pool, k)
        else:
            rule = RULE_LATER
            if cfg["later_batch_rule"] != RULE_LATER:
                raise StateConflict(f"マニフェストの m9.later_batch_rule が {RULE_LATER} ではない（後続の抽選をしない）")
            selected = draw_later(seed, cutoff_jst, pool, p0)
            k = len(selected)
        population = {
            "rule": rule,
            "pool": pool,
            "flag": sorted(classes[FLAG]),
            "excluded": sorted(classes[EXCLUDED]),
            "k": k,
            "class_size": class_size,
            "min_k": cfg["min_k"],
            "rate": {"num": cfg["rate"].numerator, "den": cfg["rate"].denominator},
            "initial_rate": None if p0 is None else {"num": p0.numerator, "den": p0.denominator},
            "algorithm": ALGORITHM,
            "python": f"{sys.version_info.major}.{sys.version_info.minor}",
            "order": ORDER,
        }
        conn.execute(
            "INSERT INTO m9_batches(batch_id, exam_version_id, cutoff_jst, seed_ref, population_json, selected_json)"
            " VALUES (?,?,?,?,?,?)",
            (batch_id, exam_version_id, cutoff_jst, f"m9_seeds:{exam_version_id}",
             canonical.dumps(population).decode("utf-8"), canonical.dumps(selected).decode("utf-8")),
        )
        for aid, category, reason, ready_at in effects:
            conn.execute(
                "INSERT INTO m9_classifications(attempt_id, batch_id, category, reason, ready_at_utc) VALUES (?,?,?,?,?)",
                (aid, batch_id, category, reason, ready_at),
            )
        conn.execute(
            "INSERT INTO audit_events(event_id, actor_id, action, target, payload_json, server_time_utc) VALUES (?,?,?,?,?,?)",
            (new_id("ev_"), actor_id, "m9.batch", batch_id,
             canonical.dumps({"exam_version_id": exam_version_id, "cutoff_jst": cutoff_jst, "rule": rule,
                              "counts": {c: len(v) for c, v in classes.items()}, "selected": selected}).decode("utf-8"),
             utc_now()),
        )
        _record_request(conn, exam_version_id, request, actor_id, batch_id)
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return batch_view(conn, batch_id), False


def batch_view(conn: sqlite3.Connection, batch_id: str) -> dict:
    row = conn.execute("SELECT * FROM m9_batches WHERE batch_id=?", (batch_id,)).fetchone()
    if row is None:
        raise NotFound("M9 のバッチが見つからない")
    cls = conn.execute(
        "SELECT attempt_id, category, reason, ready_at_utc FROM m9_classifications WHERE batch_id=? ORDER BY attempt_id",
        (batch_id,),
    ).fetchall()
    return {
        "batch_id": row["batch_id"],
        "exam_version_id": row["exam_version_id"],
        "cutoff_jst": row["cutoff_jst"],
        "population": json.loads(row["population_json"]),
        "selected": json.loads(row["selected_json"]),
        "classifications": [dict(r) for r in cls],
    }


def m9_draw(conn: sqlite3.Connection, batch_id: str) -> dict:
    """保存した母集団・seed・締切から抽選を再生し、保存した結果と一致するかを返す（P3-7）。引き直しはしない。"""
    view = batch_view(conn, batch_id)
    pop = view["population"]
    seed_row = conn.execute("SELECT seed FROM m9_seeds WHERE exam_version_id=?", (view["exam_version_id"],)).fetchone()
    if seed_row is None:
        raise StateConflict("M9 の seed がない")
    if pop["rule"] == RULE_INITIAL:
        again = draw_initial(seed_row["seed"], view["cutoff_jst"], pop["pool"], pop["k"])
    elif pop["rule"] == RULE_LATER:
        p0 = Fraction(pop["initial_rate"]["num"], pop["initial_rate"]["den"])
        again = draw_later(seed_row["seed"], view["cutoff_jst"], pop["pool"], p0)
    else:
        again = []
    if again != view["selected"]:
        raise StateConflict("保存した抽選結果を再生できない")
    return {"batch_id": batch_id, "selected": again, "reproduced": True}


def classification(conn: sqlite3.Connection, attempt_id: str) -> dict | None:
    """①か②に入った区分。無ければ最新の③。どれも無ければ None。"""
    rows = conn.execute(
        "SELECT c.*, b.cutoff_jst, b.selected_json FROM m9_classifications c JOIN m9_batches b ON b.batch_id=c.batch_id"
        " WHERE c.attempt_id=? ORDER BY c.rowid DESC", (attempt_id,),
    ).fetchall()
    ready_at = ready_at_utc(conn, attempt_id)
    for row in rows:
        if row["category"] in (FLAG, SAMPLE):
            return {"batch_id": row["batch_id"], "category": row["category"], "reason": row["reason"],
                    "cutoff_jst": row["cutoff_jst"], "selected": attempt_id in json.loads(row["selected_json"] or "[]"),
                    "eligible_at_utc": row["ready_at_utc"], "ready_at_utc": ready_at}
    if rows:
        r = rows[0]
        return {"batch_id": r["batch_id"], "category": r["category"], "reason": r["reason"],
                "cutoff_jst": r["cutoff_jst"], "selected": False,
                "eligible_at_utc": r["ready_at_utc"], "ready_at_utc": ready_at}
    return None
