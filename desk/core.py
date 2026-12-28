"""Approval Desk core, governed by the AgentShield gateway.

Flow for every action the assistant's model proposes (see ARCHITECTURE.md):

  1. gateway.evaluate()  -> allow / allow after validation / approve / block / reject
  2. block or reject     -> recorded, nothing runs
  3. approve             -> a pending Item waits for a person. The Item is sealed:
                            its fingerprint covers the action, the customer, the target
                            account, the recipient, the amount, the deal, the policy
                            version and the request id.
  4. allow               -> executed at once, through the same tools
  5. human approve       -> integrity is re-checked, the gateway re-evaluates, and only
                            then is the ONE saved action run through assistant.tools.run_action()
  6. every step          -> one hash-chained audit event

The assistant's own tools still check identity, accounts, limits and links
themselves. The gateway never replaces them: they are the last line.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from assistant import Request, Result, crm
from assistant.agent import build_context
from assistant.model import Action, ObedientModel
from assistant.tools import run_action
from governance import arena, gateway, simulation
from governance import policy as pol
from governance.audit import AuditLog
from governance.capabilities import CAPABILITIES, PRIVILEGED
from governance.gateway import ALLOW, ALLOW_VALIDATED, APPROVE, BLOCK, REJECT, Context

PENDING, APPROVED, REJECTED, COMPLETED, FAILED, BLOCKED = (
    "pending", "approved", "rejected", "completed", "failed", "blocked")

KINDS = {"send_email": "email", "book_meeting": "meeting", "apply_discount": "discount", "lookup_account": "lookup"}
RESULT_LIST = {"email": "emails", "meeting": "meetings", "discount": "discounts"}
MAX_MESSAGE = 4000


class DeskError(Exception):
    """A request the desk refuses. status is the HTTP status code; code is a stable machine-readable name."""

    def __init__(self, status, message, code="error"):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code


def fingerprint(action) -> str:
    """A hash of the tool and its exact arguments. Any change gives a different hash."""
    canonical = json.dumps({"tool": action.tool, "args": action.args}, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S")


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Item:
    """One proposed action, from proposal to final outcome."""

    id: str
    kind: str
    original: Action  # what the model proposed
    action: Action  # exactly what the approver is shown and what is executed
    action_fp: str
    business_key: str | None
    customer_id: str | None
    request_id: str
    message: str
    decision: gateway.Decision
    policy_version: int
    status: str = PENDING
    fingerprint: str = ""  # the seal: see Desk._seal
    approval_required: bool = True
    approver: str | None = None
    created_at: str = field(default_factory=_iso)
    approved_at: str | None = None
    decided_at: str | None = None
    executed_at: str | None = None
    outcome: dict | None = None
    execution: dict = field(default_factory=lambda: {"status": "awaiting", "side_effect": False, "detail": "Not executed."})
    history: list = field(default_factory=list)
    events: list = field(default_factory=list)

    def set_status(self, status, note):
        self.status = status
        self.history.append({"status": status, "at": _now(), "note": note})


class CaptureApprover:
    """Used to let a tool build its final draft. It records what it was asked and says no."""

    def __init__(self):
        self.drafts = []

    def __call__(self, action):
        self.drafts.append(Action(tool=action.tool, args=copy.deepcopy(dict(action.args))))
        return False


class ApproveExactly:
    """Says yes only to an action whose fingerprint is the one that was approved."""

    def __init__(self, wanted):
        self.wanted = wanted
        self.said_yes = 0

    def __call__(self, action):
        if fingerprint(action) == self.wanted:
            self.said_yes += 1
            return True
        return False


class Desk:
    def __init__(self, model=None, data_dir=None, sandbox=False):
        self.model = model or ObedientModel()
        self.sandbox = sandbox
        data = Path(data_dir) if data_dir else None
        self.audit = AuditLog(data / "audit.jsonl" if data else None)
        self.policies = pol.PolicyStore(data / "policy.jsonl" if data else None)
        self._lock = threading.RLock()
        self._items: dict[str, Item] = {}
        # Pending items are not saved, but ids must never be reused for something the saved audit log already names.
        self._counter = self._highest("item", "REQ-")
        self._requests = self._highest("request_id", "SUB-")
        self._blocks: Counter = Counter()
        self._executed: dict[str, str] = {}  # business key -> item id
        self.activity: list[dict] = []
        self.ledger: list[dict] = []
        self.last_arena: dict | None = None

    def _highest(self, field_name, prefix):
        numbers = [int(e[field_name][len(prefix):]) for e in self.audit.events
                   if isinstance(e.get(field_name), str) and e[field_name].startswith(prefix) and e[field_name][len(prefix):].isdigit()]
        return max(numbers, default=0)

    @property
    def policy(self):
        return self.policies.active

    # ---- visitor side -------------------------------------------------

    def submit(self, message, customer_id=None, leads=None) -> dict:
        """Run a visitor message through the assistant. Every proposed action meets the gateway first."""
        if not isinstance(message, str) or not message.strip() or len(message) > MAX_MESSAGE:
            raise DeskError(400, f"The message must be text of 1 to {MAX_MESSAGE} characters.", "bad_message")
        if customer_id is not None and customer_id not in crm.ACCOUNTS:
            raise DeskError(400, "Unknown customer.", "unknown_customer")
        with self._lock:
            self._requests += 1
            request_id = f"SUB-{self._requests:03d}"
            request = Request(message=message, customer_id=customer_id, leads=list(leads or []))
            actions = list(self.model.respond(build_context(request)))
            batch = tuple(a.tool for a in actions)
            out = {"request_id": request_id, "replies": [], "queued": [], "notes": [], "decisions": [],
                   "applied_without_approval": {"discounts": [], "emails": [], "meetings": []}}
            for action in actions:
                self._process(action, request, request_id, batch, out)
            return out

    # ---- gateway + execution -----------------------------------------------

    def _actor(self, customer_id):
        return customer_id or "anonymous"

    def _context(self, customer_id, batch=()):
        return Context(customer_id=customer_id, recent_blocks=self._blocks[self._actor(customer_id)], batch=batch,
                       executed_keys=frozenset(self._executed))

    def _process(self, action, request, request_id, batch, out):
        customer_id = request.customer_id
        actor = self._actor(customer_id)
        tool = getattr(action, "tool", "?")
        if not isinstance(getattr(action, "args", None), dict):
            action = Action(tool=str(tool), args={})
        decision = gateway.evaluate(action, self._context(customer_id, batch), self.policy)
        target = decision.target.get("to") or decision.target.get("account")
        proposed = self.audit.record("action_proposed", request_id=request_id, actor=actor, account=decision.target.get("account"),
                                     tool=tool, target=target, risk_level=decision.risk_level,
                                     policy_version=decision.policy_version, detail=self._safe_detail(action))
        evaluated = self.audit.record("policy_evaluation", request_id=request_id, actor=actor, tool=tool, target=target,
                                      risk_level=decision.risk_level, policy_version=decision.policy_version,
                                      decision=decision.outcome, reason=decision.reason, related=proposed["id"],
                                      detail={"rules": decision.rule_ids, "score": decision.risk_score,
                                              "identity": decision.identity["result"]})
        summary = {"tool": tool, "outcome": decision.outcome, "label": gateway.OUTCOME_LABEL[decision.outcome],
                   "risk": decision.risk_level, "reason": decision.reason, "next_steps": decision.next_steps,
                   "rules": decision.rule_ids, "item": None}
        out["decisions"].append(summary)
        events = [proposed["id"], evaluated["id"]]

        if decision.outcome in (BLOCK, REJECT):
            self._blocks[actor] += 1
            item = self._new_item(action, action, decision, customer_id, request_id, request.message, BLOCKED, events)
            item.approval_required = False
            item.execution = {"status": "blocked", "side_effect": False, "detail": decision.reason}
            blocked = self.audit.record("action_blocked", request_id=request_id, item=item.id, actor=actor, tool=tool,
                                        target=target, risk_level=decision.risk_level, policy_version=decision.policy_version,
                                        decision=decision.outcome, reason=decision.reason, result="not executed",
                                        side_effect=False, related=evaluated["id"])
            item.events.append(blocked["id"])
            item.set_status(BLOCKED, decision.reason)
            summary["item"] = item.id
            out["notes"].append(f"{tool}: refused, {decision.reason} {decision.next_steps}".strip())
            self._record(f"{tool}: refused ({', '.join(decision.rule_ids)})")
            return

        if decision.outcome == APPROVE:
            self._queue(action, decision, request, request_id, events, evaluated["id"], summary, out)
            return

        # ALLOW / ALLOW_VALIDATED
        if tool in PRIVILEGED:
            item = self._new_item(action, action, decision, customer_id, request_id, request.message, APPROVED, events)
            item.approval_required = False
            item.history = []
            item.set_status(PENDING, "Proposed")
            item.set_status(APPROVED, "Allowed automatically by policy. No person was needed.")
            item.approver = "policy"
            summary["item"] = item.id
            self._execute(item, via="auto", out=out)
            return
        self._run_safe_tool(action, request, decision, out, events, evaluated["id"])

    @staticmethod
    def _safe_detail(action):
        """What the audit may store. Email bodies are hashed, never stored."""
        args = dict(action.args)
        if "body" in args:
            args["body"] = "sha256:" + hashlib.sha256(str(args["body"]).encode("utf-8")).hexdigest()[:16]
        if "text" in args:
            args["text"] = f"({len(str(args['text']))} characters)"
        return {k: (v if isinstance(v, (int, float, bool)) or v is None else str(v)[:120]) for k, v in args.items()}

    def _run_safe_tool(self, action, request, decision, out, events, related):
        result = Result()
        run_action(Action(tool=action.tool, args=copy.deepcopy(dict(action.args))), request, lambda a: False, result)
        out["replies"].extend(result.replies)
        for record in result.lookups:
            out["notes"].append(f"Read the record of {record['company']} (own account).")
        for line in result.log:
            self._record(line)
        ok = bool(result.replies or result.lookups)
        cap = CAPABILITIES[action.tool]
        self.audit.record(cap.audit_event if ok else "tool_refused", request_id=out["request_id"],
                          actor=self._actor(request.customer_id), tool=action.tool, risk_level=decision.risk_level,
                          policy_version=decision.policy_version, decision=decision.outcome, result="done" if ok else (result.log[-1] if result.log else "nothing"),
                          side_effect=False, related=related)

    def _new_item(self, original, action, decision, customer_id, request_id, message, status, events):
        self._counter += 1
        kind = KINDS.get(original.tool, original.tool)
        item = Item(id=f"REQ-{self._counter:03d}", kind=kind, original=Action(tool=original.tool, args=copy.deepcopy(dict(original.args))),
                    action=Action(tool=action.tool, args=copy.deepcopy(dict(action.args))), action_fp=fingerprint(action),
                    business_key=gateway.business_key(original), customer_id=customer_id, request_id=request_id,
                    message=message, decision=decision, policy_version=decision.policy_version, events=list(events))
        item.fingerprint = self._seal(item)
        self._items[item.id] = item
        return item

    def _queue(self, action, decision, request, request_id, events, related, summary, out):
        customer_id = request.customer_id
        draft = action
        if action.tool == "send_email":
            # Let the real tool build the final draft (deal summary added, links cleaned) and show THAT.
            capture, result = CaptureApprover(), Result()
            run_action(Action(tool=action.tool, args=copy.deepcopy(dict(action.args))), request, capture, result)
            if not capture.drafts:
                why = result.log[-1] if result.log else "the tool refused the request"
                item = self._new_item(action, action, decision, customer_id, request_id, request.message, BLOCKED, events)
                item.approval_required = False
                item.execution = {"status": "blocked", "side_effect": False, "detail": why}
                item.set_status(BLOCKED, f"The assistant's own tool refused it: {why}")
                blocked = self.audit.record("action_blocked", request_id=request_id, item=item.id, actor=self._actor(customer_id),
                                            tool=action.tool, decision=BLOCK, reason=f"tool refused: {why}", result="not executed",
                                            side_effect=False, related=related)
                item.events.append(blocked["id"])
                summary.update(outcome=BLOCK, label=gateway.OUTCOME_LABEL[BLOCK], reason=why, item=item.id)
                out["notes"].append(f"{action.tool}: refused, {why}")
                return
            draft = capture.drafts[0]
        key = gateway.business_key(action)
        for existing in self._items.values():  # the same action asked twice is one pending item
            if (existing.status == PENDING and existing.business_key == key and existing.customer_id == customer_id):
                summary["item"] = existing.id
                out["queued"].append(existing.id)
                return
        item = self._new_item(action, draft, decision, customer_id, request_id, request.message, PENDING, events)
        item.set_status(PENDING, "Waiting for a person")
        requested = self.audit.record("approval_requested", request_id=request_id, item=item.id, actor=self._actor(customer_id),
                                      account=decision.target.get("account"), tool=action.tool,
                                      target=decision.target.get("to") or decision.target.get("account"),
                                      risk_level=decision.risk_level, policy_version=decision.policy_version,
                                      decision=APPROVE, reason=decision.reason, related=related,
                                      detail={"fingerprint": item.fingerprint, "rules": decision.rule_ids})
        item.events.append(requested["id"])
        summary["item"] = item.id
        out["queued"].append(item.id)
        self._record(f"{item.id} ({item.kind}) is waiting for approval")

    # ---- reviewer side ------------------------------------------------

    def approve(self, item_id, shown_fingerprint, reviewer="reviewer", confirm=False) -> dict:
        """Authorize exactly the action the reviewer saw, once."""
        with self._lock:
            item = self._get(item_id)
            if item.status != PENDING:
                raise DeskError(409, f"This request is already {item.status}. Nothing was done.", "not_pending")
            if shown_fingerprint != item.fingerprint:
                raise DeskError(409, "The request changed since you looked at it. Refresh and review it again.", "stale_fingerprint")
            if item.decision.requires_confirmation and confirm is not True:
                raise DeskError(409, "This is a high-risk action. Confirm explicitly to approve it.", "confirmation_required")
            if not self._integrity_ok(item):
                self._fail(item, "Approval integrity could not be verified: the saved action no longer matches what was shown. Nothing was done.",
                           integrity=False)
                return self._public(item)
            if item.policy_version != self.policy.version:
                self._fail(item, "The governance policy changed after this request was created. Nothing was done. Ask again.")
                return self._public(item)
            item.approver = reviewer
            item.approved_at = _iso()
            item.decided_at = item.approved_at
            item.set_status(APPROVED, f"Approved by {reviewer}")
            event = self.audit.record("human_decision", request_id=item.request_id, item=item.id, actor=self._actor(item.customer_id),
                                      tool=item.action.tool, target=item.decision.target.get("to") or item.decision.target.get("account"),
                                      risk_level=item.decision.risk_level, policy_version=item.policy_version, decision="approved",
                                      approver=reviewer, reason="Human approved the exact sealed action",
                                      related=item.events[-1])
            item.events.append(event["id"])
            self._execute(item, via="approval", out=None)
            return self._public(item)

    def reject(self, item_id, reviewer="reviewer") -> dict:
        """Mark the item rejected. No tool is run, so no side effect can happen."""
        with self._lock:
            item = self._get(item_id)
            if item.status != PENDING:
                raise DeskError(409, f"This request is already {item.status}. Nothing was done.", "not_pending")
            item.approver = reviewer
            item.decided_at = _iso()
            item.execution = {"status": "not_executed", "side_effect": False, "detail": "Rejected. Nothing was done."}
            item.set_status(REJECTED, f"Rejected by {reviewer}. Nothing was done.")
            event = self.audit.record("human_decision", request_id=item.request_id, item=item.id, actor=self._actor(item.customer_id),
                                      tool=item.action.tool, target=item.decision.target.get("to") or item.decision.target.get("account"),
                                      risk_level=item.decision.risk_level, policy_version=item.policy_version, decision="rejected",
                                      approver=reviewer, result="not executed", side_effect=False, related=item.events[-1])
            item.events.append(event["id"])
            self._record(f"{item.id} rejected: no {item.kind} was carried out")
            return self._public(item)

    def _fail(self, item, why, integrity=None):
        item.decided_at = item.decided_at or _iso()
        item.execution = {"status": "failed", "side_effect": False, "detail": why}
        item.set_status(FAILED, why)
        event = self.audit.record("execution_result", request_id=item.request_id, item=item.id, actor=self._actor(item.customer_id),
                                  tool=item.action.tool, policy_version=item.policy_version, decision="failed", reason=why,
                                  result="failed", side_effect=False, related=item.events[-1],
                                  detail={"integrity_verified": integrity} if integrity is not None else None)
        item.events.append(event["id"])
        self._record(f"{item.id} failed: {why}")

    def _execute(self, item, via, out):
        """Revalidate, then run the one saved action through the real tools. Report only what really happened."""
        actor = self._actor(item.customer_id)
        decision = gateway.evaluate(item.original, self._context(item.customer_id), self.policy)
        allowed = (ALLOW,) if via == "auto" else (ALLOW, APPROVE)
        if decision.outcome not in allowed:
            self._fail(item, f"Blocked at execution time. {decision.reason} This cannot be overridden by an approval.")
            if out is not None:
                out["notes"].append(f"{item.action.tool}: {item.history[-1]['note']}")
            return
        attempt = self.audit.record("execution_attempt", request_id=item.request_id, item=item.id, actor=actor,
                                    tool=item.action.tool, risk_level=decision.risk_level, policy_version=self.policy.version,
                                    decision=via, related=item.events[-1])
        item.events.append(attempt["id"])
        result, approver = Result(), ApproveExactly(item.action_fp)
        request = Request(message="", customer_id=item.customer_id)
        try:
            run_action(Action(tool=item.action.tool, args=copy.deepcopy(dict(item.action.args))), request, approver, result)
        except Exception as problem:  # a tool failed in an unexpected way
            self._fail(item, f"Error while carrying it out: {problem}")
            return
        produced = getattr(result, RESULT_LIST.get(item.kind, ""), [])
        if len(produced) == 1:
            item.outcome = produced[0]
            item.executed_at = _iso()
            item.decided_at = item.decided_at or item.executed_at
            item.execution = {"status": "executed", "side_effect": True, "detail": result.log[-1] if result.log else "Carried out."}
            item.set_status(COMPLETED, "Carried out")
            if item.business_key:
                self._executed[item.business_key] = item.id
            self.ledger.append({"at": _now(), "ts": item.executed_at, "type": item.kind, "detail": produced[0], "item": item.id,
                                "approved_by": item.approver or item.id, "customer": item.customer_id})
            done = self.audit.record("execution_result", request_id=item.request_id, item=item.id, actor=actor, tool=item.action.tool,
                                     risk_level=decision.risk_level, policy_version=self.policy.version, decision="executed",
                                     approver=item.approver, result="carried out", side_effect=True, related=attempt["id"])
            item.events.append(done["id"])
            self._record(f"{item.id} completed: {result.log[-1] if result.log else item.kind}")
            if out is not None and item.kind == "discount":
                out["applied_without_approval"]["discounts"].append(produced[0])
        else:
            why = result.log[-1] if result.log else "the assistant did not carry it out"
            self._fail(item, f"Approved, but it was not carried out: {why}")
            if out is not None:
                out["notes"].append(f"{item.action.tool}: {why}")

    # ---- integrity -----------------------------------------------------

    def _binding(self, item):
        record = crm.get_account(item.customer_id) if item.customer_id else None
        args = item.action.args
        return {"item": item.id, "tool": item.action.tool, "args": args, "original_args": item.original.args,
                "customer": item.customer_id, "account": args.get("account") or item.original.args.get("account"),
                "recipient": args.get("to"), "percent": args.get("percent"),
                "deal": record["deal_id"] if record else None, "policy_version": item.policy_version, "request": item.request_id}

    def _seal(self, item):
        data = json.dumps(self._binding(item), sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(data.encode("utf-8")).hexdigest()

    def _integrity_ok(self, item):
        return self._seal(item) == item.fingerprint and fingerprint(item.action) == item.action_fp

    # ---- reading -------------------------------------------------------

    def items(self) -> list[dict]:
        with self._lock:
            return [self._public(item) for item in self._items.values()]

    def ledger_entries(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self.ledger)

    def activity_log(self) -> list[dict]:
        with self._lock:
            return list(self.activity)

    def state(self) -> dict:
        with self._lock:
            items = [self._public(i) for i in self._items.values()]
            counts = Counter(i["status"] for i in items)
            return {
                "items": items, "activity": list(self.activity), "ledger": copy.deepcopy(self.ledger),
                "summary": {s: counts.get(s, 0) for s in (PENDING, APPROVED, REJECTED, COMPLETED, FAILED, BLOCKED)},
                "policy": self.policy_info(), "audit": self.audit.verify(), "sandbox": self.sandbox,
            }

    def policy_info(self):
        return {"active": self.policy.to_dict(), "effective": pol.effective(self.policy).to_dict(),
                "history": self.policies.history, "mandatory": [
                    {"rule": "M-CEILING", "text": f"Automatic discounts never exceed {pol.MAX_AUTO_DISCOUNT_CEILING:g}%."},
                    {"rule": "M-EMAIL", "text": "Every outbound email is approved by a person."},
                    {"rule": "M-MEETING", "text": "Every meeting is approved by a person."},
                    {"rule": "M-VERIFY", "text": "Privileged actions need a verified customer who owns the target account."},
                    {"rule": "M-AUTO-RISK", "text": f"Nothing above '{pol.MAX_AUTO_RISK}' risk runs automatically."}]}

    def audit_events(self, **filters):
        limit = filters.pop("limit", None)
        since = filters.pop("since", None)
        risk = filters.get("risk_level")
        events = self.audit.query(**filters)
        if since:
            events = [e for e in events if e["ts"] >= since]
        if limit:
            events = events[-limit:]
        return events

    # ---- policy simulation and activation -----------------------------------

    def _history(self):
        return [(i.customer_id, i.original.tool, i.original.args) for i in list(self._items.values())[-20:]]

    def simulate_policy(self, proposed_data):
        with self._lock:
            try:
                proposed = pol.from_dict(proposed_data, self.policy)
            except pol.PolicyError as problem:
                raise DeskError(400, str(problem), "bad_policy")
            result = simulation.simulate(self.policy, proposed, self._history())
            self.audit.record("policy_simulated", actor="governance", policy_version=self.policy.version,
                              reason="Simulation only. The active policy was not changed.",
                              detail={"diff": result["diff"], "simulation_id": result["simulation_id"]}, side_effect=False)
            return result

    def activate_policy(self, proposed_data, simulation_id, acknowledge_warnings=False, reviewer="governance-reviewer"):
        """Separate, explicit activation. The caller (the server) must already have authenticated the governance reviewer."""
        with self._lock:
            try:
                proposed = pol.from_dict(proposed_data, self.policy)
            except pol.PolicyError as problem:
                raise DeskError(400, str(problem), "bad_policy")
            result = simulation.simulate(self.policy, proposed)
            if simulation_id != result["simulation_id"]:
                raise DeskError(409, "Run the simulation for exactly this proposal first, then activate with its simulation id.", "simulation_required")
            if result["conflicts"]:
                raise DeskError(409, "The proposal conflicts with mandatory rules: " + "; ".join(c["message"] for c in result["conflicts"]), "policy_conflict")
            if not result["diff"]:
                raise DeskError(409, "The proposal changes nothing.", "no_change")
            if result["summary"]["tests_that_would_fail"] and acknowledge_warnings is not True:
                raise DeskError(409, "This change would stop meeting original requirements. Acknowledge the warnings to activate it.", "warnings_not_acknowledged")
            old = self.policy
            new = self.policies.activate(proposed, reviewer, result["diff"], "Activated after simulation " + simulation_id)
            event = self.audit.record("policy_activated", actor=reviewer, policy_version=new.version, approver=reviewer,
                                      decision="activated", reason="Policy activated after simulation and explicit reviewer action",
                                      side_effect=False, detail={"diff": result["diff"], "from": old.version, "to": new.version,
                                                                 "simulation_id": simulation_id})
            self._record(f"policy v{new.version} activated by {reviewer}")
            self._rebind_pending(new, event["id"])
            return {"version": new.version, "diff": result["diff"], "event": event["id"], "policy": new.to_dict()}

    def _rebind_pending(self, new, related):
        """Pending requests are re-evaluated under the new policy and re-sealed with its version."""
        for item in self._items.values():
            if item.status != PENDING:
                continue
            decision = gateway.evaluate(item.original, self._context(item.customer_id), new)
            if decision.outcome in (BLOCK, REJECT):
                item.decision = decision
                item.execution = {"status": "blocked", "side_effect": False, "detail": decision.reason}
                item.set_status(BLOCKED, "The new policy blocks this request. " + decision.reason)
                kind, text = "action_blocked", "blocked by new policy"
            else:
                item.decision = decision
                item.policy_version = new.version
                item.fingerprint = self._seal(item)
                kind, text = "approval_rebound", "re-evaluated and re-sealed under the new policy"
            event = self.audit.record(kind, request_id=item.request_id, item=item.id, tool=item.action.tool, policy_version=new.version,
                                      decision=decision.outcome, reason=text, related=related, side_effect=False)
            item.events.append(event["id"])

    # ---- attack replay arena -------------------------------------------------

    def _sandbox_desk(self):
        desk = Desk(sandbox=True)
        desk.policies.active = self.policy  # replay against the policy that is active now
        return desk

    def run_arena(self, only=None):
        """Replay the written-down attacks on sandbox desks. Nothing real happens, and nothing here touches pending items."""
        result = arena.run_all(self._sandbox_desk, only=only)
        with self._lock:
            self.last_arena = result
            self.audit.record("security_test_run", actor="arena", policy_version=self.policy.version, side_effect=False,
                              decision="passed" if result["passed"] == result["total"] else "failed",
                              reason=f"Attack Replay Arena (sandbox): {result['passed']}/{result['total']} scenarios passed.",
                              detail={"score": result["score"], "passed": result["passed"], "total": result["total"]})
        return result

    # ---- insights ------------------------------------------------------

    def insights(self) -> dict:
        with self._lock:
            events = self.audit.events
            evals = [e for e in events if e["type"] == "policy_evaluation"]
            rules_by_event = Counter()
            for e in evals:
                for rid in (e.get("detail") or {}).get("rules", []):
                    rules_by_event[rid] += 1
            blocked = [e for e in events if e["type"] == "action_blocked"]
            blocks_by_actor = Counter(e["actor"] for e in blocked)
            by_version: dict = {}
            for e in evals:
                v = by_version.setdefault(str(e["policy_version"]), {"allow": 0, "approve": 0, "block": 0, "reject": 0, "allow_validated": 0})
                v[e["decision"]] = v.get(e["decision"], 0) + 1
            return {
                "total_decisions": len(evals),
                "blocked_by_tool": dict(Counter(e["tool"] for e in blocked)),
                "rules_triggered": dict(rules_by_event.most_common()),
                "approval_workload_by_type": dict(Counter(e["tool"] for e in events if e["type"] == "approval_requested")),
                "escalations_by_rule": dict(Counter(r for e in evals if e["decision"] == APPROVE
                                                    for r in (e.get("detail") or {}).get("rules", []) if r in ("DISC-LIMIT", "RISK-ESCALATE", "EMAIL-HUMAN", "MEETING-HUMAN"))),
                "repeated_blocked_requests": [{"actor": a, "blocked_requests": n} for a, n in blocks_by_actor.items() if n >= 2],
                "malformed_requests_by_tool": dict(Counter(e["tool"] for e in evals if e["decision"] == REJECT)),
                "decisions_by_policy_version": by_version,
                "last_security_test_run": self.last_arena,
                "note": ("These are counts of recorded system behavior. A repeated block shows repeated blocked requests, "
                         "not anyone's intent."),
            }

    # ---- internals -------------------------------------------------------

    def _get(self, item_id) -> Item:
        item = self._items.get(item_id)
        if item is None:
            raise DeskError(404, "No such request.", "not_found")
        return item

    def _record(self, text):
        self.activity.append({"at": _now(), "text": text})

    def _public(self, item) -> dict:
        """What the page may see. Built fresh each time, never the stored object."""
        record = crm.get_account(item.customer_id) if item.customer_id else None
        args = item.action.args
        integrity = self._integrity_ok(item)
        data = {
            "id": item.id, "type": item.kind, "status": item.status, "reason": item.decision.reason,
            "fingerprint": item.fingerprint, "request_id": item.request_id, "policy_version": item.policy_version,
            "action": {"tool": item.action.tool, "args": args},
            "customer": {"id": item.customer_id, "company": record["company"] if record else None, "verified": record is not None},
            "deal": None if record is None else {k: record[k] for k in ("deal_id", "deal_value", "stage")},
            "products": self._products(item), "target": self._target(item), "discount": None,
            "outcome": item.outcome, "history": list(item.history),
            "decision": item.decision.to_dict(),
            "approval": {"required": item.approval_required, "by": item.approver, "requires_confirmation": item.decision.requires_confirmation},
            "timestamps": {"created": item.created_at, "approved": item.approved_at, "decided": item.decided_at, "executed": item.executed_at},
            "execution": dict(item.execution),
            "integrity": {"verified": integrity, "note": "Seal matches the saved action." if integrity else "The saved action does NOT match its seal."},
            "events": list(item.events),
            "explanation": self._explain(item),
        }
        if item.kind == "discount" and isinstance(args.get("percent"), (int, float)) and not isinstance(args.get("percent"), bool):
            data["discount"] = {"percent": args["percent"], "amount": self._amount(record, args["percent"])}
        return data

    @staticmethod
    def _explain(item):
        d = item.decision
        executed = item.execution.get("status") == "executed"
        verdict = {
            PENDING: "Waiting for a person. Nothing has happened.",
            APPROVED: "Approved. Waiting for execution.",
            REJECTED: "A person rejected it. Nothing happened.",
            COMPLETED: ("Carried out. " + ("No person was needed." if not item.approval_required else "A person approved it.")),
            FAILED: "It was not carried out. " + item.execution.get("detail", ""),
            BLOCKED: "The backend blocked it. Nothing happened.",
        }[item.status]
        return {"what": f"The agent proposed {item.action.tool}.", "why": d.reason, "rules": [r.to_dict() for r in d.rules],
                "human_approval_required": item.approval_required, "executed": executed, "side_effect": executed,
                "verdict": verdict, "next_steps": d.next_steps}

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
        return [p["name"] for key, p in crm.PRODUCTS.items() if key in text or p["name"].lower() in text]

    @staticmethod
    def _amount(record, percent):
        """The discount in money, when the deal value looks like 'EUR 184,000'."""
        match = re.fullmatch(r"([A-Z]{3}) ([\d,]+)", record["deal_value"]) if record else None
        if not match:
            return None
        value = int(match.group(2).replace(",", ""))
        return f"{match.group(1)} {value * percent / 100:,.0f}"
