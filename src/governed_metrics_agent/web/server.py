"""Local web server: standard library only, bound to 127.0.0.1.

    python -m governed_metrics_agent.web [--port 8765]

Routes
  GET  /                 the page
  GET  /static/...       its stylesheet and script
  GET  /api/status       model line, metrics, years
  POST /api/ask          {"question": "..."} or {"request": {...}}
  POST /api/flags        {"check": "...", "request": {...}}  (order ids, max 1000)

Read-only. There is no sign-in, because it only listens on this machine.
Requests whose Host header is not localhost are refused (DNS-rebinding guard),
and POSTs must be application/json, which a web page on another site cannot
send without a preflight this server never answers.
"""

from __future__ import annotations

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from governed_metrics_agent.ask import LazyRouter, _default_db
from governed_metrics_agent.costs.logger import CostLogger
from governed_metrics_agent.metrics.loader import REPO_ROOT, CatalogError, default_catalog_path, load_catalog
from governed_metrics_agent.web.app import App

HOST = "127.0.0.1"  # not configurable on purpose
DEFAULT_PORT = 8765
MAX_BODY = 16 * 1024
STATIC = Path(__file__).resolve().parent / "static"
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/static/app.css": ("app.css", "text/css; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
CSP = "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"


def make_handler(app: App) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "GovernedMetricsWeb"
        sys_version = ""

        # ---- helpers ---------------------------------------------------
        def log_message(self, fmt: str, *args: Any) -> None:  # method, path, status only
            sys.stderr.write(f"[web] {self.command} {self.path.split('?')[0]} -> {args[1] if len(args) > 1 else ''}\n")

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj: Any) -> None:
            self._send(code, json.dumps(obj, default=str).encode(), "application/json; charset=utf-8")

        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
            return host in ("127.0.0.1", "localhost")

        # ---- routes ----------------------------------------------------
        def do_GET(self) -> None:  # noqa: N802
            if not self._host_ok():
                return self._json(403, {"error": "forbidden host"})
            path = self.path.split("?")[0]
            if path in FILES:
                name, ctype = FILES[path]
                return self._send(200, (STATIC / name).read_bytes(), ctype)
            if path == "/api/status":
                return self._json(200, app.status())
            if path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._host_ok():
                return self._json(403, {"error": "forbidden host"})
            path = self.path.split("?")[0]
            if path not in ("/api/ask", "/api/flags"):
                return self._json(404, {"error": "not found"})
            if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
                return self._json(415, {"error": "send application/json"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY:
                return self._json(413, {"error": "request too large"})
            try:
                payload = json.loads(self.rfile.read(length) or b"null")
            except (json.JSONDecodeError, UnicodeDecodeError):
                return self._json(400, {"error": "body is not valid JSON"})
            try:
                out = app.ask(payload) if path == "/api/ask" else app.flags(payload)
            except Exception as exc:  # noqa: BLE001 - report the type only, never internals
                return self._json(500, {"error": f"unexpected {type(exc).__name__}"})
            self._json(200, out)

    return Handler


def create_server(app: App, port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    """Bind 127.0.0.1 only. Port 0 picks a free port (used by tests)."""
    server = ThreadingHTTPServer((HOST, port), make_handler(app))
    server.daemon_threads = True
    return server


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m governed_metrics_agent.web", description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"port on {HOST} (default {DEFAULT_PORT})")
    ap.add_argument("--metrics", type=Path, help="catalog YAML (default: metrics/metrics.yaml, else the example)")
    ap.add_argument("--db", type=Path, help="DuckDB file (default: $OLIST_DB, or data/olist.duckdb built from data/olist/*.parquet on first use)")
    ap.add_argument("--models-config", type=Path, help="role config (default: config/models.yaml or $MODELS_CONFIG)")
    ap.add_argument("--log", type=Path, default=REPO_ROOT / "logs" / "calls.jsonl", help="JSONL cost log")
    args = ap.parse_args(argv)

    try:
        catalog = load_catalog(args.metrics or default_catalog_path())
    except CatalogError as exc:
        print(f"catalog error: {exc}", file=sys.stderr)
        return 2
    db = args.db or _default_db()
    app = App(
        catalog,
        db,
        LazyRouter(args.models_config),
        logger=CostLogger(args.log),
        models_config=args.models_config,
    )
    try:
        server = create_server(app, args.port)
    except OSError as exc:
        print(f"could not listen on {HOST}:{args.port}: {exc.strerror or exc}", file=sys.stderr)
        return 2
    status = app.status()["model"]
    print(f"[catalog: {catalog.source}{' (EXAMPLE)' if catalog.is_example else ''}]")
    print(status["label"])
    print(f"Open http://{HOST}:{server.server_address[1]}/   (Ctrl-C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
