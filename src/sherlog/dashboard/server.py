"""Local read-only dashboard (stdlib only). Binds to localhost; no data leaves the machine."""
from __future__ import annotations

import json
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from urllib.parse import parse_qs, urlparse

from ..calibration import calibrate
from ..chat import ChatUnavailable, answer, to_steps
from ..config import Config
from ..llm.registry import create_llm
from ..redact import default_redactor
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

    CHAT_PER_MINUTE = 20  # crude guard against a runaway page burning model credits

    def __init__(self, cfg: Config, db_path: str, llm=None):
        self.cfg, self.db_path, self._llm = cfg, db_path, llm
        self.redactor = default_redactor(cfg.extra_redact_patterns)
        self._chat_times: deque[float] = deque()

    def llm(self):
        if self._llm is None:
            self._llm = create_llm(self.cfg.llm)
        return self._llm

    def chat(self, inv_id: int, body) -> tuple[int, dict]:
        if not isinstance(body, dict) or not isinstance(body.get("question"), str):
            return 400, {"error": "expected JSON {question: string, history?: [...]}"}
        now = time.monotonic()
        while self._chat_times and now - self._chat_times[0] > 60:
            self._chat_times.popleft()
        if len(self._chat_times) >= self.CHAT_PER_MINUTE:
            return 429, {"error": "too many questions; wait a minute"}
        s = self.store()
        try:
            row = s.get(inv_id)
        finally:
            s.close()
        if row is None:
            return 404, {"error": "investigation not found"}
        try:
            self._chat_times.append(now)
            a = answer(self.llm(), row, body["question"], body.get("history"), self.cfg.chat, self.redactor)
        except ChatUnavailable as e:
            return 409, {"error": str(e)}
        except ValueError as e:
            return 400, {"error": str(e)}
        except Exception as e:  # missing API key, network, provider error: tell the UI, never crash the server
            return 503, {"error": f"model call failed: {str(e)[:200]}"}
        return 200, {"answer": a.text}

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
            transcript = json.loads(d.pop("transcript") or "[]")
            d["has_transcript"] = bool(transcript) or bool(d["diagnosis_json"])
            d["steps"] = to_steps(transcript)
            d["details"] = json.loads(d.pop("diagnosis_json") or "null")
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

        def _allowed(self) -> bool:
            """Block DNS-rebinding and cross-site requests: only our own host names, and only our own origin."""
            port = self.server.server_address[1]
            ok = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}", f"{self.server.server_address[0]}:{port}"}
            if self.headers.get("Host", "") not in ok:
                return False
            origin = self.headers.get("Origin")
            return origin is None or origin.removeprefix("http://") in ok

        def do_POST(self):  # noqa: N802
            u = urlparse(self.path)
            parts = u.path.strip("/").split("/")
            if not self._allowed():
                return self._json({"error": "forbidden"}, 403)
            if not (len(parts) == 4 and parts[:2] == ["api", "investigations"] and parts[2].isdigit() and parts[3] == "chat"):
                return self._json({"error": "not found"}, 404)
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                return self._json({"error": "content-type must be application/json"}, 415)
            try:
                n = int(self.headers.get("Content-Length", "0"))
                if n > 40_000:
                    return self._json({"error": "request too large"}, 413)
                body = json.loads(self.rfile.read(n) or b"null")
            except (ValueError, json.JSONDecodeError):
                return self._json({"error": "invalid JSON"}, 400)
            code, out = app.chat(int(parts[2]), body)
            self._json(out, code)

        def do_GET(self):  # noqa: N802
            u = urlparse(self.path)
            if not self._allowed():
                return self._json({"error": "forbidden"}, 403)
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


def serve(cfg: Config, db_path: str, host: str = "127.0.0.1", port: int = 8765, llm=None) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(App(cfg, db_path, llm)))
