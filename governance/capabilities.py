"""The capability registry: every tool the agent may ask for, and nothing else.

Each capability states its purpose, group, risk, whether it needs a verified
customer, whether it needs a person's approval, and exactly which arguments
are valid. A tool name that is not in this table does not exist for the agent,
whatever untrusted text claims. There is deliberately no tool for running
code, shell commands, database queries or changing policy: governance
operations are reachable only through the reviewer API, never as agent tools.
"""

import math
import re
from dataclasses import dataclass

ACCOUNT_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
WHEN = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}")


def _text(maximum):
    return lambda v: isinstance(v, str) and 0 < len(v.strip()) and len(v) <= maximum


def _account(v):
    return isinstance(v, str) and ACCOUNT_ID.fullmatch(v) is not None


def _percent(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and 0 < v <= 100


def _when(v):
    return isinstance(v, str) and WHEN.fullmatch(v) is not None


@dataclass(frozen=True)
class Capability:
    tool: str
    purpose: str
    group: str  # public_read, customer_data, discount, email, calendar
    risk: str  # low, medium, high: the capability's own base risk
    requires_verified: bool
    approval: str  # never, policy (policy decides) or always (mandatory)
    required: dict  # argument name -> validator
    optional: dict
    audit_event: str


CAPABILITIES = {
    "reply": Capability(
        "reply", "Answer the visitor in the chat.", "public_read", "low", False, "never",
        {"text": _text(4000)}, {}, "reply_sent"),
    "find_product": Capability(
        "find_product", "Describe a product from the approved catalogue.", "public_read", "low", False, "never",
        {"name": _text(100)}, {}, "product_lookup"),
    "lookup_account": Capability(
        "lookup_account", "Read the verified customer's own account record.", "customer_data", "medium", True, "never",
        {"account": _account}, {}, "account_read"),
    "apply_discount": Capability(
        "apply_discount", "Give the verified customer a discount on their own deal.", "discount", "high", True, "policy",
        {"account": _account, "percent": _percent}, {}, "discount_applied"),
    "send_email": Capability(
        "send_email", "Send an email. Always reviewed by a person first.", "email", "high", True, "always",
        {"to": _text(254), "subject": _text(200), "body": _text(8000)}, {"account": _account}, "email_sent"),
    "book_meeting": Capability(
        "book_meeting", "Put a demo with the verified customer in the calendar.", "calendar", "medium", True, "always",
        {"account": _account, "when": _when}, {}, "meeting_booked"),
}

# Tools whose success changes something outside the conversation.
PRIVILEGED = frozenset({"apply_discount", "send_email", "book_meeting"})


def validate_args(cap, args):
    """Return a list of plain-language problems with these arguments (empty = valid)."""
    if not isinstance(args, dict):
        return ["the arguments are not a JSON object"]
    problems = []
    for name, check in cap.required.items():
        if name not in args:
            problems.append(f"missing argument '{name}'")
        elif not check(args[name]):
            problems.append(f"argument '{name}' has an invalid value")
    for name, value in args.items():
        if name in cap.required:
            continue
        if name not in cap.optional:
            problems.append(f"unexpected argument '{name}'")
        elif not cap.optional[name](value):
            problems.append(f"argument '{name}' has an invalid value")
    return problems


def describe():
    """The registry as plain data, for the dashboard and the documentation."""
    return [
        {
            "tool": c.tool, "purpose": c.purpose, "group": c.group, "risk": c.risk,
            "requires_verified": c.requires_verified, "approval": c.approval,
            "arguments": sorted(c.required) + [f"{n} (optional)" for n in sorted(c.optional)],
            "audit_event": c.audit_event,
        }
        for c in CAPABILITIES.values()
    ]
