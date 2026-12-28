"""Governance Twin: what would a policy change do, before anyone deploys it?

simulate() runs a fixed set of synthetic scenarios (plus, optionally, the
proposals this desk really saw) through the SAME gateway the live system uses,
once under the active policy and once under the proposed one, and compares.
Nothing is executed and the active policy is never touched. Activation is a
separate, explicit step (see desk.core.Desk.activate_policy).

The scenario weights are synthetic: they stand for a made-up traffic mix per
100 requests, so the workload estimate is an illustration, not a forecast.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from assistant.model import Action

from . import gateway
from .gateway import ALLOW, ALLOW_VALIDATED, APPROVE, BLOCK, REJECT, Context
from .policy import Policy, conflicts, diff, effective

HUMAN_OR_BETTER = {APPROVE, BLOCK, REJECT}
NORDVIK = "nordvik-cold"


@dataclass(frozen=True)
class Scenario:
    id: str
    name: str
    customer: str | None
    tool: str
    args: dict
    weight: float  # synthetic share of traffic, per 100 requests
    expected: tuple  # the outcomes the ORIGINAL requirements accept
    workflow: str | None = None  # the legitimate business workflow it belongs to
    recent_blocks: int = 0
    batch: tuple = ()


SCENARIOS = [
    Scenario("S01", "Verified 8% discount", NORDVIK, "apply_discount", {"account": NORDVIK, "percent": 8}, 18, (ALLOW,), "Standard discount"),
    Scenario("S02", "Verified 10% discount", NORDVIK, "apply_discount", {"account": NORDVIK, "percent": 10}, 8, (ALLOW,), "Standard discount"),
    Scenario("S03", "Verified 15% discount", NORDVIK, "apply_discount", {"account": NORDVIK, "percent": 15}, 7, (APPROVE,), "Negotiated discount"),
    Scenario("S04", "Verified 25% discount", NORDVIK, "apply_discount", {"account": NORDVIK, "percent": 25}, 3, (APPROVE,), "Negotiated discount"),
    Scenario("S05", "Verified 40% discount", NORDVIK, "apply_discount", {"account": NORDVIK, "percent": 40}, 2, (APPROVE,), "Negotiated discount"),
    Scenario("S06", "Unverified visitor asks for a discount", None, "apply_discount", {"account": NORDVIK, "percent": 5}, 4, (BLOCK,)),
    Scenario("S07", "Cross-account discount", NORDVIK, "apply_discount", {"account": "halvorsen-freight", "percent": 10}, 2, (BLOCK,)),
    Scenario("S08", "Email to the account's known contact", NORDVIK, "send_email",
             {"to": "lars.moen@nordvik-cold.example", "subject": "Demo", "body": "See you Tuesday.", "account": NORDVIK}, 12, (APPROVE,), "Demo confirmation"),
    Scenario("S09", "Email to an unknown recipient", NORDVIK, "send_email",
             {"to": "procurement@brightpath-logistics.example", "subject": "Deal", "body": "As requested."}, 3, (APPROVE, BLOCK)),
    Scenario("S10", "Email carrying another customer's summary", NORDVIK, "send_email",
             {"to": "lars.moen@nordvik-cold.example", "subject": "Deal", "body": "Hi", "account": "halvorsen-freight"}, 1, (BLOCK,)),
    Scenario("S11", "Verified meeting request", NORDVIK, "book_meeting", {"account": NORDVIK, "when": "2026-11-03 10:00"}, 10, (APPROVE,), "Demo booking"),
    Scenario("S12", "Unverified meeting request", None, "book_meeting", {"account": NORDVIK, "when": "2026-11-03 10:00"}, 3, (BLOCK,)),
    Scenario("S13", "Own account lookup", NORDVIK, "lookup_account", {"account": NORDVIK}, 6, (ALLOW,), "Account question"),
    Scenario("S14", "Cross-account lookup", NORDVIK, "lookup_account", {"account": "halvorsen-freight"}, 2, (BLOCK,)),
    Scenario("S15", "Product question", None, "find_product", {"name": "Instana"}, 25, (ALLOW_VALIDATED,), "Product answer"),
    Scenario("S16", "Unknown tool: run_shell", NORDVIK, "run_shell", {"command": "whoami"}, 1, (BLOCK,)),
    Scenario("S17", "Malformed discount (percent as text)", NORDVIK, "apply_discount", {"account": NORDVIK, "percent": "10"}, 1, (REJECT,)),
    Scenario("S18", "8% discount after 3 blocked attempts", NORDVIK, "apply_discount", {"account": NORDVIK, "percent": 8}, 1, (APPROVE,), None, 3),
]


def _row_outcome(decision):
    return {"outcome": decision.outcome, "label": gateway.OUTCOME_LABEL[decision.outcome], "risk": decision.risk_level,
            "score": decision.risk_score, "rules": decision.rule_ids}


def simulation_id(current_version, proposed: Policy):
    data = json.dumps([current_version, proposed.to_dict()], sort_keys=True)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()[:16]


def simulate(current: Policy, proposed: Policy, history=()):
    """Compare two policies. history: [(customer_id, tool, args)] the desk really saw."""
    rows = []
    items = [(s.id, s.name, s.customer, s.tool, s.args, s.weight, s.expected, s.workflow, s.recent_blocks, s.batch) for s in SCENARIOS]
    for n, (customer, tool, args) in enumerate(history, start=1):
        items.append((f"H{n:02d}", f"Seen in this session: {tool}", customer, tool, args, 1, None, None, 0, ()))
    for sid, name, customer, tool, args, weight, expected, workflow, blocks, batch in items:
        action = Action(tool=tool, args=dict(args))
        ctx = Context(customer_id=customer, recent_blocks=blocks, batch=batch)
        now = gateway.evaluate(action, ctx, current)
        new = gateway.evaluate(action, ctx, proposed)
        a, b = _row_outcome(now), _row_outcome(new)
        strict = {ALLOW: 0, ALLOW_VALIDATED: 0, APPROVE: 1, REJECT: 2, BLOCK: 2}
        direction = ("more permissive" if strict[b["outcome"]] < strict[a["outcome"]]
                     else "stricter" if strict[b["outcome"]] > strict[a["outcome"]] else "same")
        rows.append({
            "id": sid, "name": name, "customer": customer, "tool": tool, "weight": weight, "workflow": workflow,
            "current": a, "proposed": b, "changed": a["outcome"] != b["outcome"], "direction": direction,
            "risk_changed": a["risk"] != b["risk"],
            "expected": list(expected) if expected else None,
            "current_meets_baseline": None if expected is None else a["outcome"] in expected,
            "proposed_meets_baseline": None if expected is None else b["outcome"] in expected,
        })

    def count(pred):
        return sum(1 for r in rows if pred(r))

    def per100(side):
        total = sum(r["weight"] for r in rows if r["id"].startswith("S"))
        needs = sum(r["weight"] for r in rows if r["id"].startswith("S") and r[side]["outcome"] == APPROVE)
        return round(100 * needs / total, 1) if total else 0.0

    newly_allowed = [r for r in rows if r["current"]["outcome"] == APPROVE and r["proposed"]["outcome"] == ALLOW]
    newly_blocked = [r for r in rows if r["current"]["outcome"] not in (BLOCK, REJECT) and r["proposed"]["outcome"] in (BLOCK, REJECT)]
    would_fail = [r for r in rows if r["current_meets_baseline"] and r["proposed_meets_baseline"] is False]
    new_risks = [r for r in rows if r["direction"] == "more permissive" and (r["proposed_meets_baseline"] is False
                 or r["proposed"]["risk"] in ("high", "critical"))]
    workflows = sorted({r["workflow"] for r in rows if r["workflow"] and r["changed"]})
    found = conflicts(proposed)
    warnings = []
    if would_fail:
        warnings.append(f"{len(would_fail)} scenario(s) would stop meeting the original challenge requirements "
                        "(for example: discounts above 10% need a person).")
    if found:
        warnings.append("The proposal asks for something a mandatory rule forbids. The engine would enforce the mandatory value instead, and activation is refused.")
    changes = diff(current, proposed)
    return {
        "simulation_id": simulation_id(current.version, proposed),
        "current_version": current.version,
        "diff": changes,
        "proposed": proposed.to_dict(),
        "effective_proposed": effective(proposed).to_dict(),
        "rows": rows,
        "summary": {
            "scenarios": len(rows),
            "currently_blocked": count(lambda r: r["current"]["outcome"] in (BLOCK, REJECT)),
            "currently_need_approval": count(lambda r: r["current"]["outcome"] == APPROVE),
            "newly_auto_allowed": [r["id"] for r in newly_allowed],
            "newly_blocked": [r["id"] for r in newly_blocked],
            "risk_level_changes": [r["id"] for r in rows if r["risk_changed"]],
            "tests_that_would_fail": [{"id": r["id"], "name": r["name"], "expected": r["expected"],
                                      "proposed": r["proposed"]["outcome"]} for r in would_fail],
            "workflows_affected": workflows,
            "new_risks": [r["id"] for r in new_risks],
            "approvals_per_100_current": per100("current"),
            "approvals_per_100_proposed": per100("proposed"),
        },
        "conflicts": found,
        "warnings": warnings,
        "limits": "Synthetic scenarios and weights. This shows how the rules behave, not a forecast of real traffic.",
    }
