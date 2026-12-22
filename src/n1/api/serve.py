"""起動: python3 -m n1.api.serve --data ~/n1-data --port 8765

threading の WSGI サーバー（標準ライブラリ）。公開デモでは前段のプロキシで TLS を終端し、--secure-cookies を付ける。
"""

from __future__ import annotations

import argparse
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from n1.api.app import Config, make_app


class ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class QuietHandler(WSGIRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        import sys

        sys.stderr.write("%s - %s\n" % (self.address_string(), format % args))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="The Spec Is the Exam server")
    parser.add_argument("--data", required=True, help="データディレクトリ（例: ~/n1-data）")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--secure-cookies", action="store_true")
    args = parser.parse_args(argv)
    app = make_app(Config(data_dir=args.data, secure_cookies=args.secure_cookies))
    with make_server(args.host, args.port, app, server_class=ThreadingWSGIServer, handler_class=QuietHandler) as server:
        print(f"listening on http://{args.host}:{args.port}")
        server.serve_forever()


if __name__ == "__main__":
    main()
