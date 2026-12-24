"""G6 の一部：教授の閲覧・読了・分数の記録（必須項目 M9。interfaces §9.16・§9.18）を、画面のフォームと DB から照合する。

画面の文言は変わりうるので手がかりにしない。フォームの送り先・name・値、HTTP のステータス、DB の行だけを見る。
"""

from __future__ import annotations

import datetime as dt
import json
import re
import time
import uuid
from html.parser import HTMLParser

from common import JST, Checks

KINDS = ("read", "prep", "oral")
# §9.18：0〜600 の整数でない分数は 422。int() が扱えない桁数も、500 や別のエラーにしない
BAD_MINUTES = {"601": "601", "空": "", "文字": "abc", "負の数": "-1", "小数": "1.5", "5000桁": "9" * 5000}
# 学生向けの応答を前後で比べるときに除く値。開くたびに作り直す、フォームの隠し欄の要求 ID だけ
VOLATILE = re.compile(r'(?<=<input type="hidden" name="request_id" value=")ui-[0-9a-f]{32}(?=")')


# 終了タグがなく、中に要素を持たない要素
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}


# 中身を文字として扱う要素。noscript は、スクリプトが有効なブラウザに合わせる
RAW_TEXT = ("script", "style", "textarea", "title", "xmp", "iframe", "noembed", "noframes", "noscript")

# 以下は、終了タグの省略を HTML の仕様（Tree construction）に沿って補うための分類
FORMATTING = set("a b big code em font i nobr s small strike strong tt u".split())
CELLS = {"td", "th", "caption"}
SCOPE = CELLS | {"html", "table", "template", "applet", "marquee", "object"}  # 外側の要素を、中の終了タグでは閉じられない
MARKERS = SCOPE - {"html", "table"}  # 閉じると、中の書式の要素（b など）も終わる
CLOSES_P = set("""address article aside blockquote center dd details dialog dir div dl dt fieldset figcaption figure footer form
    h1 h2 h3 h4 h5 h6 header hgroup hr li listing main menu nav ol p plaintext pre search section summary table ul xmp""".split())
SPECIAL = CLOSES_P | SCOPE | set("""body button colgroup frameset head iframe noembed noframes noscript script select style
    tbody textarea tfoot thead title tr""".split())
# 開始タグが来ると閉じる、表の中の要素
_ROWS = CELLS | {"colgroup", "tr"}
_SECTIONS = _ROWS | {"tbody", "thead", "tfoot"}
CLOSES_IN_TABLE = {"td": _ROWS - {"tr"}, "th": _ROWS - {"tr"}, "tr": _ROWS,
                   **dict.fromkeys(("tbody", "thead", "tfoot", "caption", "colgroup"), _SECTIONS)}
# 直前の要素がこれなら閉じる
CLOSES_LAST = {"option": {"option"}, "optgroup": {"option", "optgroup"}, "rt": {"rt", "rp"}, "rp": {"rt", "rp"}}

CSS_WIDE = {"inherit", "initial", "unset", "revert", "revert-layer"}
# display は1語の値だけを有効と認める。2語の値（block flow など）は隠す指定になり得ないので、捨てても見える側には変わらない
DISPLAY = CSS_WIDE | set("""none block inline flow flow-root flex grid table ruby list-item contents math inline-block inline-flex
    inline-grid inline-table table-row-group table-header-group table-footer-group table-row table-cell table-column-group
    table-column table-caption ruby-text -webkit-box -webkit-inline-box""".split())
UNKNOWN = "?"  # ここでは判断できない値。隠す側として扱う
# 標準モードと言い切れる文書の先頭。これ以外は、互換モードかもしれない
STANDARD_DOCTYPE = re.compile(r"\ufeff?[ \t\r\n\f]*<!doctype[ \t\r\n\f]+html[ \t\r\n\f]*>", re.I)
_NUMBER = re.compile(r"([+-]?(?:\d*\.)?\d+(?:e[+-]?\d+)?)%?")
VALID = {
    "display": lambda v: v in DISPLAY,
    "visibility": lambda v: v in CSS_WIDE | {"visible", "hidden", "collapse"},
    "opacity": lambda v: v in CSS_WIDE or _NUMBER.fullmatch(v) is not None,
    "content-visibility": lambda v: v in CSS_WIDE | {"visible", "auto", "hidden"},
}


def _style(text: str) -> dict[str, str]:
    """style 属性のうち、表示に関わるプロパティの有効な値。!important が優先し、同じ優先度なら後の宣言が勝つ。

    ブラウザは無効な値の宣言を捨てる。var() などの関数やエスケープを含む値は、捨てずに UNKNOWN にする。
    名前にエスケープがある宣言は、どのプロパティか分からないので、UNKNOWN という名前で残す。
    """
    found: dict[str, tuple[bool, str]] = {}
    text = re.sub(r"/\*.*?(\*/|$)", " ", text, flags=re.S)
    # 引用符と括弧の中の ; では区切らない
    for decl in re.findall(r"""(?:"[^"]*"|'[^']*'|\([^)]*\)|[^;])+""", text):
        key, _, value = decl.partition(":")
        key = key.strip().lower()
        value, important = re.subn(r"!\s*important\s*$", "", value.lower())
        value = value.strip()
        if "\\" in key:
            found[UNKNOWN] = (False, UNKNOWN)
        if key in VALID and ("(" in value or "\\" in value):
            value = UNKNOWN
        if key in VALID and (value == UNKNOWN or VALID[key](value)) and (important or not found.get(key, (False, ""))[0]):
            found[key] = (bool(important), value)
    return {k: v for k, (_, v) in found.items()}


class _Element:
    """開いている1つの要素が、中の欄を見えなくするか、操作できなくするか。

    見るのは属性と style 属性だけ。CSS ファイルのクラスによる非表示は分からない。
    閉じた details の中の欄は、教授が見出しを押せば開いて入力できるので、書き換えられる欄に数える。
    ただし見出し（summary）が隠れていれば開けないので、数えない（_Forms で判定する）。
    """

    def __init__(self, tag: str, a: dict):
        style = _style(a.get("style") or "")
        opacity = _NUMBER.fullmatch(style.get("opacity", ""))
        self.tag = tag
        self.blocks = (bool({"hidden", "inert", "popover"} & set(a)) or tag == "template" or (tag == "dialog" and "open" not in a)
                       or style.get("display") in ("none", UNKNOWN) or style.get("content-visibility") in ("hidden", UNKNOWN)
                       or style.get("opacity") == UNKNOWN or UNKNOWN in style
                       or (opacity is not None and float(opacity[1]) <= 0))
        # visibility だけは、中の要素が visible に戻せる。None は親から受け継ぐ
        self.visible = {"visible": True, "initial": True, "hidden": False, "collapse": False, UNKNOWN: False}.get(style.get("visibility"))
        self.closed = tag == "details" and "open" not in a
        self.disabled = tag == "fieldset" and "disabled" in a
        self.legend = None  # 最初の legend。無効な fieldset でも、この中の欄だけは使える


class _Forms(HTMLParser):
    """送り先が action のフォームと、その欄を集める。

    終了タグの省略は補うが、完全な HTML パーサーではない。補いきれない入れ違いは、隠れている側に倒す。
    """

    CDATA_CONTENT_ELEMENTS = RAW_TEXT  # 中のタグを通知させない

    def __init__(self, action: str, standard: bool):
        super().__init__()
        self.standard = standard  # 偽なら互換モードかもしれないので、table で p を閉じない
        self.action, self.forms, self.typed, self._open, self._stack = action, [], [], None, []

    def _find(self, tags, stop) -> int | None:
        """tags のどれかである、いちばん内側の要素の位置。先に stop の要素に当たれば None。"""
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i].tag in tags:
                return i
            if self._stack[i].tag in stop:
                return None
        return None

    def _close(self, i: int) -> None:
        """i 番目の要素を、中の要素ごと閉じる。閉じ忘れた書式の要素（b など）は、ブラウザが続きで開き直すので残す。"""
        keep = []
        for x in self._stack[i:]:
            if x.tag in MARKERS:
                break
            if x.tag in FORMATTING:
                keep.append(x)
        self._stack[i:] = keep

    def _close_implied(self, tag: str) -> None:
        """開始タグ tag が来たときに、終了タグがなくても閉じる要素を閉じる。"""
        if tag in ("li", "dt", "dd"):
            i = self._find({"li"} if tag == "li" else {"dt", "dd"}, SPECIAL - {"address", "div", "p"})
            if i is not None:
                self._close(i)
        if tag in CLOSES_P and (tag != "table" or self.standard):
            i = self._find({"p"}, SCOPE | {"button"})
            if i is not None:
                self._close(i)
        if tag in CLOSES_IN_TABLE:
            while (i := self._find(CLOSES_IN_TABLE[tag], {"table", "template"})) is not None:
                self._close(i)
        if self._stack and self._stack[-1].tag in CLOSES_LAST.get(tag, ()):
            self._close(len(self._stack) - 1)
            if tag == "optgroup" and self._stack and self._stack[-1].tag == "optgroup":
                self._close(len(self._stack) - 1)

    def _in_template(self) -> bool:
        return any(x.tag == "template" for x in self._stack)

    def _disabled(self) -> bool:
        """無効な fieldset の中か。中の欄は、入力も送信もできない。"""
        return any(x.disabled and not any(x.legend is y for y in self._stack) for x in self._stack)

    @staticmethod
    def _shown(path: list[_Element]) -> bool:
        """並びの最後の要素が、見えて操作できるか。"""
        visible = [x.visible for x in path if x.visible is not None]
        return not any(x.blocks for x in path) and (not visible or visible[-1])

    def handle_starttag(self, tag, attrs):
        self._close_implied(tag)
        a, parent = dict(attrs), self._stack[-1] if self._stack else None
        me = _Element(tag, a)
        if self._in_template():
            pass  # 画面に出ない部品なので、フォームも欄も数えない
        elif tag == "form":
            self._open = {} if a.get("action") == self.action and (a.get("method") or "").lower() == "post" else None
            if self._open is not None:
                self.forms.append(self._open)
                self.typed.append(set())
        elif tag == "legend" and parent and parent.tag == "fieldset" and parent.legend is None:
            parent.legend = me
        elif tag == "summary" and parent and parent.closed and not self._shown([*self._stack, me]):
            parent.blocks = True
        elif self._open is not None and tag in ("input", "button") and a.get("name") and "disabled" not in a and not self._disabled():
            # 見えない欄も送信はされるので、フォームの値には残す
            self._open[a["name"]] = a.get("value") or ""
            if (tag == "input" and (a.get("type") or "text").lower() in ("text", "number") and "readonly" not in a
                    and self._shown([*self._stack, me])):
                self.typed[-1].add(a["name"])
        if tag not in VOID:
            self._stack.append(me)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)  # HTML では <div/> と書いても閉じない
        if tag in RAW_TEXT:
            self.set_cdata_mode(tag)

    def handle_endtag(self, tag):
        if tag == "form" and not self._in_template():
            self._open = None
            i = self._find({"form"}, SCOPE)
            if i is not None:
                del self._stack[i]  # フォームだけを閉じ、中で開いたままの要素は残す
        elif tag in SPECIAL:
            in_table = tag in CLOSES_IN_TABLE or tag == "table"
            i = self._find({tag}, {"table", "template"} if in_table else SCOPE | {"p": {"button"}, "li": {"ol", "ul"}}.get(tag, set()))
            if i is not None:
                self._close(i)
        elif (i := self._find({tag}, SCOPE if tag in FORMATTING else SPECIAL)) is not None:
            if any(x.tag in SPECIAL for x in self._stack[i:]):
                del self._stack[i]  # <b><p></b> の p は開いたまま残る
            else:
                self._close(i + 1)
                del self._stack[i]


def _parsed(page, att: str) -> _Forms:
    text = str(page)
    p = _Forms(f"/ui/roster/{att}/reading", STANDARD_DOCTYPE.match(text) is not None)
    p.feed(text)
    return p


def reading_forms(page, att: str) -> dict[str, dict]:
    """1人分の画面にある記録のフォームを、kind → {name: value} にする。"""
    return {f.get("kind", ""): f for f in _parsed(page, att).forms}


def minutes_editable(page, att: str) -> list[str]:
    """分数の欄（name=minutes）を人が書き換えられる記録のフォームの kind。"""
    p = _parsed(page, att)
    return sorted(f.get("kind", "") for f, typed in zip(p.forms, p.typed) if "minutes" in typed)


def shows(text: str, n: int) -> bool:
    """本文に数 n が単独の値として出るか。ID やハッシュの一部は数えない。"""
    return re.search(rf"(?<![0-9A-Za-z_.]){n}(?=min|\.(?!\d)|[^0-9A-Za-z_.]|$)", text) is not None


class Readings:
    """1本の答案の照合。first_view → refused → record →（確定）→ after_final の順に呼ぶ。"""

    def __init__(self, c: Checks, d, paths: list[str], *, wait: float = 1.1):
        self.c, self.d, self.paths, self.wait = c, d, paths, wait
        self.values: list[int] = []

    # ---- 読み取り

    def views(self) -> list[dict]:
        return self.d.s.q("SELECT * FROM professor_views WHERE attempt_id=?", self.d.att)

    def rows(self) -> list[dict]:
        return self.d.s.q("SELECT * FROM professor_readings WHERE attempt_id=? ORDER BY rowid", self.d.att)

    def page(self):
        return self.d.prof.get(f"/ui/roster/{self.d.att}")

    def shot(self) -> dict:
        """記録が変えてはいけないもの。"""
        return {"state": self.d.state, "revision": self.d.rev, "grade": self.d.grade(),
                **{t: self.d.s.q(f"SELECT * FROM {t} WHERE attempt_id=? ORDER BY rowid", self.d.att)
                   for t in ("grades", "m8_results", "m9_classifications")}}

    def student_bodies(self) -> dict[str, tuple[int, str]]:
        out = {}
        for path in self.paths:
            st, body = self.d.stu.get(path)
            out[path] = (st, body if isinstance(body, str) else json.dumps(body, ensure_ascii=False))
        return out

    def student_shot(self) -> dict[str, tuple[int, str]]:
        """学生向けの応答から、開くたびに変わる値だけを除いたもの。前後の比較に使う。"""
        return {p: (st, VOLATILE.sub("*", t)) for p, (st, t) in self.student_bodies().items()}

    def post(self, who, form: dict) -> tuple[int, object]:
        return who.post(f"/ui/roster/{self.d.att}/reading", form=form)

    def send(self, who, form: dict) -> int:
        return self.post(who, form)[0]

    def minutes_in(self, page) -> list:
        """画面に出ている、準備と口頭の分数。"""
        forms = reading_forms(page, self.d.att)
        return [(forms.get(k) or {}).get("minutes") for k in ("prep", "oral")]

    def new(self, kind: str, minutes=None, rid: str | None = None) -> dict:
        form = {"request_id": rid or f"g6-reading-{uuid.uuid4().hex}", "kind": kind}
        return form if minutes is None else {**form, "minutes": str(minutes)}

    # ---- 照合

    def first_view(self) -> None:
        """READY の答案を教授が画面で初めて開いたときだけ、閲覧が1行記録されること。"""
        c, n = self.c, self.d.name
        self.student_bodies()  # 学生自身が初めて開いたことによる変化を、比べる前に済ませる
        before, student = self.shot(), self.student_shot()
        c.eq(f"{n}: 教授が開く前は、閲覧の記録がない", 0, len(self.views()))
        time.sleep(self.wait)  # 閲覧の時刻を、前後の操作と秒の単位で分ける
        st, _ = self.page()
        time.sleep(self.wait)
        rows = self.views()
        c.eq(f"{n}: 教授が1人分の画面を開くと、初回閲覧が1行記録される", [200, 1], [st, len(rows)])
        roles = [x["role"] for r in rows for x in self.d.s.q(
            "SELECT e.role FROM enrollments e JOIN attempts a ON a.course_id=e.course_id WHERE a.attempt_id=? AND e.user_id=?",
            self.d.att, r["professor_id"])]
        c.eq(f"{n}: 閲覧の記録は、その授業の教授のもの", ["professor"], roles)
        self.unchanged("初回閲覧", before)
        self.same_for_student("教授の初回の閲覧", student)  # 開き直すと消える漏れもあるので、開き直す前に比べる
        self.page()
        c.true(f"{n}: 開き直しても、初回閲覧の行と時刻が変わらない", rows and self.views() == rows, {"rows": len(self.views())})
        self.unchanged("初回閲覧と開き直し", before)
        self.same_for_student("教授の閲覧と開き直し", student)

    def refused(self, when: str) -> None:
        """分類の前と対象外の答案では、読了を記録できないこと。"""
        before = self.rows()
        st = self.send(self.d.prof, self.new("read"))
        self.c.eq(f"{self.d.name}: {when}、読了の記録は 409 で、行が増えない", [409, before], [st, self.rows()])
        st, page = self.page()
        self.c.eq(f"{self.d.name}: {when}、画面に読了のフォームがない", [200, False],
                  [st, "read" in reading_forms(page, self.d.att)])

    def record(self) -> None:
        """分類のあとの読了・準備・口頭の記録と、拒否、点への影響がないこと。"""
        c, d, n = self.c, self.d, self.d.name
        texts = [t for _, t in self.student_bodies().values()]
        # 学生の画面にもともと出ている数を避けて選び、あとで漏れを探す目印にする
        self.values = [v for v in range(599, 400, -1) if not any(shows(t, v) for t in texts)][:4]
        prep1, oral, prep2, _ = self.values
        before, student, start = self.shot(), self.student_shot(), len(self.rows())
        viewer = [r["professor_id"] for r in self.views()]

        page = self.page()[1]
        forms = reading_forms(page, d.att)
        c.eq(f"{n}: 分類のあと、画面に読了・準備・口頭の3つのフォームがある", sorted(KINDS), sorted(forms))
        c.eq(f"{n}: 準備と口頭のフォームに、書き換えられる分数の欄がある", ["oral", "prep"], minutes_editable(page, d.att))
        fields = lambda kind, **kw: {**(forms.get(kind) or self.new(kind)), **kw}  # noqa: E731  画面のフォームの値で送る
        got = [self.send(d.prof, fields("read"))]
        self.same_for_student("読了の記録", student)
        got += [self.send(d.prof, fields("prep", minutes=str(prep1))), self.send(d.prof, fields("oral", minutes=str(oral)))]
        added = self.rows()[start:]
        c.eq(f"{n}: 画面のフォームのとおりに、読了と分数を記録できる",
             [[200] * 3, [["read", None], ["prep", prep1], ["oral", oral]]], [got, [[r["kind"], r["minutes"]] for r in added]])
        c.true(f"{n}: 読了と分数の記録者は、閲覧した教授", added and all([r["professor_id"]] == viewer for r in added), viewer)

        self.send(d.prof, self.new("read"))
        c.eq(f"{n}: 読了は1人1答案1行で、2回目では増えない", 1, sum(r["kind"] == "read" for r in self.rows()))
        rid = f"g6-reading-{uuid.uuid4().hex}"
        st, first = self.post(d.prof, self.new("prep", prep2, rid))
        page = self.page()[1]
        forms = reading_forms(page, d.att)
        c.eq(f"{n}: 分数は追記され、画面には最後に記録した値が出る", [200, 4, str(prep2), str(oral)],
             [st, len(self.rows()) - start, *self.minutes_in(page)])
        c.true(f"{n}: 読了を記録したあとは、読了のフォームが消える", "read" not in forms and forms, sorted(forms))

        kept = self.rows()
        st, again = self.post(d.prof, self.new("prep", prep2, rid))
        c.eq(f"{n}: 同じ要求の再送は、初回と同じ成功の応答になる", [[200, str(prep2), str(oral)]] * 2,
             [[200, *self.minutes_in(first)], [st, *self.minutes_in(again)]])
        c.eq(f"{n}: 同じ要求の再送で、行が増えない", kept, self.rows())
        st = self.send(d.prof, self.new("prep", prep1, rid))
        c.eq(f"{n}: 同じ要求 ID で分数が違えば 409 で、行が増えない", [409, kept], [st, self.rows()])
        bad = {f"{k}・{label}": self.send(d.prof, self.new(k, v)) for k in ("prep", "oral") for label, v in BAD_MINUTES.items()}
        bad["prep・欄なし"] = self.send(d.prof, self.new("prep"))
        bad["read・分数つき"] = self.send(d.prof, self.new("read", 5))
        bad["知らない kind"] = self.send(d.prof, self.new("other", 5))
        c.eq(f"{n}: 決まりに合わない分数と kind は 422", {}, {k: v for k, v in bad.items() if v != 422})
        c.eq(f"{n}: 422 の要求で、行が増えない", kept, self.rows())
        denied = [self.send(d.stu, self.new(k, None if k == "read" else 5)) for k in KINDS]
        c.eq(f"{n}: 学生の記録の要求は 403 で、行が増えない", [[403] * 3, kept], [denied, self.rows()])
        self.unchanged("読了と分数の記録", before)
        self.same_for_student("読了と分数の記録", student)
        self.hidden("確定の前")

    def after_final(self) -> None:
        """確定のあとも分数を記録でき、確定した点が変わらないこと。"""
        self.student_bodies()
        before, student, start = self.shot(), self.student_shot(), len(self.rows())
        last = self.values[3]
        st = self.send(self.d.prof, self.new("oral", last))
        self.c.eq(f"{self.d.name}: 確定のあとも分数を記録できる", ["FINAL", 200, [["oral", last]]],
                  [before["state"], st, [[r["kind"], r["minutes"]] for r in self.rows()[start:]]])
        self.unchanged("確定のあとの記録", before)
        self.same_for_student("確定のあとの記録", student)
        self.hidden("確定のあと")

    def unchanged(self, what: str, before: dict) -> None:
        now = self.shot()
        self.c.eq(f"{self.d.name}: {what}の前後で、状態・revision・点・M8・M9 の分類が変わらない", [],
                  [k for k in before if before[k] != now[k]])

    def same_for_student(self, what: str, before: dict) -> None:
        """記録したという事実だけの漏れ（真偽の印など）も見つけるため、学生向けの応答を前後で比べる。"""
        now = self.student_shot()
        self.c.eq(f"{self.d.name}: {what}の前後で、学生の画面と JSON が変わらない（除くのは隠し欄の要求 ID だけ）", [],
                  [p for p in before if before[p] != now[p]])

    def hidden(self, when: str) -> None:
        """学生の画面と JSON に、閲覧・読了・分数の記録が出ないこと。"""
        # first_viewed_at_utc というキーは、学生自身が変更を見た時刻にも使われるので、教授の閲覧は時刻の値で探す
        marks = [f"/ui/roster/{self.d.att}/reading", "professor_views", "professor_readings", "reading_id",
                 *(r["reading_id"] for r in self.rows())]
        for r in self.views():
            at = dt.datetime.fromisoformat(r["first_viewed_at_utc"].replace("Z", "+00:00"))
            at = at if at.tzinfo else at.replace(tzinfo=dt.timezone.utc)
            marks += [at.astimezone(z).strftime("%H:%M:%S") for z in (dt.timezone.utc, JST)]
        minutes = {r["minutes"] for r in self.rows()} & set(self.values)
        bodies = self.student_bodies()
        self.c.true(f"{self.d.name}: {when}、記録があり、学生の答案の画面と JSON を開ける",
                    minutes and self.views() and all(st < 500 for st, _ in bodies.values())
                    and all(bodies[p][0] == 200 for p in (f"/ui/attempts/{self.d.att}", f"/attempts/{self.d.att}")),
                    {p: st for p, (st, _) in bodies.items()})
        self.c.eq(f"{self.d.name}: {when}、学生の画面と JSON に閲覧・読了・分数の記録が出ない", [],
                  [p for p, (_, t) in bodies.items() if any(m in t for m in marks) or any(shows(t, v) for v in minutes)])
