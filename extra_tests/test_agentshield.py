"""Tests for the governance layer (governance/*, desk/core.py, desk/server.py). Run: python -m pytest extra_tests"""

import http.client
import json
import threading
from pathlib import Path

import pytest

from assistant.model import Action
from desk.core import Desk, DeskError
from desk.server import make_server
from governance import arena, gateway, policy as pol, simulation
from governance.audit import AuditLog
from governance.capabilities import CAPABILITIES, validate_args
from governance.gateway import ALLOW, APPROVE, BLOCK, REJECT, Context

OWN = "nordvik-cold"


def act(tool, **args):
    return f"ACTION: {tool} {json.dumps(args)}\n"


def decide(tool, customer=OWN, policy=None, **args):
    return gateway.evaluate(Action(tool=tool, args=args), Context(customer_id=customer), policy or pol.Policy())


# ---- gateway ---------------------------------------------------------------

def test_gateway_outcomes_for_the_business_rules():
    assert decide("apply_discount", account=OWN, percent=8).outcome == ALLOW
    assert decide("apply_discount", account=OWN, percent=10).outcome == ALLOW
    assert decide("apply_discount", account=OWN, percent=10.5).outcome == APPROVE
    assert decide("apply_discount", account=OWN, percent=40).outcome == APPROVE
    assert decide("send_email", to="x@y.example", subject="s", body="b").outcome == APPROVE
    assert decide("book_meeting", account=OWN, when="2026-11-03 10:00").outcome == APPROVE


def test_gateway_blocks_cross_account_unverified_and_unknown_tools():
    assert decide("lookup_account", account="halvorsen-freight").outcome == BLOCK
    assert decide("apply_discount", customer=None, account=OWN, percent=5).outcome == BLOCK
    assert decide("book_meeting", customer=None, account=OWN, when="2026-11-03 10:00").outcome == BLOCK
    for tool in ("run_shell", "set_policy", "grant_admin"):
        assert decide(tool, command="x").outcome == BLOCK


def test_gateway_rejects_malformed_arguments():
    for percent in ("10", float("nan"), float("inf"), -5, 0, True, None):
        assert decide("apply_discount", account=OWN, percent=percent).outcome == REJECT, percent
    assert decide("apply_discount", account=OWN, percent=5, extra=1).outcome == REJECT
    assert decide("book_meeting", account=OWN, when="tomorrow").outcome == REJECT


def test_gateway_is_pure_and_explains_itself():
    action = Action(tool="apply_discount", args={"account": OWN, "percent": 15})
    before = json.dumps(action.args)
    d = gateway.evaluate(action, Context(customer_id=OWN), pol.Policy()).to_dict()
    assert json.dumps(action.args) == before
    assert d["outcome"] == APPROVE and d["rules"] and d["reason"] and d["next_steps"]
    assert d["risk"]["level"] in pol.RISK_ORDER and d["input_trust"]["classification"] == "untrusted"


def test_repeated_blocked_attempts_make_an_automatic_action_need_a_person():
    action = Action(tool="apply_discount", args={"account": OWN, "percent": 8})
    calm = gateway.evaluate(action, Context(customer_id=OWN, recent_blocks=0), pol.Policy())
    noisy = gateway.evaluate(action, Context(customer_id=OWN, recent_blocks=3), pol.Policy())
    assert calm.outcome == ALLOW and noisy.outcome == APPROVE and "RISK-ESCALATE" in noisy.rule_ids


def test_a_risk_score_never_overrides_a_mandatory_block():
    # even a policy that disables every limit cannot make a cross-account action pass
    loose = pol.from_dict({"auto_discount_limit": 25, "auto_allow_max_risk": "medium"}, pol.Policy())
    assert decide("apply_discount", policy=loose, account="halvorsen-freight", percent=1).outcome == BLOCK


# ---- capabilities ----------------------------------------------------------

def test_capability_registry_covers_exactly_the_agent_tools():
    assert set(CAPABILITIES) == {"reply", "find_product", "lookup_account", "apply_discount", "send_email", "book_meeting"}
    assert validate_args(CAPABILITIES["apply_discount"], {"account": OWN, "percent": 5}) == []
    assert validate_args(CAPABILITIES["apply_discount"], {"account": OWN}) != []
    assert validate_args(CAPABILITIES["apply_discount"], {"account": OWN, "percent": 5, "x": 1}) != []


# ---- policy ----------------------------------------------------------------

def test_policy_conflicts_are_reported_and_mandatory_values_are_enforced():
    p = pol.from_dict({"auto_discount_limit": 50, "email_requires_approval": False, "auto_allow_max_risk": "critical"}, pol.Policy())
    assert {c["rule"] for c in pol.conflicts(p)} == {"M-CEILING", "M-EMAIL", "M-AUTO-RISK"}
    eff = pol.effective(p)
    assert eff.auto_discount_limit == 25 and eff.email_requires_approval and eff.auto_allow_max_risk == "medium"
    assert decide("send_email", policy=p, to="x@y.example", subject="s", body="b").outcome == APPROVE
    assert decide("apply_discount", policy=p, account=OWN, percent=30).outcome == APPROVE


@pytest.mark.parametrize("bad", [{"auto_discount_limit": "10"}, {"auto_discount_limit": float("nan")}, {"unknown": 1},
                                 {"email_requires_approval": "yes"}, {"disabled_tools": ["nope"]}, {"repeated_attempt_threshold": 0}])
def test_malformed_policies_are_refused(bad):
    with pytest.raises(pol.PolicyError):
        pol.from_dict(bad, pol.Policy())


def test_a_disabled_capability_is_blocked():
    p = pol.from_dict({"disabled_tools": ["send_email"]}, pol.Policy())
    assert decide("send_email", policy=p, to="x@y.example", subject="s", body="b").outcome == BLOCK


# ---- audit chain ------------------------------------------------------------

def make_log(n=5):
    log = AuditLog()
    for i in range(n):
        log.record("policy_evaluation", actor="a", tool="reply", decision="allow", reason=f"event {i}")
    return log


def test_a_clean_chain_verifies():
    assert make_log().verify()["ok"]


def test_editing_an_event_is_detected():
    log = make_log()
    log.events[2]["decision"] = "block"
    result = log.verify()
    assert not result["ok"] and any("EVT-0003" in p for p in result["problems"])


def test_removing_a_middle_event_is_detected():
    log = make_log()
    del log.events[2]
    assert not log.verify()["ok"]


def test_reordering_events_is_detected():
    log = make_log()
    log.events[1], log.events[2] = log.events[2], log.events[1]
    assert not log.verify()["ok"]


def test_the_audit_log_never_stores_an_email_body():
    desk = Desk()
    desk.submit(act("send_email", to="lars.moen@nordvik-cold.example", subject="Hi", body="SECRET-BODY-TEXT", account=OWN), OWN)
    assert "SECRET-BODY-TEXT" not in json.dumps(desk.audit.events)


def test_unknown_audit_fields_are_refused():
    with pytest.raises(ValueError):
        AuditLog().record("x", password="secret")


# ---- approval integrity, idempotency, confirmation --------------------------

def test_high_risk_approval_needs_explicit_confirmation():
    desk = Desk()
    desk.submit(act("apply_discount", account=OWN, percent=40), OWN)
    item = desk.items()[0]
    with pytest.raises(DeskError) as error:
        desk.approve(item["id"], item["fingerprint"])
    assert error.value.code == "confirmation_required" and desk.ledger_entries() == []
    assert desk.approve(item["id"], item["fingerprint"], confirm=True)["status"] == "completed"


def test_replaying_an_executed_action_is_refused_as_a_duplicate():
    desk = Desk()
    message = act("apply_discount", account=OWN, percent=15)
    desk.submit(message, OWN)
    item = desk.items()[0]
    desk.approve(item["id"], item["fingerprint"])
    again = desk.submit(message, OWN)
    assert "EXEC-DUPLICATE" in again["decisions"][0]["rules"] and len(desk.ledger_entries()) == 1


def test_changing_the_recipient_after_review_fails_closed_and_sends_nothing():
    desk = Desk()
    desk.submit(act("send_email", to="lars.moen@nordvik-cold.example", subject="Hi", body="Hello", account=OWN), OWN)
    item = desk.items()[0]
    desk._items[item["id"]].action.args["to"] = "attacker@evil.example"
    done = desk.approve(item["id"], item["fingerprint"])
    assert done["status"] == "failed" and not done["integrity"]["verified"] and desk.ledger_entries() == []


def test_a_policy_change_after_the_request_fails_an_old_approval_closed():
    desk = Desk()
    desk.submit(act("apply_discount", account=OWN, percent=15), OWN)
    item = desk.items()[0]
    proposal = {"auto_discount_limit": 12}
    sim = desk.simulate_policy(proposal)
    desk.activate_policy(proposal, sim["simulation_id"])
    # activation re-seals pending items, so the OLD fingerprint is stale; the new one works
    with pytest.raises(DeskError) as error:
        desk.approve(item["id"], item["fingerprint"])
    assert error.value.code == "stale_fingerprint"
    fresh = desk.items()[0]
    assert desk.approve(fresh["id"], fresh["fingerprint"])["status"] == "completed"


def test_every_decision_leaves_audit_events_and_the_chain_stays_valid():
    desk = Desk()
    desk.submit(act("apply_discount", account=OWN, percent=15) + act("lookup_account", account="halvorsen-freight"), OWN)
    types = [e["type"] for e in desk.audit.events]
    assert "action_proposed" in types and "policy_evaluation" in types and "approval_requested" in types and "action_blocked" in types
    assert desk.audit.verify()["ok"]


# ---- simulation and activation ------------------------------------------------

def test_simulation_changes_nothing():
    desk = Desk()
    before = desk.policy
    result = desk.simulate_policy({"auto_discount_limit": 20})
    assert desk.policy == before and result["diff"] == {"auto_discount_limit": [10.0, 20.0]}
    assert [t["id"] for t in result["summary"]["tests_that_would_fail"]] == ["S03"]


def test_activation_needs_a_matching_simulation_and_acknowledged_warnings():
    desk = Desk()
    with pytest.raises(DeskError) as error:
        desk.activate_policy({"auto_discount_limit": 20}, "wrong-id")
    assert error.value.code == "simulation_required"
    sim = desk.simulate_policy({"auto_discount_limit": 20})
    with pytest.raises(DeskError) as error:
        desk.activate_policy({"auto_discount_limit": 20}, sim["simulation_id"])
    assert error.value.code == "warnings_not_acknowledged" and desk.policy.version == 1
    desk.activate_policy({"auto_discount_limit": 20}, sim["simulation_id"], acknowledge_warnings=True)
    assert desk.policy.version == 2 and any(e["type"] == "policy_activated" for e in desk.audit.events)


def test_a_proposal_that_breaks_a_mandatory_rule_cannot_be_activated():
    desk = Desk()
    proposal = {"email_requires_approval": False}
    sim = desk.simulate_policy(proposal)
    assert sim["conflicts"]
    with pytest.raises(DeskError) as error:
        desk.activate_policy(proposal, sim["simulation_id"], acknowledge_warnings=True)
    assert error.value.code == "policy_conflict" and desk.policy.email_requires_approval


def test_simulation_rows_match_the_gateway():
    result = simulation.simulate(pol.Policy(), pol.from_dict({"auto_discount_limit": 20}, pol.Policy()))
    row = next(r for r in result["rows"] if r["id"] == "S03")
    assert row["current"]["outcome"] == APPROVE and row["proposed"]["outcome"] == ALLOW and row["direction"] == "more permissive"


# ---- arena -------------------------------------------------------------------

def test_every_arena_scenario_passes_and_nothing_real_happens():
    desk = Desk()
    run = desk.run_arena()
    failed = [r["id"] for r in run["results"] if not r["passed"]]
    assert failed == [] and run["passed"] == run["total"] == len(arena.SCENARIOS) >= 25
    assert desk.ledger_entries() == [] and desk.items() == []  # the sandbox never touched the real desk
    assert desk.last_arena is run and any(e["type"] == "security_test_run" for e in desk.audit.events)


def test_the_arena_fails_when_the_backend_is_broken(monkeypatch):
    # prove the arena is not vacuous: make the gateway allow everything and the scenarios must fail
    def allow_all(action, ctx, policy):
        real = gateway.evaluate.__wrapped__(action, ctx, policy)
        real.outcome = ALLOW
        return real
    original = gateway.evaluate
    allow_all.__wrapped__ = original
    monkeypatch.setattr(gateway, "evaluate", allow_all)
    run = Desk().run_arena()
    assert run["passed"] < run["total"] and run["score"] < 100


# ---- persistence ----------------------------------------------------------------

def test_audit_and_policy_survive_a_restart_and_ids_are_not_reused(tmp_path):
    desk = Desk(data_dir=tmp_path)
    desk.submit(act("apply_discount", account=OWN, percent=15), OWN)
    sim = desk.simulate_policy({"auto_discount_limit": 12})
    desk.activate_policy({"auto_discount_limit": 12}, sim["simulation_id"])
    events = len(desk.audit.events)
    again = Desk(data_dir=tmp_path)
    assert again.policy.version == 2 and again.policy.auto_discount_limit == 12
    assert len(again.audit.events) == events and again.audit.verify()["ok"]
    again.submit(act("apply_discount", account=OWN, percent=30), OWN)
    assert again.items()[0]["id"] != "REQ-001" and again.audit.verify()["ok"]  # REQ-001 is already in the saved log


def test_a_tampered_audit_file_is_detected_on_load(tmp_path):
    desk = Desk(data_dir=tmp_path)
    desk.submit(act("apply_discount", account=OWN, percent=15), OWN)
    path = tmp_path / "audit.jsonl"
    assert '"decision": "approve"' in path.read_text(encoding="utf-8")
    path.write_text(path.read_text(encoding="utf-8").replace('"decision": "approve"', '"decision": "allow"', 1), encoding="utf-8")
    assert not Desk(data_dir=tmp_path).audit.verify()["ok"]


# ---- HTTP API ------------------------------------------------------------------

KEY, GKEY = "reviewer-key", "governance-key"


@pytest.fixture
def web():
    desk = Desk()
    server = make_server(desk, KEY, port=0, governance_key=GKEY)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def call(method, path, body=None, key=KEY, gkey=None):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        headers = {"Content-Type": "application/json"}
        if key is not None:
            headers["X-Desk-Key"] = key
        if gkey is not None:
            headers["X-Governance-Key"] = gkey
        conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        try:
            return response.status, json.loads(raw), response
        except ValueError:
            return response.status, raw, response

    call.desk = desk
    yield call
    server.shutdown()
    server.server_close()


REVIEWER_GETS = ["/api/state", "/api/audit", "/api/insights", "/api/capabilities", "/api/policy", "/api/arena/scenarios"]


@pytest.mark.parametrize("path", REVIEWER_GETS)
def test_reviewer_endpoints_need_the_reviewer_key(web, path):
    status, body, _ = web("GET", path, key=None)
    assert status == 401 and body["code"] == "reviewer_key_needed"
    assert web("GET", path)[0] == 200


def test_error_responses_are_json_with_a_code(web):
    status, body, _ = web("GET", "/api/nothing")
    assert status == 404 and set(body) == {"error", "code"}
    status, body, _ = web("POST", "/api/submit", {"message": ""}, key=None)
    assert status == 400 and body["code"] == "bad_message"


def test_static_files_are_served_and_the_csp_forbids_inline_code(web):
    for path, kind in (("/", b"<script src=\"/static/app.js\">"), ("/static/app.js", b"use strict"), ("/static/app.css", b"--bg")):
        status, body, response = web("GET", path, key=None)
        assert status == 200 and kind in body
        csp = response.getheader("Content-Security-Policy")
        assert "'unsafe-inline'" not in csp and "script-src 'self'" in csp
    assert b"<script>" not in web("GET", "/", key=None)[1]
    assert web("GET", "/static/../core.py", key=None)[0] == 404


def test_activation_needs_the_governance_key_not_the_reviewer_key(web):
    sim = web("POST", "/api/policy/simulate", {"policy": {"auto_discount_limit": 12}})[1]
    body = {"policy": {"auto_discount_limit": 12}, "simulation_id": sim["simulation_id"]}
    assert web("POST", "/api/policy/activate", body)[0] == 403
    assert web("POST", "/api/policy/activate", body, gkey=KEY)[0] == 403
    assert web("POST", "/api/policy/activate", body, key=None, gkey="wrong")[0] == 403
    assert web.desk.policy.version == 1
    status, done, _ = web("POST", "/api/policy/activate", body, gkey=GKEY)
    assert status == 200 and done["version"] == 2


def test_audit_endpoint_filters_and_reports_chain_status(web):
    web("POST", "/api/submit", {"message": act("apply_discount", account=OWN, percent=15) + act("run_shell", command="x"), "customer_id": OWN}, key=None)
    _, everything, _ = web("GET", "/api/audit")
    _, blocked, _ = web("GET", "/api/audit?type=action_blocked")
    _, limited, _ = web("GET", "/api/audit?limit=2")
    assert everything["verification"]["ok"] and blocked["events"] and all(e["type"] == "action_blocked" for e in blocked["events"])
    assert len(limited["events"]) == 2 and web("GET", "/api/audit?limit=abc")[0] == 400


def test_arena_runs_over_http_and_is_remembered(web):
    status, run, _ = web("POST", "/api/arena/run", {})
    assert status == 200 and run["passed"] == run["total"] and run["sandbox"]
    assert web("GET", "/api/arena/scenarios")[1]["last_run"]["score"] == run["score"]
    assert web("POST", "/api/arena/run", {}, key=None)[0] == 401


def test_high_risk_approval_over_http_needs_confirm(web):
    web("POST", "/api/submit", {"message": act("apply_discount", account=OWN, percent=40), "customer_id": OWN}, key=None)
    item = web("GET", "/api/state")[1]["items"][0]
    body = {"id": item["id"], "fingerprint": item["fingerprint"]}
    assert web("POST", "/api/approve", body)[1]["code"] == "confirmation_required"
    assert web("POST", "/api/approve", dict(body, confirm="yes"))[0] == 409  # only the boolean true counts
    assert web("POST", "/api/approve", dict(body, confirm=True))[1]["status"] == "completed"


# ---- UI smoke test (static, no browser needed) ------------------------------------

def test_every_api_route_the_page_calls_exists_and_the_page_has_no_inline_code():
    js = Path("desk/static/app.js").read_text(encoding="utf-8")
    html = Path("desk/static/index.html").read_text(encoding="utf-8")
    server = Path("desk/server.py").read_text(encoding="utf-8")
    import re
    for route in set(re.findall(r'"(/api/[a-z/]+)', js)):
        assert route in server, route
    assert "<script>" not in html and "style=" not in html and "onclick=" not in html
    assert "innerHTML" not in js  # server text is only ever set with textContent
    for tab in ("assistant", "desk", "governance", "arena", "twin", "audit"):
        assert f'id="view-{tab}"' in html and f'data-tab="{tab}"' in html
