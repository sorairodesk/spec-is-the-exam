"""採点の実行を別プロセスに分けるための、Unix ソケットの受け渡し。

web（HTTP を受けるプロセス）は制限付きで動かし、podman を直接は呼ばない。rootless podman を動かせる
別のプロセス（実行器）が、このモジュールの serve() でソケットを待ち受け、supervisor.run_cases を呼ぶ。

    # 実行器
    python3 -m n1.runner.remote --socket <データディレクトリ>/runner.sock
    # web 側：環境変数 N1_RUNNER_SOCKET にソケットのパスを置くと、PodmanRunner がここを経由する

受け渡すのは run_cases の引数（コード・台本・制限 ID・Run の識別子・契約・Image ID）だけで、
podman の引数・マウント・ネットワークは実行器の側で固定する（supervisor.podman_run_args）。
1 回の接続で 1 Run。要求も応答も「8 バイトの長さ（big endian）＋ JSON」。
"""
from __future__ import annotations

import argparse
import base64
import functools
import json
import os
import re
import socket
import struct
import sys
import threading
from typing import Any

from n1.contracts import CaseResult, RunResult, StepObservation

from . import limits as limits_mod
from . import supervisor

PROTOCOL = "n1.runner-remote/v1"
ENV_SOCKET = "N1_RUNNER_SOCKET"
MAX_REQUEST_BYTES = 64 * 1024 * 1024
MAX_RESPONSE_BYTES = 256 * 1024 * 1024
MAX_PARALLEL = 4
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_HDR = struct.Struct(">Q")


class RemoteError(Exception):
    """実行器との受け渡しの失敗（ソケット・形式）。"""


# ---------------------------------------------------------------- 枠と直列化

def _send(sock: socket.socket, obj: Any) -> None:
    data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    sock.sendall(_HDR.pack(len(data)) + data)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(min(n - len(buf), 1 << 20))
        if not chunk:
            raise RemoteError("接続が途中で切れた")
        buf += chunk
    return bytes(buf)


def _recv(sock: socket.socket, cap: int) -> Any:
    (n,) = _HDR.unpack(_recv_exact(sock, _HDR.size))
    if n > cap:
        raise RemoteError("大きすぎる（%d > %d バイト）" % (n, cap))
    try:
        return json.loads(_recv_exact(sock, n).decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise RemoteError("JSON ではない") from exc


def result_to_json(res: RunResult) -> dict:
    return {
        "run_id": res.run_id, "schema": res.schema, "status": res.status, "infra_reason": res.infra_reason,
        "image_digest": res.image_digest, "limits_id": res.limits_id,
        "started_at_utc": res.started_at_utc, "ended_at_utc": res.ended_at_utc,
        "supervisor_log_ref": res.supervisor_log_ref,
        "cases": [{
            "case_id": c.case_id, "request_nonce": c.request_nonce, "outcome": c.outcome,
            "steps": [[s.index, s.kind, s.value, s.exception] for s in c.steps],
            "stdout_ref": c.stdout_ref, "stderr_ref": c.stderr_ref, "wall_ms": c.wall_ms,
        } for c in res.cases],
    }


def result_from_json(o: Any) -> RunResult:
    try:
        cases = tuple(CaseResult(
            c["case_id"], c["request_nonce"], c["outcome"],
            tuple(StepObservation(i, k, v, e) for i, k, v, e in c["steps"]),
            c["stdout_ref"], c["stderr_ref"], int(c["wall_ms"])) for c in o["cases"])
        return RunResult(o["run_id"], o["schema"], o["status"], o["infra_reason"], o["image_digest"],
                         o["limits_id"], cases, o["started_at_utc"], o["ended_at_utc"], o["supervisor_log_ref"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RemoteError("応答の RunResult の形が違う") from exc


def _b64map(files: dict[str, bytes]) -> dict[str, str]:
    return {k: base64.b64encode(v).decode("ascii") for k, v in files.items()}


def _unb64map(o: Any) -> dict[str, bytes]:
    if not isinstance(o, dict):
        raise ValueError("code_files は dict")
    out = {}
    for k, v in o.items():
        if not isinstance(k, str) or not isinstance(v, str):
            raise ValueError("code_files はファイル名→base64")
        out[k] = base64.b64decode(v, validate=True)
    return out


# ---------------------------------------------------------------- web 側（クライアント）

def socket_path() -> str | None:
    return os.environ.get(ENV_SOCKET) or None


def run_cases(path: str, *, code_files: dict[str, bytes], case_scripts: list[dict], limits_id: str,
              run_meta: supervisor.RunMeta, contract: bytes, image: str,
              retry_timeouts: bool = True) -> RunResult:
    """supervisor.run_cases と同じ結果を、実行器のソケット越しに得る。

    引数の誤り（実行器の側の ValueError）は ValueError で返す。実行器に届かない・応答が壊れているときは
    status='infra_error' の RunResult を返す（contract_run は infra_error の Run として記録し、次で作り直す）。
    """
    req = {
        "protocol": PROTOCOL,
        "code_files": _b64map(code_files),
        "case_scripts": case_scripts,
        "limits_id": limits_id,
        "run_meta": {"run_id": run_meta.run_id, "exam_version_id": run_meta.exam_version_id,
                     "attempt_id": run_meta.attempt_id, "snapshot_id": run_meta.snapshot_id},
        "contract": base64.b64encode(contract).decode("ascii"),
        "image": image,
    }
    if not retry_timeouts:
        req["retry_timeouts"] = False
    lim = limits_mod.get(limits_id)
    started, _ = supervisor._now()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            # 実行器の待ち（同時実行の枠）と後始末の分を足す。時間切れのケースの再実行（2 回目の Run）も
            # 同じ要求の中で行うので、Run 2 回分の実時間を見込む
            s.settimeout(lim.run_wall_s * 4 + 180)
            s.connect(path)
            _send(s, req)
            resp = _recv(s, MAX_RESPONSE_BYTES)
    except (OSError, RemoteError) as exc:
        ended, _ = supervisor._now()
        return RunResult(run_meta.run_id, "n1.run/v1", "infra_error", "runner socket: %s" % exc, "",
                         limits_id, (), started, ended, "")
    if not isinstance(resp, dict) or resp.get("protocol") != PROTOCOL:
        ended, _ = supervisor._now()
        return RunResult(run_meta.run_id, "n1.run/v1", "infra_error", "runner socket: 応答の形式が違う", "",
                         limits_id, (), started, ended, "")
    if resp.get("error") == "ValueError":
        raise ValueError(str(resp.get("message", "")))
    if "error" in resp:
        ended, _ = supervisor._now()
        return RunResult(run_meta.run_id, "n1.run/v1", "infra_error",
                         "runner: %s: %s" % (resp.get("error"), str(resp.get("message", ""))[:300]), "",
                         limits_id, (), started, ended, "")
    try:
        res = result_from_json(resp.get("result"))
        if res.run_id != run_meta.run_id:
            raise RemoteError("応答の run_id が要求と違う")
    except RemoteError as exc:
        ended, _ = supervisor._now()
        return RunResult(run_meta.run_id, "n1.run/v1", "infra_error", "runner socket: %s" % exc, "",
                         limits_id, (), started, ended, "")
    return res


# ---------------------------------------------------------------- 実行器（サーバー）

def handle_request(req: Any, run=None) -> dict:
    """要求を検査して run_cases を呼び、応答の dict を返す。例外を外へ出さない。

    image は Image ID（64 桁の 16 進）だけを受け付ける。podman の引数は supervisor が固定する。
    """
    run = run or supervisor.run_cases
    try:
        if not isinstance(req, dict) or req.get("protocol") != PROTOCOL:
            raise ValueError("protocol が違う")
        image = req.get("image")
        if not isinstance(image, str) or not _HEX64.match(image):
            raise ValueError("image は Image ID（64 桁の 16 進）")
        meta = req.get("run_meta")
        if not isinstance(meta, dict):
            raise ValueError("run_meta がない")
        scripts = req.get("case_scripts")
        if not isinstance(scripts, list):
            raise ValueError("case_scripts は list")
        limits_id = req.get("limits_id")
        if not isinstance(limits_id, str):
            raise ValueError("limits_id は文字列")
        contract = req.get("contract")
        if not isinstance(contract, str):
            raise ValueError("contract がない")
        extra = {}
        if "retry_timeouts" in req:
            if not isinstance(req["retry_timeouts"], bool):
                raise ValueError("retry_timeouts は真偽値")
            if not req["retry_timeouts"]:
                extra["retry_timeouts"] = False
        res = run(code_files=_unb64map(req.get("code_files")), case_scripts=scripts, limits_id=limits_id,
                  run_meta=supervisor.RunMeta(meta.get("run_id"), meta.get("exam_version_id"),
                                              meta.get("attempt_id"), meta.get("snapshot_id")),
                  contract=base64.b64decode(contract, validate=True), image=image, **extra)
        return {"protocol": PROTOCOL, "result": result_to_json(res)}
    except (ValueError, KeyError) as exc:  # binascii.Error は ValueError の子
        return {"protocol": PROTOCOL, "error": "ValueError", "message": str(exc)[:500]}
    except Exception as exc:  # noqa: BLE001 実行器は落ちない
        return {"protocol": PROTOCOL, "error": type(exc).__name__, "message": str(exc)[:500]}


def _serve_conn(conn: socket.socket, slots: threading.Semaphore, run) -> None:
    with conn:
        try:
            conn.settimeout(60)
            req = _recv(conn, MAX_REQUEST_BYTES)
        except (OSError, RemoteError) as exc:
            try:
                _send(conn, {"protocol": PROTOCOL, "error": "RemoteError", "message": str(exc)})
            except OSError:
                pass
            return
        with slots:
            resp = handle_request(req, run)
        try:
            conn.settimeout(60)
            _send(conn, resp)
        except OSError:
            pass


def serve(path: str, *, max_parallel: int = MAX_PARALLEL, run=None, ready: threading.Event | None = None,
          stop: threading.Event | None = None, data_dir: str | None = None) -> None:
    """path に Unix ソケットを作って待ち受ける。ソケットは所有者だけが使える（0600）。

    監督記録の置き場所は実行器の側で決める（web からは受け取らない）。data_dir（--data）を渡すと
    その下の runs/ に置く。環境変数 N1_DATA_DIR があればそちらが優先（supervisor.resolve_data_dir）。
    """
    if run is None and data_dir is not None:
        run = functools.partial(supervisor.run_cases, data_dir=data_dir)
    if os.path.lexists(path):
        os.unlink(path)
    slots = threading.Semaphore(max_parallel)
    old = os.umask(0o177)
    try:
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(path)
    finally:
        os.umask(old)
    with srv:
        srv.listen(16)
        srv.settimeout(0.5)
        if ready is not None:
            ready.set()
        while stop is None or not stop.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            threading.Thread(target=_serve_conn, args=(conn, slots, run), daemon=True).start()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="契約 Run の実行器（Unix ソケットで web から受ける）")
    ap.add_argument("--socket", required=True)
    ap.add_argument("--max-parallel", type=int, default=MAX_PARALLEL)
    ap.add_argument("--data", default=None,
                    help="監督記録を置くデータディレクトリ（runs/ を作る）。環境変数 N1_DATA_DIR があればそちらが優先")
    a = ap.parse_args(argv)
    print("n1 runner: listening on %s" % a.socket, file=sys.stderr, flush=True)
    serve(a.socket, max_parallel=a.max_parallel, data_dir=a.data)
    return 0


if __name__ == "__main__":
    sys.exit(main())
