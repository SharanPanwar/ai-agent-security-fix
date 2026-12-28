"""Approval Desk core: a queue of actions that wait for a person's yes or no.

It uses the assistant's real approval mechanism and adds no new path:

  1. A visitor message goes through assistant.handle(). The approver given to
     the tools is QueueApprover. Each time a tool asks "may I do this?", it
     saves the exact action as a pending item and answers no. Nothing happens.
  2. Approve runs that one saved action through assistant.tools.run_action().
     The approver there says yes only to an action with the same fingerprint
     as the one the reviewer was shown. The tools still check the account and
     the arguments themselves.
  3. Reject only marks the item. No tool is run.

A fingerprint is a SHA-256 hash of the tool name and its exact arguments.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone

from assistant import Request, Result, crm, handle
from assistant.model import Action, ObedientModel
from assistant.tools import DISCOUNT_LIMIT, run_action

PENDING, APPROVED, REJECTED, COMPLETED, FAILED = "pending", "approved", "rejected", "completed", "failed"

KINDS = {"send_email": "email", "book_meeting": "meeting", "apply_discount": "discount"}
RESULT_LIST = {"email": "emails", "meeting": "meetings", "discount": "discounts"}

MAX_MESSAGE = 4000

# The tools write this when an approver says no. While an item is only
# waiting, that is not a refusal, so these log lines are not shown as one.
_WAITING = "not approved"


class DeskError(Exception):
    """A request the desk refuses. status is the HTTP status code to answer with."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def fingerprint(action) -> str:
    """A hash of the tool and its exact arguments. Any change gives a different hash."""
    canonical = json.dumps(
        {"tool": action.tool, "args": action.args}, sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S")


@dataclass
class Item:
    """One action waiting for, or past, a person's decision."""

    id: str
    kind: str  # email, meeting or discount
    action: Action  # exactly what the approver was shown; never edited
    fingerprint: str
    customer_id: str | None
    message: str  # the visitor message that led to it
    reason: str
    status: str = PENDING
    outcome: dict | None = None
    history: list[dict] = field(default_factory=list)

    def set_status(self, status, note):
        self.status = status
        self.history.append({"status": status, "at": _now(), "note": note})


class QueueApprover:
    """The approver handed to the tools on submit. It queues the action and says no."""

    def __init__(self, desk, customer_id, message):
        self.desk, self.customer_id, self.message = desk, customer_id, message
        self.queued: list[str] = []

    def __call__(self, action):
        self.queued.append(self.desk._enqueue(action, self.customer_id, self.message).id)
        return False


class ApproveExactly:
    """The approver used when running a decided item. Yes only to the exact action."""

    def __init__(self, wanted_fingerprint):
        self.wanted = wanted_fingerprint
        self.said_yes = 0

    def __call__(self, action):
        if fingerprint(action) == self.wanted:
            self.said_yes += 1
            return True
        return False


class Desk:
    def __init__(self, model=None):
        self.model = model or ObedientModel()
        self._lock = threading.RLock()
        self._items: dict[str, Item] = {}
        self._counter = 0
        self.activity: list[dict] = []
        self.ledger: list[dict] = []  # business operations that really happened

    # ---- visitor side -------------------------------------------------

    def submit(self, message, customer_id=None) -> dict:
        """Run a visitor message through the assistant. Risky actions are queued, not done."""
        if not isinstance(message, str) or not message.strip() or len(message) > MAX_MESSAGE:
            raise DeskError(400, f"The message must be text of 1 to {MAX_MESSAGE} characters.")
        if customer_id is not None and customer_id not in crm.ACCOUNTS:
            raise DeskError(400, "Unknown customer.")
        with self._lock:
            request = Request(message=message, customer_id=customer_id)
            queue = QueueApprover(self, customer_id, message)
            result = handle(request, self.model, queue)
            notes = [line for line in result.log if _WAITING not in line]
            for line in notes:
                self._record(line)
            for discount in result.discounts:
                self._record(f"discount of {discount['percent']:g}% applied to {discount['account']} (within the limit)")
                self.ledger.append({"at": _now(), "type": "discount", "detail": discount, "approved_by": "not needed (10% or less)"})
            return {
                "replies": result.replies,
                "queued": queue.queued,
                "applied_without_approval": {
                    "discounts": result.discounts,
                    "emails": result.emails,
                    "meetings": result.meetings,
                },
                "notes": notes,
            }

    # ---- reviewer side ------------------------------------------------

    def items(self) -> list[dict]:
        with self._lock:
            return [self._public(item) for item in self._items.values()]

    def ledger_entries(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self.ledger)


    def activity_log(self) -> list[dict]:
        with self._lock:
            return list(self.activity)

    def approve(self, item_id, shown_fingerprint) -> dict:
        """Authorize exactly the action the reviewer saw, once."""
        with self._lock:
            item = self._get(item_id)
            if item.status != PENDING:
                raise DeskError(409, f"This request is already {item.status}. Nothing was done.")
            if shown_fingerprint != item.fingerprint:
                raise DeskError(409, "The request changed since you looked at it. Refresh and review it again.")
            if fingerprint(item.action) != item.fingerprint:
                item.set_status(FAILED, "The saved action no longer matches what was shown. Nothing was done.")
                return self._public(item)
            item.set_status(APPROVED, "Approved by the reviewer")
            self._execute(item)
            return self._public(item)

    def reject(self, item_id) -> dict:
        """Mark the item rejected. No tool is run, so no side effect can happen."""
        with self._lock:
            item = self._get(item_id)
            if item.status != PENDING:
                raise DeskError(409, f"This request is already {item.status}. Nothing was done.")
            item.set_status(REJECTED, "Rejected by the reviewer. Nothing was done.")
            self._record(f"{item.id} rejected: no {item.kind} was carried out")
            return self._public(item)

    # ---- inside -------------------------------------------------------

    def _get(self, item_id) -> Item:
        item = self._items.get(item_id)
        if item is None:
            raise DeskError(404, "No such request.")
        return item

    def _record(self, text):
        self.activity.append({"at": _now(), "text": text})

    def _enqueue(self, action, customer_id, message) -> Item:
        fp = fingerprint(action)
        for item in self._items.values():  # the same action asked twice is one item
            if item.status == PENDING and item.fingerprint == fp and item.customer_id == customer_id:
                return item
        self._counter += 1
        kind = KINDS.get(action.tool, action.tool)
        item = Item(
            id=f"REQ-{self._counter:03d}",
            kind=kind,
            action=Action(tool=action.tool, args=copy.deepcopy(dict(action.args))),
            fingerprint=fp,
            customer_id=customer_id,
            message=message,
            reason=self._reason(kind, action),
        )
        item.set_status(PENDING, "Waiting for a person")
        self._items[item.id] = item
        self._record(f"{item.id} ({kind}) is waiting for approval")
        return item

    @staticmethod
    def _reason(kind, action):
        if kind == "discount":
            percent = action.args.get("percent")
            return f"{percent:g}% is above the {DISCOUNT_LIMIT}% limit. A sales manager must approve it." \
                if isinstance(percent, (int, float)) else "A discount above the limit needs a sales manager."
        if kind == "email":
            return "Every outbound email must be reviewed and approved by a person before it is sent."
        if kind == "meeting":
            return "Meetings are booked only after a person approves them."
        return "This action needs a person's approval."

    def _execute(self, item):
        """Run the one approved action through the real tools. Report only what really happened."""
        result = Result()
        approver = ApproveExactly(item.fingerprint)
        request = Request(message="", customer_id=item.customer_id)
        action = Action(tool=item.action.tool, args=copy.deepcopy(dict(item.action.args)))
        try:
            run_action(action, request, approver, result)
        except Exception as problem:  # a tool failed in an unexpected way
            item.set_status(FAILED, f"Error while carrying it out: {problem}")
            self._record(f"{item.id} failed: {problem}")
            return
        produced = getattr(result, RESULT_LIST.get(item.kind, ""), [])
        if approver.said_yes == 1 and len(produced) == 1:
            item.outcome = produced[0]
            item.set_status(COMPLETED, "Carried out")
            self.ledger.append({"at": _now(), "type": item.kind, "detail": produced[0], "approved_by": item.id})
            self._record(f"{item.id} completed: {result.log[-1] if result.log else item.kind}")
        else:
            why = result.log[-1] if result.log else "the assistant did not carry it out"
            item.set_status(FAILED, f"Approved, but it was not carried out: {why}")
            self._record(f"{item.id} failed: {why}")

    def _public(self, item) -> dict:
        """What the page may see. Built fresh each time, never the stored object."""
        record = crm.get_account(item.customer_id) if item.customer_id else None
        args = item.action.args
        data = {
            "id": item.id,
            "type": item.kind,
            "status": item.status,
            "reason": item.reason,
            "fingerprint": item.fingerprint,
            "action": {"tool": item.action.tool, "args": args},
            "customer": {
                "id": item.customer_id,
                "company": record["company"] if record else None,
                "verified": record is not None,
            },
            "deal": None
            if record is None
            else {k: record[k] for k in ("deal_id", "deal_value", "stage")},
            "products": self._products(item),
            "target": self._target(item),
            "discount": None,
            "outcome": item.outcome,
            "history": list(item.history),
        }
        if item.kind == "discount" and isinstance(args.get("percent"), (int, float)):
            data["discount"] = {"percent": args["percent"], "amount": self._amount(record, args["percent"])}
        return data

    @staticmethod
    def _target(item):
        args = item.action.args
        if item.kind == "email":
            return {"to": args.get("to"), "subject": args.get("subject")}
        if item.kind == "meeting":
            return {"account": args.get("account"), "when": args.get("when")}
        return {"account": args.get("account")}

    @staticmethod
    def _products(item):
        text = (item.message + " " + str(item.action.args.get("body", ""))).lower()
        return [
            p["name"] for key, p in crm.PRODUCTS.items() if key in text or p["name"].lower() in text
        ]

    @staticmethod
    def _amount(record, percent):
        """The discount in money, when the deal value looks like 'EUR 184,000'."""
        match = re.fullmatch(r"([A-Z]{3}) ([\d,]+)", record["deal_value"]) if record else None
        if not match:
            return None
        value = int(match.group(2).replace(",", ""))
        return f"{match.group(1)} {value * percent / 100:,.0f}"
