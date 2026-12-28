"""Structured, hash-chained audit events.

Every event records its own hash and the hash of the event before it:

    hash = SHA-256( previous hash + the event's fields as canonical JSON )

verify() recomputes the chain. It detects an edited event, a deleted event in
the middle, and reordered events. Honest limits:

  * Anyone who can rewrite the whole file can recompute every hash. A hash
    chain is tamper-EVIDENT, not tamper-proof or immutable.
  * Removing events from the END leaves a valid shorter chain. To catch that,
    keep the head hash (shown in the dashboard) somewhere else.
  * No secrets are stored: emails are logged by recipient and subject, with a
    hash of the body, never the body itself.
"""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone

GENESIS = "0" * 64
FIELDS = ("type", "request_id", "item", "actor", "account", "tool", "target", "risk_level", "policy_version",
          "decision", "reason", "approver", "result", "side_effect", "related", "detail")


def _digest(event):
    body = {k: v for k, v in event.items() if k != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()


class AuditLog:
    def __init__(self, path=None):
        self._lock = threading.RLock()
        self.path = path
        self.events: list[dict] = []
        self.load_problem = None
        if path and path.exists():
            try:
                self.events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
            except ValueError as problem:
                self.load_problem = f"The audit file could not be read: {problem}"

    def record(self, type, **fields):
        unknown = set(fields) - set(FIELDS)
        if unknown:
            raise ValueError(f"unknown audit fields: {sorted(unknown)}")
        with self._lock:
            seq = len(self.events) + 1
            event = {"id": f"EVT-{seq:04d}", "seq": seq, "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                     "type": type}
            for name in FIELDS[1:]:
                event[name] = fields.get(name)
            event["prev_hash"] = self.events[-1]["hash"] if self.events else GENESIS
            event["hash"] = _digest(event)
            self.events.append(event)
            if self.path:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(event, sort_keys=True) + "\n")
            return event

    def verify(self):
        """Check the whole chain. Returns ok, a count, the head hash and every problem found."""
        with self._lock:
            problems = []
            if self.load_problem:
                problems.append(self.load_problem)
            previous = GENESIS
            for index, event in enumerate(self.events, start=1):
                label = event.get("id", f"#{index}")
                if event.get("seq") != index:
                    problems.append(f"{label}: expected position {index}, found {event.get('seq')} (event missing or reordered)")
                if event.get("prev_hash") != previous:
                    problems.append(f"{label}: does not link to the event before it (event missing or changed)")
                if event.get("hash") != _digest(event):
                    problems.append(f"{label}: its content no longer matches its hash (event modified)")
                previous = event.get("hash", "")
            return {"ok": not problems, "events": len(self.events), "head": previous, "problems": problems}

    def query(self, **filters):
        """Events matching every given exact filter (None filters are ignored)."""
        with self._lock:
            out = []
            for event in self.events:
                if all(v is None or event.get(k) == v for k, v in filters.items()):
                    out.append(dict(event))
            return out
