"""教材担当の期待値モデル（台本から期待値を機械的に作る）。

参照実装（materials/reference/）とは別に、設計 §2.1 と §2.2 の文面から書いた小さな写像で、
参照実装を import・実行しない。Day 2 以降の隔離 worker で、参照実装の実測がこのモデルの期待値と
一致することを確かめる（二つの独立した実装の突き合わせ）。
"""

from __future__ import annotations

from datetime import date, timedelta


class Raw:
    def __init__(self, v):
        self.v = v


class Err(Exception):
    def __init__(self, name):
        self.name = name


def iso(d):
    return d.isoformat()


def parse_date(s):
    return date.fromisoformat(s)


class Model:
    """version: 標準日数 std、延滞単価 daily、0日拒否 zero、変異 mut（集合）。

    C7 の延滞料: 猶予日数 grace、1冊の上限 cap（None は上限なし）、
    initial_exempt（初期化で受け取った貸出は延滞料の対象外）。変異 "fee_initial" は対象外の扱いをやめる。
    """

    def __init__(self, std=14, daily=0, zero=False, mut=(), grace=0, cap=None, initial_exempt=False):
        self.std, self.daily, self.zero, self.mut = std, daily, zero, set(mut)
        self.grace, self.cap, self.initial_exempt = grace, cap, initial_exempt

    def with_mut(self, *m):
        return Model(self.std, self.daily, self.zero, set(self.mut) | set(m),
                     grace=self.grace, cap=self.cap, initial_exempt=self.initial_exempt)


P1 = Model()
C2 = Model(std=21)
C1 = Model(daily=100)
C6 = Model(zero=True)
C7 = Model(daily=100, grace=3, cap=1000, initial_exempt=True)
CARD_MODEL = {"P1": P1, "C2": C2, "C1": C1, "C6": C6, "C7": C7}


class State:
    def __init__(self):
        self.copies = {}
        self.borrowers = set()
        self.loans = {}      # internal id -> dict
        self.counter = 0
        self.ref = {}        # internal id -> expected ref string


def _id_ok(v):
    return isinstance(v, str) and v != ""


def _check_id(v):
    if isinstance(v, Raw):
        v = v.v
    if not _id_ok(v):
        raise Err("InvalidInput")


def _date_of(v):
    if isinstance(v, Raw):
        raise Err("InvalidDate")
    return parse_date(v)


def _check_period(v):
    if isinstance(v, Raw):
        v = v.v
    if v is None:
        return
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise Err("InvalidPeriod")


def _val(v):
    return v.v if isinstance(v, Raw) else v


def init_library(args):
    copies, borrowers, loans = args["copies"], args["borrowers"], args.get("initial_loans", [])
    if isinstance(copies, Raw) or isinstance(borrowers, Raw) or isinstance(loans, Raw):
        raise Err("InvalidInput")
    for c in copies:
        if isinstance(c, Raw):
            raise Err("InvalidInput")
        _check_id(c["copy_id"])
    for c in copies:
        _check_period(c["period_days"])
    for b in borrowers:
        _check_id(b)
    recs = []
    for r in loans:
        if isinstance(r, Raw):
            raise Err("InvalidInput")
        for k in ("loan_id", "copy_id", "borrower_id"):
            _check_id(r[k])
        b_on, d_on = r["borrowed_on"], r["due_on"]
        if isinstance(b_on, Raw) or isinstance(d_on, Raw):
            raise Err("InvalidDate")
        recs.append((r, parse_date(b_on), parse_date(d_on)))
    cids = [c["copy_id"] for c in copies]
    if len(set(cids)) != len(cids) or len(set(borrowers)) != len(borrowers):
        raise Err("InvalidInput")
    lids = [r["loan_id"] for r in loans]
    lcopies = [r["copy_id"] for r in loans]
    if len(set(lids)) != len(lids) or len(set(lcopies)) != len(lcopies):
        raise Err("InvalidInput")
    for r in loans:
        if r["copy_id"] not in cids or r["borrower_id"] not in borrowers:
            raise Err("InvalidInput")
    for r, b_on, d_on in recs:
        if d_on < b_on:
            raise Err("InvalidDate")
    s = State()
    for c in copies:
        s.copies[c["copy_id"]] = c["period_days"]
    s.borrowers = set(borrowers)
    for r, b_on, d_on in recs:
        s.loans[r["loan_id"]] = {"loan_id": r["loan_id"], "copy_id": r["copy_id"], "borrower_id": r["borrower_id"],
                                 "borrowed_on": b_on, "due_on": d_on, "returned_on": None, "initial": True}
        s.ref[r["loan_id"]] = r["loan_id"]
    return s


def _state(v):
    if not isinstance(v, State):
        raise Err("InvalidInput")
    return v


def _open(s, copy_id):
    return any(l["copy_id"] == copy_id and l["returned_on"] is None for l in s.loans.values())


def borrow(m, args):
    s = _state(args["state"])
    _check_id(args["copy_id"])
    _check_id(args["borrower_id"])
    on = _date_of(args["on"])
    cid, bid = args["copy_id"], args["borrower_id"]
    if cid not in s.copies:
        raise Err("UnknownCopy")
    if bid not in s.borrowers:
        raise Err("UnknownBorrower")
    if "skip_dup" not in m.mut and _open(s, cid):
        raise Err("AlreadyLoaned")
    days = m.std if s.copies[cid] is None else s.copies[cid]
    if m.zero and "no_zero" not in m.mut and days == 0:
        raise Err("ZeroPeriod")
    try:
        due = on + timedelta(days=days)
    except OverflowError:
        raise Err("InvalidDate")
    while True:
        s.counter += 1
        lid = "LN%d" % s.counter
        if lid not in s.loans:
            break
    s.loans[lid] = {"loan_id": lid, "copy_id": cid, "borrower_id": bid, "borrowed_on": on, "due_on": due, "returned_on": None}
    return s.loans[lid]


def return_book(m, args):
    s = _state(args["state"])
    _check_id(args["loan_id"])
    on = _date_of(args["on"])
    loan = s.loans.get(args["loan_id"])
    if loan is None:
        raise Err("UnknownLoan")
    if loan["returned_on"] is not None:
        raise Err("AlreadyReturned")
    before = (on <= loan["borrowed_on"]) if "ret_le" in m.mut else (on < loan["borrowed_on"])
    if before:
        raise Err("InvalidDate")
    overdue = (on - loan["due_on"]).days
    limit = 1 if "fee_gt1" in m.mut else 0
    charged = overdue - m.grace
    fee = m.daily * charged if charged > limit else 0
    if m.cap is not None:
        fee = min(fee, m.cap)
    if m.initial_exempt and loan.get("initial") and "fee_initial" not in m.mut:
        fee = 0
    loan["returned_on"] = on
    return {"loan_id": loan["loan_id"], "returned_on": on, "fee_yen": fee}


def due_date(m, args):
    s = _state(args["state"])
    _check_id(args["loan_id"])
    loan = s.loans.get(args["loan_id"])
    if loan is None:
        raise Err("UnknownLoan")
    return loan["due_on"]


def active_loans(m, args):
    s = _state(args["state"])
    b = args.get("borrower_id")
    if b is not None:
        _check_id(b)
        if b not in s.borrowers:
            raise Err("UnknownBorrower")
    rows = [l for l in s.loans.values() if l["returned_on"] is None and (b is None or l["borrower_id"] == b)]
    rows.sort(key=lambda l: (l["copy_id"], l["loan_id"]), reverse=("desc" in m.mut))
    return rows


def _record_json(s, l, ref=None):
    return {"type": "LoanRecord", "loan_id": ref or s.ref.get(l["loan_id"], l["loan_id"]), "copy_id": l["copy_id"],
            "borrower_id": l["borrower_id"], "borrowed_on": iso(l["borrowed_on"]), "due_on": iso(l["due_on"])}


def simulate(steps, m):
    """台本の steps を m で実行し、期待値の steps（interfaces §3）を返す。"""
    env = {}
    out = []

    def conv(name, v, call):
        if isinstance(v, dict) and "$raw" in v:
            return Raw(v["$raw"])
        if isinstance(v, str) and v.startswith("$"):
            ref = v[1:]
            if "." in ref:
                b, f = ref.split(".", 1)
                return env[b][f]
            return env[ref]
        return v

    for st in steps:
        call, raw = st["call"], st["args"]
        args = {}
        for k, v in raw.items():
            if call == "init_library" and k in ("copies", "initial_loans") and isinstance(v, list):
                args[k] = [Raw(e["$raw"]) if (isinstance(e, dict) and "$raw" in e) else
                           {kk: (Raw(vv["$raw"]) if isinstance(vv, dict) and "$raw" in vv else vv) for kk, vv in e.items()}
                           for e in v]
            else:
                args[k] = conv(k, v, call)
        try:
            if call == "init_library":
                s = init_library(args)
                if st.get("bind"):
                    env[st["bind"]] = s
                out.append({"kind": "state"})
                continue
            if call == "borrow":
                l = borrow(m, args)
                st_ = args["state"]
                bind = st.get("bind")
                if not bind:
                    raise AssertionError("成功する borrow には bind が必要: %r" % (st,))
                out.append({"kind": "return", "value": _record_json(st_, l, "$new:" + bind)})
                st_.ref[l["loan_id"]] = "$%s.loan_id" % bind
                env[bind] = l
            elif call == "return_book":
                st_ = args["state"]
                r = return_book(m, args)
                out.append({"kind": "return", "value": {"type": "ReturnReceipt", "loan_id": st_.ref.get(r["loan_id"], r["loan_id"]),
                                                       "returned_on": iso(r["returned_on"]), "fee_yen": r["fee_yen"]}})
                if st.get("bind"):
                    env[st["bind"]] = r
            elif call == "due_date":
                out.append({"kind": "return", "value": iso(due_date(m, args))})
            elif call == "active_loans":
                st_ = args["state"]
                rows = active_loans(m, args)
                out.append({"kind": "return", "value": [_record_json(st_, l) for l in rows]})
            else:
                raise AssertionError(call)
        except Err as e:
            out.append({"kind": "raise", "exception": e.name})
    return out
