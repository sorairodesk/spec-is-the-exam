"""worker 内ハーネス（子）。1 ケース = 1 プロセス。台本を実行し、観測値を結果パイプへ書く。

argv: <コードのディレクトリ> <結果パイプの fd>
stdin: 台本（n1.case/v1）の JSON。nonce も期待値も受け取らない。
"""
import dataclasses
import datetime
import json
import os
import re
import sys

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
REF_RE = re.compile(r"^\$([A-Za-z_]\w*)(?:\.(\w+))?$")
CONTRACT_MODULES = ("library_submission", "library_contract")


class Unresolved(Exception):
    pass


def conv(value, env):
    if isinstance(value, dict):
        if set(value) == {"$raw"}:
            return value["$raw"]
        return {k: conv(v, env) for k, v in value.items()}
    if isinstance(value, list):
        return [conv(v, env) for v in value]
    if isinstance(value, str):
        m = REF_RE.match(value)
        if m:
            name, attr = m.groups()
            if name not in env:
                raise Unresolved(name)
            v = env[name]
            return getattr(v, attr) if attr else v
        if DATE_RE.match(value):
            return datetime.date.fromisoformat(value)
    return value


def convert_args(mod, args, env):
    out = {}
    for key, val in args.items():
        if isinstance(val, dict) and set(val) == {"$raw"}:
            out[key] = val["$raw"]
        elif key == "copies" and isinstance(val, list):
            out[key] = [mod.CopySpec(**conv(v, env)) if isinstance(v, dict) else conv(v, env) for v in val]
        elif key == "initial_loans" and isinstance(val, list):
            out[key] = [mod.LoanRecord(**conv(v, env)) if isinstance(v, dict) else conv(v, env) for v in val]
        else:
            out[key] = conv(val, env)
    return out


def norm(v):
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, datetime.date):
        return v.isoformat()
    if isinstance(v, (tuple, list)):
        return [norm(x) for x in v]
    if dataclasses.is_dataclass(v) and not isinstance(v, type):
        d = {"type": type(v).__name__}
        for f in dataclasses.fields(v):
            d[f.name] = norm(getattr(v, f.name))
        return d
    return {"type": type(v).__name__}


def exc_name(e):
    cls = type(e)
    if cls.__module__ in CONTRACT_MODULES:
        return cls.__name__
    return "OtherException:" + cls.__name__


def main():
    code_dir, fd = sys.argv[1], int(sys.argv[2])
    script = json.loads(sys.stdin.read())
    sys.path.insert(0, code_dir)
    import library_submission as mod
    env = {}
    steps = []
    for i, step in enumerate(script["steps"]):
        try:
            fn = getattr(mod, step["call"])
            result = fn(**convert_args(mod, step["args"], env))
        except MemoryError:
            os._exit(97)
        except BaseException as e:  # 学生コードの例外はすべて観測値
            steps.append({"index": i, "kind": "raise", "value": None, "exception": exc_name(e)})
            continue
        if step.get("bind"):
            env[step["bind"]] = result
        if type(result).__name__ == "LibraryState":
            steps.append({"index": i, "kind": "state", "value": None, "exception": None})
        else:
            steps.append({"index": i, "kind": "return", "value": norm(result), "exception": None})
    with os.fdopen(fd, "wb") as out:
        out.write(json.dumps({"steps": steps}).encode())


if __name__ == "__main__":
    main()
