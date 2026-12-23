"""Local web server: the same application service as the command line, as JSON over HTTP.

It can start paid runs, so it answers only its own page: it listens on the loopback address, checks the
Host header (against DNS rebinding) and, for every change, the Origin header and the JSON content type
(against requests forged by other sites). It never sends provider keys, case ids or labels: every answer
comes from app.App, which passes it through an allowlist of fields.
"""

from __future__ import annotations

import json
import re
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ..app import App

STATIC = Path(__file__).resolve().parent / "static"
FILES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css")}
MAX_BODY = 1_000_000
ID = r"([A-Za-z0-9-]{1,60})"


class Handler(BaseHTTPRequestHandler):
    app: App
    server_version = "ReviewBench"
    sys_version = ""

    GET = [
        (r"/api/catalogue", lambda a: a.catalogue()),
        (r"/api/runs", lambda a: a.runs()),
        (rf"/api/runs/{ID}", lambda a, r: a.run_view(r)),
        (rf"/api/runs/{ID}/candidates", lambda a, r: a.candidates(r)),
        (rf"/api/reports/{ID}", lambda a, r: a.report(r)),
    ]
    POST = [
        (r"/api/plan", lambda a, b: a.plan(web_order(b))),
        (rf"/api/runs/{ID}/approve", lambda a, b, r: a.approve(r, b.get("send_code_out") is True)),
        (rf"/api/runs/{ID}/start", lambda a, b, r: a.start(r, b.get("resume") is True)),
        (rf"/api/runs/{ID}/compare", lambda a, b, r: a.compare(r, b.get("with", []))),
        (rf"/api/runs/{ID}/plan-missing", lambda a, b, r: a.plan_missing(r, str(b.get("configuration")))),
    ]

    def _host_ok(self) -> bool:
        port = self.server.server_address[1]
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                                                    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, value) -> None:
        self._send(status, json.dumps(value).encode(), "application/json")

    def _call(self, routes, *args) -> None:
        path = self.path.split("?", 1)[0]
        for pattern, action in routes:
            m = re.fullmatch(pattern, path)
            if m:
                try:
                    return self._json(200, action(self.app, *args, *m.groups()))
                except ValueError as exc:
                    return self._json(400, {"error": str(exc)})
                except Exception:
                    traceback.print_exc(file=sys.stderr)
                    return self._json(500, {"error": "Something went wrong. The details are in the server log."})
        self._json(404, {"error": "not found"})

    def do_GET(self) -> None:
        if not self._host_ok():
            return self._json(403, {"error": "wrong host"})
        if self.path in FILES:
            name, ctype = FILES[self.path]
            return self._send(200, (STATIC / name).read_bytes(), ctype)
        self._call(self.GET)

    def do_POST(self) -> None:
        if not self._host_ok() or self.headers.get("Origin") != f"http://{self.headers.get('Host')}":
            return self._json(403, {"error": "this request did not come from the Review Bench page"})
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            return self._json(415, {"error": "JSON only"})
        try:
            size = int(self.headers.get("Content-Length", 0))
        except ValueError:
            size = -1
        if not 0 <= size <= MAX_BODY:
            return self._json(413, {"error": "the request is too large"})
        try:
            body = json.loads(self.rfile.read(size) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self._json(400, {"error": "not a JSON object"})
        self._call(self.POST, body)

    def log_message(self, fmt, *args) -> None:
        pass


ORDER_FIELDS = {"reviewer", "commit", "months", "mode", "combinations", "baseline", "budget_usd", "simulate"}
REVIEWER_FIELDS = {"id", "kind", "prompt", "builtin", "endpoint", "key_env", "price_per_case_usd"}


def web_order(body: dict) -> dict:
    """Only known fields; in particular no file paths from the browser."""
    order = {k: v for k, v in body.items() if k in ORDER_FIELDS and v not in (None, "")}
    if isinstance(order.get("reviewer"), dict):
        order["reviewer"] = {k: v for k, v in order["reviewer"].items() if k in REVIEWER_FIELDS and v not in (None, "")}
    if not isinstance(order.get("commit", ""), str) or not isinstance(order.get("baseline", ""), str):
        raise ValueError("the commit and the baseline must be text")
    return order


def make_server(root: Path, repo: Path, port: int = 0) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"app": App(root, repo, user="web")})
    return ThreadingHTTPServer(("127.0.0.1", port), handler)


def serve(root: Path, repo: Path, port: int) -> None:
    server = make_server(root, repo, port)
    print(f"Review Bench is at http://127.0.0.1:{server.server_address[1]}  (Ctrl+C stops it)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped. An unfinished run can be resumed.")
