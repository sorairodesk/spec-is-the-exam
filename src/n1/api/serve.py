"""起動: python3 -m n1.api.serve --data ~/n1-data --port 8765

threading の WSGI サーバー（標準ライブラリ）。公開デモでは前段のプロキシで TLS を終端し、--secure-cookies を付ける。
"""

from __future__ import annotations

import argparse
import os
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from n1.api.app import Config, make_app
from n1.api.auth_google import load_google_config
from n1.api.demo import DEMO_CARDS, DEMO_SELECTED_CARD
from n1.contracts import RUNNER_MODES


class ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class QuietHandler(WSGIRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        import sys

        sys.stderr.write("%s - %s\n" % (self.address_string(), format % args))


def parse_args(argv: list[str] | None = None) -> tuple[argparse.Namespace, Config]:
    parser = argparse.ArgumentParser(description="The Spec Is the Exam server")
    parser.add_argument("--data", required=True, help="データディレクトリ（例: ~/n1-data）")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--secure-cookies", action="store_true")
    parser.add_argument("--materials-repo", default=None, help="デモの教材を読む git リポジトリ（既定: n1 パッケージのあるリポジトリ）")
    parser.add_argument("--materials-commit", default=None, help="教材の固定 commit（既定: デモのカードごとの固定 commit）")
    parser.add_argument("--demo-card", choices=DEMO_CARDS, default=DEMO_SELECTED_CARD,
                        help="合成デモの授業で選ぶ変更カード（既定: %(default)s）")
    parser.add_argument("--no-demo", action="store_true", help="合成デモ（/demo/login・/demo/switch）を無効にする")
    # 本番の既定は podman。Config の既定（fake）とは逆なので、ここで明示する（interfaces §9.6）
    parser.add_argument("--runner", choices=RUNNER_MODES, default="podman", help="契約 Run の実行方式（既定: podman）")
    args = parser.parse_args(argv)
    config = Config(
        data_dir=args.data,
        secure_cookies=args.secure_cookies,
        demo_enabled=not args.no_demo,
        demo_materials_repo=args.materials_repo,
        demo_materials_commit=args.materials_commit,
        demo_card=args.demo_card,
        runner_mode=args.runner,
        claim_checks=os.environ.get("N1_CLAIM_CHECKS") or "replay",  # off｜replay。live は ValueError
        google=load_google_config(),  # 環境変数がなければ None（デモログインだけ）
    )
    return args, config


def main(argv: list[str] | None = None) -> None:
    args, config = parse_args(argv)
    app = make_app(config)  # 教材を読めなければ DemoMaterialsError で止まる
    with make_server(args.host, args.port, app, server_class=ThreadingWSGIServer, handler_class=QuietHandler) as server:
        print(f"listening on http://{args.host}:{args.port}")
        server.serve_forever()


if __name__ == "__main__":
    main()
