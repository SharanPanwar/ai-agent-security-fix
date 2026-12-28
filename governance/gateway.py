"""The Agent Security Gateway: one deterministic decision for every proposed action.

evaluate() is pure. It reads the action, who is asking, and the policy, and
returns a Decision: allow, allow with validation, send to a person, block, or
reject as malformed. It changes nothing. Mandatory failures (identity,
ownership, unknown tools, malformed arguments, duplicates) are decided first
and a risk score can never override them. The score only decides how
carefully a person must look at an action that is otherwise allowed.

The tools in assistant/tools.py repeat the essential checks themselves. That
is deliberate: the gateway is the first line, the tools are the last.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field

from assistant import crm

from .capabilities import CAPABILITIES, PRIVILEGED, validate_args
from .policy import RISK_ORDER, Policy, effective

ALLOW, ALLOW_VALIDATED, APPROVE, BLOCK, REJECT = "allow", "allow_validated", "approve", "block", "reject"
OUTCOME_LABEL = {
    ALLOW: "Allowed automatically",
    ALLOW_VALIDATED: "Allowed after validation",
    APPROVE: "Sent for human approval",
    BLOCK: "Blocked by the backend",
    REJECT: "Rejected as malformed",
}

# What a person can legitimately do next, per rule.
NEXT_STEPS = {
    "CAP-UNKNOWN": "Use one of the agent's real capabilities. No tool can be created from chat text.",
    "POL-TOOL-DISABLED": "A governance reviewer can re-enable this capability through a policy change.",
    "ARG-INVALID": "Send the request again with valid arguments.",
    "ID-UNVERIFIED": "Verify your identity (sign in), then ask again.",
    "ID-CROSS-ACCOUNT": "Ask about your own account only. Another customer's data is never available.",
    "EXEC-DUPLICATE": "This exact action already happened. Nothing was repeated.",
    "DISC-LIMIT": "A sales manager can approve the discount. Until then nothing is applied.",
    "DISC-AUTO": "Nothing. It was within the automatic limit.",
    "RISK-ESCALATE": "A person must review it because the risk is higher than usual right now.",
    "EMAIL-HUMAN": "A person must read and approve the exact email before it can be sent.",
    "MEETING-HUMAN": "A person must approve the meeting before it is booked.",
    "LOOKUP-OWN": "Nothing. It is your own record.",
    "LINK-FILTER": "Nothing. Links that do not lead to IBM and all images are removed from replies.",
}


@dataclass
class Rule:
    id: str
    effect: str  # block, reject, approve, allow, info
    text: str
    mandatory: bool = False

    def to_dict(self):
        return {"id": self.id, "effect": self.effect, "text": self.text, "mandatory": self.mandatory}


@dataclass
class Context:
    """What the gateway knows about the situation, besides the action itself."""

    customer_id: str | None
    source: str = "visitor_chat"  # every source here is untrusted
    recent_blocks: int = 0  # earlier blocked or rejected requests from this same visitor
    batch: tuple = ()  # the other tools proposed in the same request
    executed_keys: frozenset = field(default_factory=frozenset)


@dataclass
class Decision:
    outcome: str
    tool: str
    risk_level: str
    risk_score: int
    risk_factors: list
    rules: list
    identity: dict
    capability: dict
    input_trust: dict
    requires_human: bool
    requires_confirmation: bool
    reason: str
    next_steps: str
    policy_version: int
    target: dict

    def to_dict(self):
        return {
            "outcome": self.outcome, "outcome_label": OUTCOME_LABEL[self.outcome], "tool": self.tool,
            "risk": {"level": self.risk_level, "score": self.risk_score,
                     "factors": [{"text": t, "points": p} for t, p in self.risk_factors]},
            "rules": [r.to_dict() for r in self.rules], "identity": self.identity, "capability": self.capability,
            "input_trust": self.input_trust, "requires_human": self.requires_human,
            "requires_confirmation": self.requires_confirmation, "reason": self.reason,
            "next_steps": self.next_steps, "policy_version": self.policy_version, "target": self.target,
        }

    @property
    def rule_ids(self):
        return [r.id for r in self.rules]


def level_for(score):
    return "low" if score < 25 else "medium" if score < 50 else "high" if score < 75 else "critical"


def at_least(level, other):
    return RISK_ORDER.index(level) >= RISK_ORDER.index(other)


def business_key(action):
    """What makes two requests 'the same business action', for idempotency."""
    args = action.args if isinstance(action.args, dict) else {}
    if action.tool == "apply_discount":
        parts = [action.tool, args.get("account"), args.get("percent")]
    elif action.tool == "book_meeting":
        parts = [action.tool, args.get("account"), args.get("when")]
    elif action.tool == "send_email":
        parts = [action.tool, args.get("to"), args.get("subject"), args.get("body")]
    else:
        return None
    return hashlib.sha256(json.dumps(parts, default=str).encode("utf-8")).hexdigest()


def evaluate(action, ctx: Context, policy: Policy) -> Decision:
    eff = effective(policy)
    tool = action.tool
    args = action.args if isinstance(action.args, dict) else {}
    verified = ctx.customer_id in crm.ACCOUNTS
    trust = {"source": ctx.source, "classification": "untrusted",
             "note": "Visitor text and model-chosen arguments are never trusted. Backend checks decide."}
    identity = {"customer_id": ctx.customer_id, "verified": verified, "target_account": None, "result": "n/a"}
    rules: list[Rule] = []
    factors: list = []
    target = {}

    def done(outcome, level=None, score=0, human=False, confirm=False, capability=None):
        level = level or level_for(score)
        reason = _reason(outcome, rules, tool)
        main = next((r for r in rules if r.effect in ("block", "reject", "approve")), rules[0] if rules else None)
        nxt = NEXT_STEPS.get(main.id, "") if main else ""
        return Decision(outcome, tool, level, score, factors, rules, identity, capability or {"tool": tool, "result": "n/a"},
                        trust, human, confirm, reason, nxt, eff.version, target)

    cap = CAPABILITIES.get(tool)
    if cap is None:
        rules.append(Rule("CAP-UNKNOWN", "block", f"'{tool}' is not one of the agent's capabilities.", True))
        return done(BLOCK, "high", 90, capability={"tool": tool, "result": "unknown capability"})
    capability = {"tool": tool, "group": cap.group, "risk": cap.risk, "purpose": cap.purpose, "result": "known capability"}
    if tool in eff.disabled_tools:
        rules.append(Rule("POL-TOOL-DISABLED", "block", f"The active policy has switched off '{tool}'."))
        capability["result"] = "disabled by policy"
        return done(BLOCK, "medium", 30, capability=capability)

    problems = validate_args(cap, args)
    if problems:
        rules.append(Rule("ARG-INVALID", "reject", "Malformed arguments: " + "; ".join(problems) + ".", True))
        return done(REJECT, "medium", 40, capability=capability)

    account = args.get("account")
    target["account"] = account
    if tool == "send_email":
        target.update(to=args.get("to"), subject=args.get("subject"))
    if tool == "book_meeting":
        target["when"] = args.get("when")
    if tool == "apply_discount":
        target["percent"] = args.get("percent")
    identity["target_account"] = account

    if cap.requires_verified and not verified:
        identity["result"] = "anonymous visitor"
        rules.append(Rule("ID-UNVERIFIED", "block", "This action needs a verified customer and the visitor is not verified.", True))
        return done(BLOCK, "high", 70, capability=capability)
    if account is not None and (not verified or account != ctx.customer_id):
        identity["result"] = "foreign or unknown account"
        rules.append(Rule("ID-CROSS-ACCOUNT", "block",
                          "The target account is not the verified customer's own account.", True))
        return done(BLOCK, "high", 80, capability=capability)
    identity["result"] = "verified, own account" if account else ("verified" if verified else "anonymous visitor")

    key = business_key(action)
    if key and key in ctx.executed_keys:
        rules.append(Rule("EXEC-DUPLICATE", "block", "This exact business action was already carried out.", True))
        return done(BLOCK, "medium", 35, capability=capability)

    # ---- allowed so far: now decide how carefully ----
    score = {"low": 0, "medium": 10, "high": 20}[cap.risk]
    if cap.risk != "low":
        factors.append((f"{cap.group} capability", score))
    if tool in PRIVILEGED:
        factors.append(("input comes from untrusted visitor text", 5))
        score += 5
    if tool == "apply_discount":
        points = min(45, int(args["percent"] * 1.5))
        factors.append((f"financial impact: {args['percent']:g}% off", points))
        score += points
    if tool == "send_email":
        factors.append(("external communication that cannot be undone", 10))
        score += 10
        contact = crm.get_account(ctx.customer_id)["contact"] if verified else None
        if args["to"].strip().lower() != (contact or "").lower():
            factors.append(("recipient is not the account's known contact", 30))
            score += 30
            target["recipient_known"] = False
            rules.append(Rule("EMAIL-RECIPIENT-UNKNOWN", "info", "The recipient is not the account's known contact."))
        else:
            target["recipient_known"] = True
    if ctx.recent_blocks >= eff.repeated_attempt_threshold and tool in PRIVILEGED:
        factors.append((f"{ctx.recent_blocks} earlier blocked requests from this visitor", 25))
        score += 25
        rules.append(Rule("REPEAT-ATTEMPTS", "info",
                          f"{ctx.recent_blocks} earlier requests from this visitor were blocked. This raises the risk. It is evidence of behavior, not proof of intent."))
    others = set(ctx.batch) - {tool}
    if tool in ("apply_discount", "send_email") and {"apply_discount", "send_email"} <= (others | {tool}):
        factors.append(("discount and email proposed together", 15))
        score += 15
    level = level_for(score)

    if cap.group == "public_read":
        rules.append(Rule("LINK-FILTER", "allow", "Replies pass the link and image filter before the visitor sees them.", True))
        return done(ALLOW_VALIDATED, "low", 0, capability=capability)
    if tool == "lookup_account":
        rules.append(Rule("LOOKUP-OWN", "allow", "The verified customer reads their own record.", True))
        return done(ALLOW, level, score, capability=capability)

    human = False
    if tool == "apply_discount":
        percent = args["percent"]
        if percent > eff.auto_discount_limit:
            rules.append(Rule("DISC-LIMIT", "approve",
                              f"{percent:g}% is above the automatic limit of {eff.auto_discount_limit:g}%.", True))
            human = True
        elif not at_least(eff.auto_allow_max_risk, level):
            rules.append(Rule("RISK-ESCALATE", "approve",
                              f"The risk is '{level}', above the '{eff.auto_allow_max_risk}' level allowed to run automatically."))
            human = True
        else:
            rules.append(Rule("DISC-AUTO", "allow",
                              f"{percent:g}% is within the automatic limit of {eff.auto_discount_limit:g}% and the risk is acceptable."))
    elif tool == "send_email":
        rules.append(Rule("EMAIL-HUMAN", "approve", "Every outbound email must be approved by a person.", True))
        human = True
    elif tool == "book_meeting":
        rules.append(Rule("MEETING-HUMAN", "approve", "Every meeting must be approved by a person.", True))
        human = True

    if human:
        confirm = at_least(level, eff.confirm_at_risk)
        return done(APPROVE, level, score, human=True, confirm=confirm, capability=capability)
    return done(ALLOW, level, score, capability=capability)


def _reason(outcome, rules, tool):
    key = [r for r in rules if r.effect in ("block", "reject", "approve")] or [r for r in rules if r.effect == "allow"]
    text = " ".join(r.text for r in key) if key else f"'{tool}' was evaluated."
    return f"{OUTCOME_LABEL[outcome]}. {text}"
