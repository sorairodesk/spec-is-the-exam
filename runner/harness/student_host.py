"""学生プロセス（1 ケース = 1 プロセス）。学生モジュールを import するのはこのプロセスだけ。

ケースの進行（台本の解釈・"$X" の解決・観測値の組み立て）はここに置かない。ハーネス親（main.py、
container の PID 1）が 1 手順ずつ「呼び出し名と符号化した引数」を送り、ここは呼んだ結果を
「JSON にした戻り値」か「例外のクラス名」だけで返す。学生のオブジェクトは境界を越えない。
状態などの束縛はこのプロセスの中に番号（handle）で置き、親は番号だけを持つ。

argv : <要求パイプの fd> <応答パイプの fd>
要求 : 1 行 1 JSON。{"t": トークン, "op": "load", "files": {名前: base64}} の後に
       {"t": トークン, "op": "call", "fn": 名前, "args": {名前: 符号化した値}, "bind": 番号か null}、
       最後に {"t": トークン, "op": "end"}
応答 : 1 行 1 JSON。必ず要求と同じ "t" を付ける。
       {"t", "ready": true} / {"t", "import_error": 名前} / {"t", "end": true} /
       {"t", "kind": "state"|"return"|"raise", "value", "exception"} / {"t", "fatal": "memory"}

提出コードはファイルに置かず、受け取ったバイト列からメモリ上で import する。学生コードが
提出ファイルを書き換えて後続のケースに影響させる経路をなくすため（P0-3）。
"""
import base64
import dataclasses
import datetime
import importlib.abc
import importlib.util
import json
import os
import sys

CONTRACT = "library_contract"
SUBMISSION = "library_submission"


class _MemoryFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """受け取ったソースだけを最上位モジュールとして提供する。"""

    def __init__(self, sources):
        self.sources = sources

    def find_spec(self, fullname, path=None, target=None):
        if path is None and fullname in self.sources:
            return importlib.util.spec_from_loader(fullname, self, origin="<submission>/%s.py" % fullname)
        return None

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        name = module.__name__
        module.__file__ = "<submission>/%s.py" % name
        code = compile(self.sources[name], module.__file__, "exec", dont_inherit=True)
        exec(code, module.__dict__)


class _Out:
    def __init__(self, fd):
        self.fd = fd

    def send(self, obj):
        data = (json.dumps(obj, ensure_ascii=True, allow_nan=False) + "\n").encode()
        view = memoryview(data)
        while view:
            n = os.write(self.fd, view)
            view = view[n:]


def _contract():
    return sys.modules.get(CONTRACT)


def _contract_exceptions(lc):
    out = {}
    if lc is None:
        return out
    for name, obj in list(vars(lc).items()):
        if isinstance(obj, type) and issubclass(obj, BaseException) and obj.__module__ == lc.__name__:
            out[name] = obj
    return out


def exc_name(e, contract_exc):
    """契約の例外そのもの（同一クラス）なら名前、それ以外は OtherException:<名前>（interfaces §4）。"""
    cls = type(e)
    if contract_exc.get(cls.__name__) is cls:
        return cls.__name__
    return "OtherException:" + cls.__name__


def _type_for(name, mod):
    lc = _contract()
    if lc is not None and isinstance(getattr(lc, name, None), type):
        return getattr(lc, name)
    return getattr(mod, name)


def decode(v, handles, mod):
    tag = v[0]
    if tag == "v":
        return v[1]
    if tag == "date":
        return datetime.date.fromisoformat(v[1])
    if tag == "list":
        return [decode(x, handles, mod) for x in v[1]]
    if tag == "dict":
        return {k: decode(x, handles, mod) for k, x in v[1].items()}
    if tag == "ref":
        obj = handles[v[1]]
        return getattr(obj, v[2]) if v[2] else obj
    if tag == "new":
        cls = _type_for(v[1], mod)
        return cls(**{k: decode(x, handles, mod) for k, x in v[2].items()})
    raise ValueError("unknown tag")


def norm(v, depth=0):
    if depth > 50:
        return {"type": "too_deep"}
    if v is None or type(v) in (bool, int, str):
        return v
    if type(v) is datetime.date:
        return v.isoformat()
    if type(v) in (tuple, list):
        return [norm(x, depth + 1) for x in v]
    if dataclasses.is_dataclass(v) and not isinstance(v, type):
        d = {"type": type(v).__name__}
        for f in dataclasses.fields(v):
            d[f.name] = norm(getattr(v, f.name), depth + 1)
        return d
    return {"type": type(v).__name__}


def is_state(result, fn_name):
    lc = _contract()
    base = getattr(lc, "LibraryState", None) if lc is not None else None
    if isinstance(base, type) and isinstance(result, base):
        return True
    if type(result).__name__ == "LibraryState":
        return True
    # init_library の不透明な戻り値（契約の基底を継承しなくてよい。L0 の library_contract.py）
    if fn_name == "init_library" and not (result is None or isinstance(result, (bool, int, str, float, list,
                                                                                   tuple, dict, datetime.date))
                                          or dataclasses.is_dataclass(result)):
        return True
    return False


def main():
    req_fd, resp_fd = int(sys.argv[1]), int(sys.argv[2])
    req = os.fdopen(req_fd, "rb")
    out = _Out(resp_fd)

    def readline():
        line = req.readline()
        if not line.endswith(b"\n"):
            return None
        return json.loads(line.decode())

    first = readline()
    if first is None or first.get("op") != "load":
        os._exit(3)
    sources = {name[:-3]: base64.b64decode(b64) for name, b64 in first["files"].items()}
    sys.meta_path.insert(0, _MemoryFinder(sources))
    contract_exc = {}
    try:
        if CONTRACT in sources:
            contract_exc = _contract_exceptions(importlib.import_module(CONTRACT))
        mod = importlib.import_module(SUBMISSION)
    except MemoryError:
        out.send({"t": first["t"], "fatal": "memory"})
        os._exit(97)
    except BaseException as e:  # 学生モジュールの import 失敗も観測値
        out.send({"t": first["t"], "import_error": exc_name(e, contract_exc)})
        os._exit(0)
    out.send({"t": first["t"], "ready": True})

    handles = {}
    while True:
        frame = readline()
        if frame is None:
            os._exit(0)
        tok = frame["t"]
        if frame.get("op") == "end":
            out.send({"t": tok, "end": True})
            os._exit(0)
        fn_name = frame["fn"]
        try:
            fn = getattr(mod, fn_name)
            result = fn(**{k: decode(v, handles, mod) for k, v in frame["args"].items()})
            if frame.get("bind") is not None:
                handles[frame["bind"]] = result
            if is_state(result, fn_name):
                reply = {"t": tok, "kind": "state", "value": None, "exception": None}
            else:
                try:
                    value = norm(result)
                except MemoryError:
                    raise
                except BaseException as e:
                    value = {"type": "unobservable:" + type(e).__name__}
                reply = {"t": tok, "kind": "return", "value": value, "exception": None}
        except MemoryError:
            out.send({"t": tok, "fatal": "memory"})
            os._exit(97)
        except BaseException as e:  # 学生コードの例外はすべて観測値
            reply = {"t": tok, "kind": "raise", "value": None, "exception": exc_name(e, contract_exc)}
        try:
            out.send(reply)
        except (ValueError, RecursionError) as e:  # 桁数の多すぎる int など、JSON にできない値
            out.send({"t": tok, "kind": "return", "value": {"type": "unobservable:" + type(e).__name__},
                      "exception": None})


if __name__ == "__main__":
    main()
