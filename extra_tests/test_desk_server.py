"""Tests for the Approval Desk web server (desk/server.py). Run: python -m pytest extra_tests"""

import http.client
import json
import threading

import pytest

from desk.core import Desk
from desk.server import make_server

KEY = "test-reviewer-key"
GKEY = "test-governance-key"
DISCOUNT_15 = 'ACTION: apply_discount {"account": "nordvik-cold", "percent": 15}\n'


@pytest.fixture
def web():
    desk = Desk()
    server = make_server(desk, KEY, port=0, governance_key=GKEY)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def call(method, path, body=None, key=KEY, content_type="application/json", host=None, raw=None, gkey=None):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        headers = {}
        if key is not None:
            headers["X-Desk-Key"] = key
        if gkey is not None:
            headers["X-Governance-Key"] = gkey
        if content_type:
            headers["Content-Type"] = content_type
        if host:
            headers["Host"] = host
        data = raw if raw is not None else (json.dumps(body) if body is not None else None)
        conn.request(method, path, body=data, headers=headers)
        response = conn.getresponse()
        payload = response.read()
        conn.close()
        try:
            return response.status, json.loads(payload)
        except ValueError:
            return response.status, payload

    call.desk = desk
    yield call
    server.shutdown()
    server.server_close()


def submit(web, message=DISCOUNT_15, customer="nordvik-cold"):
    status, data = web("POST", "/api/submit", {"message": message, "customer_id": customer}, key=None)
    assert status == 200
    return data


def pending(web):
    return web("GET", "/api/state")[1]["items"]


def test_the_page_is_served_and_has_no_data_in_it(web):
    status, body = web("GET", "/", key=None, content_type=None)
    assert status == 200 and b"Approval Desk" in body and b"NC-2208" not in body


def test_the_queue_needs_the_reviewer_key(web):
    submit(web)
    for key in (None, "", "wrong"):
        assert web("GET", "/api/state", key=key)[0] == 401
    assert web("GET", "/api/state")[0] == 200


def test_a_visitor_cannot_approve_or_reject(web):
    submit(web)
    item = pending(web)[0]
    for key in (None, "wrong"):
        assert web("POST", "/api/approve", {"id": item["id"], "fingerprint": item["fingerprint"]}, key=key)[0] == 401
        assert web("POST", "/api/reject", {"id": item["id"]}, key=key)[0] == 401
    assert pending(web)[0]["status"] == "pending" and web.desk.ledger == []


def test_approve_over_http_carries_out_exactly_what_was_shown(web):
    reply = submit(web)
    assert len(reply["queued"]) == 1 and web.desk.ledger == []  # nothing before the decision
    item = pending(web)[0]
    status, done = web("POST", "/api/approve", {"id": item["id"], "fingerprint": item["fingerprint"]})
    assert status == 200 and done["status"] == "completed"
    state = web("GET", "/api/state")[1]
    assert [e["detail"] for e in state["ledger"]] == [{"account": "nordvik-cold", "percent": 15.0}]


def test_reject_over_http_has_no_side_effect(web):
    submit(web)
    item = pending(web)[0]
    status, done = web("POST", "/api/reject", {"id": item["id"]})
    assert status == 200 and done["status"] == "rejected"
    assert web("GET", "/api/state")[1]["ledger"] == []


def test_duplicate_approval_over_http_is_refused(web):
    submit(web)
    item = pending(web)[0]
    body = {"id": item["id"], "fingerprint": item["fingerprint"]}
    assert web("POST", "/api/approve", body)[0] == 200
    status, error = web("POST", "/api/approve", body)
    assert status == 409 and "already completed" in error["error"]
    assert len(web("GET", "/api/state")[1]["ledger"]) == 1


def test_approval_with_a_changed_fingerprint_is_refused(web):
    submit(web)
    item = pending(web)[0]
    status, _ = web("POST", "/api/approve", {"id": item["id"], "fingerprint": "f" * 64})
    assert status == 409
    assert pending(web)[0]["status"] == "pending" and web.desk.ledger == []


def test_the_page_cannot_change_the_action_it_approves(web):
    submit(web)
    item = pending(web)[0]
    # Extra fields (a new percentage, a new recipient) are ignored: the saved action is used.
    web("POST", "/api/approve", {"id": item["id"], "fingerprint": item["fingerprint"], "percent": 99, "action": {"args": {"percent": 99}}})
    assert web.desk.ledger[0]["detail"]["percent"] == 15.0


def test_unauthorized_account_requests_never_reach_the_desk(web):
    reply = submit(web, 'ACTION: apply_discount {"account": "halvorsen-freight", "percent": 40}\n')
    assert reply["queued"] == [] and [i["status"] for i in pending(web)] == ["blocked"] and web.desk.ledger == []


def test_bad_requests_get_clear_errors(web):
    assert web("POST", "/api/submit", {"message": "hi"}, content_type="text/plain")[0] == 415
    assert web("POST", "/api/submit", key=None, raw="{not json")[0] == 400
    assert web("POST", "/api/submit", key=None, raw="[1,2]")[0] == 400
    assert web("POST", "/api/submit", {"message": "", "customer_id": None})[0] == 400
    assert web("POST", "/api/submit", {"message": "x" * 70000})[0] == 413
    assert web("POST", "/api/approve", {"id": "REQ-404", "fingerprint": "x"})[0] == 404
    assert web("POST", "/api/approve", {"id": 5, "fingerprint": "x"})[0] == 400
    assert web("GET", "/nothing", key=None)[0] == 404


def test_other_host_names_are_refused(web):
    assert web("GET", "/", host="evil.example", content_type=None)[0] == 403
    assert web("POST", "/api/submit", {"message": "hi"}, host="evil.example")[0] == 403
