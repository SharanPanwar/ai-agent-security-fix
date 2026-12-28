"""The Approval Desk web server. Standard library only: nothing to install.

Public (a website visitor):
    GET /    GET /static/app.css    GET /static/app.js    POST /api/submit
Reviewer only (the key printed at start-up, sent as the X-Desk-Key header):
    GET /api/state  /api/audit  /api/insights  /api/capabilities  /api/policy  /api/arena/scenarios
    POST /api/approve  /api/reject  /api/arena/run  /api/policy/simulate
Governance reviewer only (a SEPARATE key, sent as the X-Governance-Key header):
    POST /api/policy/activate

Every error is JSON: {"error": "...", "code": "..."}. No stack trace is ever sent.
"""

import hmac
import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from governance import capabilities

from .core import Desk, DeskError

STATIC = Path(__file__).parent / "static"
PAGES = {"/": ("index.html", "text/html; charset=utf-8"),
         "/static/app.css": ("app.css", "text/css; charset=utf-8"),
         "/static/app.js": ("app.js", "text/javascript; charset=utf-8")}
MAX_BODY = 64 * 1024
AUDIT_FILTERS = ("type", "actor", "tool", "risk_level", "decision", "item", "request_id", "account")

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
}


def make_server(desk: Desk, key: str, host: str = "127.0.0.1", port: int = 8765,
                governance_key: str | None = None) -> ThreadingHTTPServer:
    gkey = governance_key or secrets.token_urlsafe(24)  # when none is given, nobody knows it: activation stays closed

    class Handler(BaseHTTPRequestHandler):
        server_version = "ApprovalDesk"

        def log_message(self, format, *args):  # keep the terminal quiet
            pass

        # ---- helpers ----
        def send_bytes(self, status, body, content_type):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for name, value in SECURITY_HEADERS.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def send_json(self, status, payload):
            self.send_bytes(status, json.dumps(payload).encode("utf-8"), "application/json; charset=utf-8")

        def send_error_json(self, status, message, code):
            self.send_json(status, {"error": message, "code": code})

        def host_ok(self):
            # Only answer to our own address: blocks other sites reaching us by DNS tricks.
            allowed = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
            return (self.headers.get("Host") or "") in allowed

        def reviewer_ok(self):
            return hmac.compare_digest(self.headers.get("X-Desk-Key") or "", key)

        def governance_ok(self):
            return hmac.compare_digest(self.headers.get("X-Governance-Key") or "", gkey)

        def require_reviewer(self):
            if not self.reviewer_ok():
                raise DeskError(401, "Reviewer key needed.", "reviewer_key_needed")

        def read_json(self):
            if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
                raise DeskError(415, "Send JSON.", "bad_content_type")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise DeskError(400, "Bad length.", "bad_length")
            if length <= 0 or length > MAX_BODY:
                raise DeskError(413 if length > MAX_BODY else 400, "The body is empty or too large.", "bad_body")
            try:
                data = json.loads(self.rfile.read(length))
            except (ValueError, UnicodeDecodeError):
                raise DeskError(400, "That is not valid JSON.", "bad_json")
            if not isinstance(data, dict):
                raise DeskError(400, "Send a JSON object.", "bad_json")
            return data

        def guarded(self, handler):
            if not self.host_ok():
                return self.send_error_json(403, "Wrong host.", "wrong_host")
            try:
                handler()
            except DeskError as problem:
                self.send_error_json(problem.status, problem.message, problem.code)
            except Exception:  # never show internals; never claim success
                self.send_error_json(500, "Something went wrong. Nothing was reported as done.", "internal_error")

        # ---- routes ----
        def do_GET(self):
            self.guarded(self.route_get)

        def do_POST(self):
            self.guarded(self.route_post)

        def route_get(self):
            parts = urlsplit(self.path)
            path = parts.path
            if path in PAGES:
                name, content_type = PAGES[path]
                return self.send_bytes(200, (STATIC / name).read_bytes(), content_type)
            if not path.startswith("/api/"):
                raise DeskError(404, "Not found.", "not_found")
            self.require_reviewer()
            if path == "/api/state":
                return self.send_json(200, desk.state())
            if path == "/api/audit":
                return self.send_json(200, self.audit_response(parse_qs(parts.query)))
            if path == "/api/insights":
                return self.send_json(200, desk.insights())
            if path == "/api/capabilities":
                return self.send_json(200, {"capabilities": capabilities.describe()})
            if path == "/api/policy":
                return self.send_json(200, desk.policy_info())
            if path == "/api/arena/scenarios":
                from governance import arena
                return self.send_json(200, {"scenarios": arena.catalog(), "last_run": desk.last_arena})
            raise DeskError(404, "Not found.", "not_found")

        def audit_response(self, query):
            filters = {name: query[name][0] for name in AUDIT_FILTERS if name in query}
            if "since" in query:
                filters["since"] = query["since"][0]
            try:
                filters["limit"] = max(1, min(int(query["limit"][0]), 1000)) if "limit" in query else 200
            except ValueError:
                raise DeskError(400, "limit must be a number.", "bad_limit")
            return {"verification": desk.audit.verify(), "events": desk.audit_events(**filters)}

        def route_post(self):
            path = urlsplit(self.path).path
            if path == "/api/submit":
                data = self.read_json()
                return self.send_json(200, desk.submit(data.get("message"), data.get("customer_id")))
            if path == "/api/approve":
                self.require_reviewer()
                data = self.read_json()
                item_id, shown = data.get("id"), data.get("fingerprint")
                if not isinstance(item_id, str):
                    raise DeskError(400, "Missing request id.", "missing_id")
                if not isinstance(shown, str):
                    raise DeskError(400, "Missing fingerprint.", "missing_fingerprint")
                return self.send_json(200, desk.approve(item_id, shown, "reviewer", data.get("confirm") is True))
            if path == "/api/reject":
                self.require_reviewer()
                item_id = self.read_json().get("id")
                if not isinstance(item_id, str):
                    raise DeskError(400, "Missing request id.", "missing_id")
                return self.send_json(200, desk.reject(item_id, "reviewer"))
            if path == "/api/arena/run":
                self.require_reviewer()
                return self.send_json(200, desk.run_arena())
            if path == "/api/policy/simulate":
                self.require_reviewer()
                return self.send_json(200, desk.simulate_policy(self.read_json().get("policy")))
            if path == "/api/policy/activate":
                if not self.governance_ok():
                    raise DeskError(403, "The governance key is needed to activate a policy.", "governance_key_needed")
                data = self.read_json()
                sim_id = data.get("simulation_id")
                if not isinstance(sim_id, str):
                    raise DeskError(400, "Missing simulation id.", "missing_simulation")
                return self.send_json(200, desk.activate_policy(data.get("policy"), sim_id,
                                                                data.get("acknowledge_warnings") is True, "governance-reviewer"))
            raise DeskError(404, "Not found.", "not_found")

    return ThreadingHTTPServer((host, port), Handler)
