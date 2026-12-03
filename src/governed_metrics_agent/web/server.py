"""Local web server: standard library only.

Default (local):
    python -m governed_metrics_agent.web [--port 8765]

    Listens on 127.0.0.1. Requests whose Host header is not localhost are
    refused (DNS-rebinding guard). POSTs must be application/json.

Public mode (opt-in, for a hosted read-only demo):
    GMA_PUBLIC=1  binds 0.0.0.0 and uses $PORT if --port is omitted.
    Allowed Host headers come from GMA_ALLOWED_HOSTS (comma-separated), or
    from RENDER_EXTERNAL_HOSTNAME if that is unset. Free-text questions use
    Groq (GROQ_API_KEY) when a key is set, otherwise the offline message.
    Model calls are capped in memory (global daily, per-IP per minute and
    per day). A leftover paid-provider key is not used unless that provider
    is the one in the public models config.

Routes
  GET  /                 the page
  GET  /healthz          liveness, no database
  GET  /static/...       its stylesheet and script
  GET  /api/status       model line, metrics, years
  POST /api/ask          {"question": "..."} or {"request": {...}}
  POST /api/flags        {"check": "...", "request": {...}}  (order ids, max 1000)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping

from governed_metrics_agent.ask import LazyRouter, _default_db
from governed_metrics_agent.costs.logger import CostLogger
from governed_metrics_agent.metrics.loader import REPO_ROOT, CatalogError, default_catalog_path, load_catalog
from governed_metrics_agent.web.app import App, DisabledRouter, model_status, public_models_path
from governed_metrics_agent.web.caps import DemoCaps

HOST = "127.0.0.1"  # local default; not a CLI option. Public mode binds 0.0.0.0.
PUBLIC_BIND = "0.0.0.0"
DEFAULT_PORT = 8765
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost"})
MAX_BODY = 16 * 1024
POST_RATE_LIMIT = 30
POST_RATE_WINDOW_S = 60.0
STATIC = Path(__file__).resolve().parent / "static"
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/static/app.css": ("app.css", "text/css; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
CSP = "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"


class ConfigError(ValueError):
    """Public mode was requested but is not safely configured."""


def env_flag(name: str, environ: Mapping[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    return (env.get(name) or "").strip().lower() in {"1", "true", "yes", "on"}


def clean_host(value: str) -> str:
    """Hostname from a Host header or an allowlist entry (lowercase, no port)."""
    host = (value or "").strip().lower()
    if "://" in host:
        host = host.split("://", 1)[1]
    host = host.split("/", 1)[0].strip()
    if host.startswith("["):
        end = host.find("]")
        return host[1:end] if end > 0 else host.strip("[]")
    # IPv4 or name, optionally with a port. IPv6 without brackets is left as-is.
    if host.count(":") == 1:
        host = host.rsplit(":", 1)[0]
    return host.strip("[]")


def parse_allowed_hosts(public: bool, environ: Mapping[str, str] | None = None) -> frozenset[str]:
    """Local mode: localhost only. Public mode: GMA_ALLOWED_HOSTS, else RENDER_EXTERNAL_HOSTNAME."""
    if not public:
        return LOCAL_HOSTS
    env = os.environ if environ is None else environ
    raw = (env.get("GMA_ALLOWED_HOSTS") or "").strip()
    if raw:
        return frozenset(h for h in (clean_host(part) for part in raw.split(",")) if h)
    external = clean_host(env.get("RENDER_EXTERNAL_HOSTNAME") or "")
    return frozenset({external}) if external else frozenset()


def resolve_listen(public: bool, port: int | None, environ: Mapping[str, str] | None = None) -> tuple[str, int, frozenset[str], int]:
    """Return (bind address, port, allowed hosts, POST rate limit).

    Local behaviour is unchanged: 127.0.0.1, port 8765, localhost Host only, no rate limit.
    Public mode binds 0.0.0.0, reads PORT when no explicit port is given, and rate-limits POSTs.
    """
    env = os.environ if environ is None else environ
    hosts = parse_allowed_hosts(public, env)
    if public and not hosts:
        raise ConfigError(
            "public mode needs GMA_ALLOWED_HOSTS (comma-separated hostnames) "
            "or RENDER_EXTERNAL_HOSTNAME"
        )
    bind = PUBLIC_BIND if public else HOST
    if port is not None:
        listen_port = port
    elif public and (env.get("PORT") or "").strip():
        try:
            listen_port = int(env["PORT"])
        except ValueError as exc:
            raise ConfigError(f"PORT is not a number: {env['PORT']!r}") from exc
    else:
        listen_port = DEFAULT_PORT
    # POST body rate-limiting is not applied globally: only model calls are
    # capped (see DemoCaps). Deterministic paths must stay uncounted.
    return bind, listen_port, hosts, 0


class RateLimiter:
    """Sliding-window counter, in memory, one queue per key (usually a client IP)."""

    def __init__(self, limit: int = POST_RATE_LIMIT, window_s: float = POST_RATE_WINDOW_S) -> None:
        self.limit = limit
        self.window_s = window_s
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        if self.limit <= 0:
            return True
        now = time.monotonic()
        cutoff = now - self.window_s
        with self._lock:
            q = self._hits[key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            if not q:
                self._hits.pop(key, None)
            return True


def client_ip(handler: BaseHTTPRequestHandler) -> str:
    forwarded = (handler.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    return forwarded or handler.client_address[0]


@dataclass
class ServerOptions:
    host: str = HOST
    allowed_hosts: frozenset[str] = field(default_factory=lambda: LOCAL_HOSTS)
    rate_limit: int = 0


def make_handler(app: App, options: ServerOptions | None = None) -> type[BaseHTTPRequestHandler]:
    opts = options or ServerOptions()
    limiter = RateLimiter(opts.rate_limit) if opts.rate_limit > 0 else None

    class Handler(BaseHTTPRequestHandler):
        server_version = "GovernedMetricsWeb"
        sys_version = ""

        def log_message(self, fmt: str, *args: Any) -> None:  # method, path, status only
            sys.stderr.write(f"[web] {self.command} {self.path.split('?')[0]} -> {args[1] if len(args) > 1 else ''}\n")

        def _send(self, code: int, body: bytes, ctype: str, extra: list[tuple[str, str]] | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
            for k, v in extra or []:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj: Any, extra: list[tuple[str, str]] | None = None) -> None:
            self._send(code, json.dumps(obj, default=str).encode(), "application/json; charset=utf-8", extra)

        def _host_ok(self) -> bool:
            return clean_host(self.headers.get("Host") or "") in opts.allowed_hosts

        def do_GET(self) -> None:  # noqa: N802
            if not self._host_ok():
                return self._json(403, {"error": "forbidden host"})
            path = self.path.split("?")[0]
            if path == "/healthz":
                return self._json(200, {"ok": True})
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
            if limiter is not None and not limiter.allow(client_ip(self)):
                return self._json(
                    429,
                    {"error": "rate limit: try again in a minute"},
                    extra=[("Retry-After", "60")],
                )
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
                if path == "/api/ask":
                    out = app.ask(payload, client_ip=client_ip(self))
                else:
                    out = app.flags(payload)
            except Exception as exc:  # noqa: BLE001 - report the type only, never internals
                return self._json(500, {"error": f"unexpected {type(exc).__name__}"})
            self._json(200, out)

    return Handler


def create_server(
    app: App,
    port: int = DEFAULT_PORT,
    *,
    host: str = HOST,
    allowed_hosts: frozenset[str] | None = None,
    rate_limit: int = 0,
) -> ThreadingHTTPServer:
    """Bind `host` (127.0.0.1 by default). Port 0 picks a free port (used by tests)."""
    options = ServerOptions(
        host=host,
        allowed_hosts=LOCAL_HOSTS if allowed_hosts is None else allowed_hosts,
        rate_limit=rate_limit,
    )
    server = ThreadingHTTPServer((host, port), make_handler(app, options))
    server.daemon_threads = True
    return server


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m governed_metrics_agent.web", description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", type=int, default=None, help=f"port (default {DEFAULT_PORT}; in public mode, $PORT)")
    ap.add_argument("--metrics", type=Path, help="catalog YAML (default: metrics/metrics.yaml, else the example)")
    ap.add_argument("--db", type=Path, help="DuckDB file (default: $OLIST_DB, or data/olist.duckdb built from data/olist/*.parquet on first use)")
    ap.add_argument("--models-config", type=Path, help="role config (default: config/models.yaml or $MODELS_CONFIG)")
    ap.add_argument("--log", type=Path, default=REPO_ROOT / "logs" / "calls.jsonl", help="JSONL cost log")
    args = ap.parse_args(argv)

    public = env_flag("GMA_PUBLIC")
    try:
        bind, port, hosts, limit = resolve_listen(public, args.port)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2

    try:
        catalog = load_catalog(args.metrics or default_catalog_path())
    except CatalogError as exc:
        print(f"catalog error: {exc}", file=sys.stderr)
        return 2
    db = args.db or _default_db()
    models_config = public_models_path(args.models_config) if public else args.models_config
    live = public and model_status(models_config, public=True).live
    app = App(
        catalog,
        db,
        LazyRouter(models_config) if (not public or live) else DisabledRouter(),
        logger=CostLogger(args.log) if (not public or live) else None,
        models_config=models_config,
        public=public,
        caps=DemoCaps.from_env() if public else None,
    )
    try:
        server = create_server(app, port, host=bind, allowed_hosts=hosts, rate_limit=limit)
    except OSError as exc:
        print(f"could not listen on {bind}:{port}: {exc.strerror or exc}", file=sys.stderr)
        return 2
    status = app.status()["model"]
    print(f"[catalog: {catalog.source}{' (EXAMPLE)' if catalog.is_example else ''}]")
    print(status["label"] + ("  [public demo, offline]" if public else ""))
    print(f"Open http://{bind}:{server.server_address[1]}/   (Ctrl-C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
