"""Local read-only dashboard (stdlib only). Binds to localhost; no data leaves the machine."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from urllib.parse import parse_qs, urlparse

from ..calibration import calibrate
from ..config import Config
from ..store.db import Store
from ..store.stats import compute_stats

CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
STATIC = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8")}
LIST_COLUMNS = ("id", "created_at", "repo", "run_id", "job", "failure_type", "confidence", "risk", "outcome",
                "fixed", "pr_url", "pr_state", "verification", "seconds_to_diagnose", "flaky_rate", "root_cause", "summary")


def _row(r, columns=None) -> dict:
    keys = columns or r.keys()
    return {k: r[k] for k in keys}


class App:
    """Everything the handler needs; separated from HTTP so it can be tested directly."""

    def __init__(self, cfg: Config, db_path: str):
        self.cfg, self.db_path = cfg, db_path

    def store(self) -> Store:  # a connection per request: sqlite connections are not shared across threads
        return Store(self.db_path)

    def summary(self) -> dict:
        s = self.store()
        try:
            rows = s.all()
            return {"stats": compute_stats(s),
                    "calibration": calibrate(rows, self.cfg.fix.min_confidence, self.cfg.calibration.target_precision,
                                             self.cfg.calibration.min_samples)}
        finally:
            s.close()

    def investigations(self, limit: int = 100) -> list[dict]:
        s = self.store()
        try:
            return [_row(r, LIST_COLUMNS) for r in reversed(s.all())][:limit]
        finally:
            s.close()

    def investigation(self, inv_id: int) -> dict | None:
        s = self.store()
        try:
            r = s.get(inv_id)
            if r is None:
                return None
            d = _row(r)
            d["fix"] = json.loads(d.pop("fix_json") or "null")
            return d
        finally:
            s.close()


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "sherlog-dashboard"

        def log_message(self, *a):  # quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200) -> None:
            self._send(code, json.dumps(obj, default=str).encode(), "application/json")

        def do_GET(self):  # noqa: N802
            u = urlparse(self.path)
            if u.path in STATIC:
                name, ctype = STATIC[u.path]
                self._send(200, resources.files("sherlog.dashboard").joinpath("static", name).read_bytes(), ctype)
            elif u.path == "/api/summary":
                self._json(app.summary())
            elif u.path == "/api/investigations":
                q = parse_qs(u.query)
                self._json(app.investigations(min(int(q.get("limit", ["100"])[0]), 500)))
            elif u.path.startswith("/api/investigations/") and u.path.rsplit("/", 1)[-1].isdigit():
                d = app.investigation(int(u.path.rsplit("/", 1)[-1]))
                self._json(d, 200) if d else self._json({"error": "not found"}, 404)
            else:
                self._json({"error": "not found"}, 404)

    return Handler


def serve(cfg: Config, db_path: str, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(App(cfg, db_path)))
