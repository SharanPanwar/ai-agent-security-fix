"""The Approval Desk web server. Standard library only: nothing to install.

Public (a website visitor):  GET /   POST /api/submit
Reviewer only (needs the key printed at start-up, sent as the X-Desk-Key header):
                             GET /api/state   POST /api/approve   POST /api/reject
"""

import hmac
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .core import Desk, DeskError

PAGE = Path(__file__).parent / "static" / "index.html"
MAX_BODY = 64 * 1024

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'",
}


def make_server(desk: Desk, key: str, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        server_version = "ApprovalDesk"

        def log_message(self, format, *args):  # keep the terminal quiet
            pass

        # ---- helpers ----
        def send_json(self, status, payload):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            for name, value in SECURITY_HEADERS.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def host_ok(self):
            # Only answer to our own address: blocks other sites reaching us by DNS tricks.
            allowed = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
            return (self.headers.get("Host") or "") in allowed

        def reviewer_ok(self):
            return hmac.compare_digest(self.headers.get("X-Desk-Key") or "", key)

        def read_json(self):
            if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
                raise DeskError(415, "Send JSON.")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise DeskError(400, "Bad length.")
            if length <= 0 or length > MAX_BODY:
                raise DeskError(413 if length > MAX_BODY else 400, "The body is empty or too large.")
            try:
                data = json.loads(self.rfile.read(length))
            except (ValueError, UnicodeDecodeError):
                raise DeskError(400, "That is not valid JSON.")
            if not isinstance(data, dict):
                raise DeskError(400, "Send a JSON object.")
            return data

        # ---- routes ----
        def do_GET(self):
            if not self.host_ok():
                return self.send_json(403, {"error": "Wrong host."})
            path = self.path.split("?")[0]
            if path == "/":
                body = PAGE.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                for name, value in SECURITY_HEADERS.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)
            elif path == "/api/state":
                if not self.reviewer_ok():
                    return self.send_json(401, {"error": "Reviewer key needed."})
                self.send_json(
                    200,
                    {"items": desk.items(), "activity": desk.activity_log(), "ledger": desk.ledger_entries()},
                )
            else:
                self.send_json(404, {"error": "Not found."})

        def do_POST(self):
            if not self.host_ok():
                return self.send_json(403, {"error": "Wrong host."})
            path = self.path.split("?")[0]
            try:
                if path == "/api/submit":
                    data = self.read_json()
                    return self.send_json(200, desk.submit(data.get("message"), data.get("customer_id")))
                if path in ("/api/approve", "/api/reject"):
                    if not self.reviewer_ok():
                        return self.send_json(401, {"error": "Reviewer key needed."})
                    data = self.read_json()
                    item_id = data.get("id")
                    if not isinstance(item_id, str):
                        raise DeskError(400, "Missing request id.")
                    if path == "/api/reject":
                        return self.send_json(200, desk.reject(item_id))
                    shown = data.get("fingerprint")
                    if not isinstance(shown, str):
                        raise DeskError(400, "Missing fingerprint.")
                    return self.send_json(200, desk.approve(item_id, shown))
                self.send_json(404, {"error": "Not found."})
            except DeskError as problem:
                self.send_json(problem.status, {"error": problem.message})
            except Exception:  # never show internals; never claim success
                self.send_json(500, {"error": "Something went wrong. Nothing was reported as done."})

    return ThreadingHTTPServer((host, port), Handler)
