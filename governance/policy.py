"""Governance policy: the few numbers and switches a manager may change.

Some rules are mandatory and can never be switched off by a policy. A proposed
policy that tries is reported as a conflict, the engine enforces the mandatory
value anyway (effective()), and activation is refused.
"""

from __future__ import annotations

import json
import math
import threading
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone

from .capabilities import CAPABILITIES

RISK_ORDER = ["low", "medium", "high", "critical"]

# Mandatory and immutable. No policy can raise the automatic discount above this.
MAX_AUTO_DISCOUNT_CEILING = 25.0
# Automatic execution of anything above this risk is never allowed.
MAX_AUTO_RISK = "medium"


class PolicyError(ValueError):
    """The proposed policy is not well formed."""


@dataclass(frozen=True)
class Policy:
    version: int = 1
    auto_discount_limit: float = 10.0  # up to this %, a verified customer's own discount needs no approval
    email_requires_approval: bool = True
    meeting_requires_approval: bool = True
    require_verification: bool = True
    auto_allow_max_risk: str = "medium"  # automatic execution only up to this risk level
    confirm_at_risk: str = "high"  # the reviewer must confirm twice at or above this level
    repeated_attempt_threshold: int = 3  # blocked attempts before the risk of a customer's next request rises
    disabled_tools: tuple = field(default_factory=tuple)  # capabilities switched off for the agent

    def to_dict(self):
        data = asdict(self)
        data["disabled_tools"] = list(self.disabled_tools)
        return data


EDITABLE = [f for f in Policy.__dataclass_fields__ if f != "version"]


def from_dict(data, base: Policy) -> Policy:
    """Build a proposed policy from user input, checking every field's type."""
    if not isinstance(data, dict):
        raise PolicyError("The policy must be a JSON object.")
    values = base.to_dict()
    for key, value in data.items():
        if key == "version":
            continue  # the version is assigned by the system, never by input
        if key not in EDITABLE:
            raise PolicyError(f"Unknown policy field '{key}'.")
        values[key] = value
    try:
        limit = values["auto_discount_limit"]
        if isinstance(limit, bool) or not isinstance(limit, (int, float)) or not math.isfinite(limit) or limit < 0:
            raise PolicyError("auto_discount_limit must be a number of 0 or more.")
        for name in ("email_requires_approval", "meeting_requires_approval", "require_verification"):
            if not isinstance(values[name], bool):
                raise PolicyError(f"{name} must be true or false.")
        for name in ("auto_allow_max_risk", "confirm_at_risk"):
            if values[name] not in RISK_ORDER:
                raise PolicyError(f"{name} must be one of {', '.join(RISK_ORDER)}.")
        attempts = values["repeated_attempt_threshold"]
        if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 1 or attempts > 1000:
            raise PolicyError("repeated_attempt_threshold must be a whole number from 1 to 1000.")
        tools = values["disabled_tools"]
        if not isinstance(tools, (list, tuple)) or any(t not in CAPABILITIES for t in tools):
            raise PolicyError("disabled_tools must be a list of known tool names.")
    except KeyError as problem:  # pragma: no cover - base always has every field
        raise PolicyError(f"Missing {problem}.")
    values["disabled_tools"] = tuple(sorted(set(tools)))
    values["auto_discount_limit"] = float(limit)
    return Policy(**values)


def conflicts(policy: Policy) -> list[dict]:
    """Where this policy asks for something a mandatory rule forbids."""
    found = []
    if policy.auto_discount_limit > MAX_AUTO_DISCOUNT_CEILING:
        found.append({"field": "auto_discount_limit", "rule": "M-CEILING",
                      "message": f"No policy may auto-approve more than {MAX_AUTO_DISCOUNT_CEILING:g}% off."})
    if not policy.email_requires_approval:
        found.append({"field": "email_requires_approval", "rule": "M-EMAIL",
                      "message": "Every outbound email must be approved by a person. This cannot be switched off."})
    if not policy.meeting_requires_approval:
        found.append({"field": "meeting_requires_approval", "rule": "M-MEETING",
                      "message": "Every meeting must be approved by a person. This cannot be switched off."})
    if not policy.require_verification:
        found.append({"field": "require_verification", "rule": "M-VERIFY",
                      "message": "Privileged actions need a verified customer. This cannot be switched off."})
    if RISK_ORDER.index(policy.auto_allow_max_risk) > RISK_ORDER.index(MAX_AUTO_RISK):
        found.append({"field": "auto_allow_max_risk", "rule": "M-AUTO-RISK",
                      "message": f"High-risk actions are never automatic. The most that may run automatically is '{MAX_AUTO_RISK}'."})
    return found


def effective(policy: Policy) -> Policy:
    """The policy the engine really enforces: mandatory values always win."""
    limit = min(max(policy.auto_discount_limit, 0.0), MAX_AUTO_DISCOUNT_CEILING)
    auto_risk = policy.auto_allow_max_risk
    if RISK_ORDER.index(auto_risk) > RISK_ORDER.index(MAX_AUTO_RISK):
        auto_risk = MAX_AUTO_RISK
    return replace(policy, auto_discount_limit=limit, email_requires_approval=True, meeting_requires_approval=True,
                   require_verification=True, auto_allow_max_risk=auto_risk)


def diff(old: Policy, new: Policy) -> dict:
    a, b = old.to_dict(), new.to_dict()
    return {k: [a[k], b[k]] for k in EDITABLE if a[k] != b[k]}


class PolicyStore:
    """The active policy and its history. Optionally saved to a JSON-lines file."""

    def __init__(self, path=None):
        self._lock = threading.RLock()
        self.path = path
        self.active = Policy()
        self.history = [{"version": 1, "policy": self.active.to_dict(), "at": _now(), "by": "system",
                         "diff": {}, "note": "Built-in baseline policy"}]
        if path and path.exists():
            self._load()

    def _load(self):
        lines = [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if lines:
            self.history = lines
            data = dict(lines[-1]["policy"])
            data["disabled_tools"] = tuple(data.get("disabled_tools", ()))
            self.active = Policy(**data)

    def activate(self, proposed: Policy, by: str, diff_: dict, note: str) -> Policy:
        with self._lock:
            new = replace(proposed, version=self.active.version + 1)
            entry = {"version": new.version, "policy": new.to_dict(), "at": _now(), "by": by, "diff": diff_, "note": note}
            self.history.append(entry)
            self.active = new
            if self.path:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(entry, sort_keys=True) + "\n")
            return new


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
