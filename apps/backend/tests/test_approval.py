"""Exercise the API through the actual REST serialization with a fake router."""

import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.actions import router
from app.config import Settings
from app.routeros import approval

KEY = "test-key-" * 5
PATH = "/rest/ip/dns/static"
BODY = {"name": "lab.example", "address": "192.0.2.1"}
PROPOSAL = dict(
    id="p",
    summary="Untrusted",
    cli_command="ignored",
    operation="add",
    rest_path=PATH,
    payload=BODY,
    rollback_command="",
    requires_confirmation=False,
)
BASE = "/api/v1/actions/"


@pytest.fixture()
def api(monkeypatch):
    app = FastAPI()
    app.include_router(router)
    app.state.settings = Settings(
        routeros_allow_write=True,
        routeros_verify_tls=True,
        routeros_require_safe_mode=False,
        routeros_action_key=KEY,
        routeros_base_url="https://router.test",
        routeros_username="operator",
        routeros_password="test",
    )
    app.state.approvals = approval.Approvals()
    calls = []
    record = {".id": "*A", **BODY}

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json=record)

    original = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(respond), **kw)
    )
    with TestClient(app, headers={"X-Action-Key": KEY}) as client:
        yield client, calls, record


def decision(review):
    return {"token": review["token"], "phrase": review["phrase"], "confirmed": True}


@pytest.mark.parametrize(
    ("op", "body", "expected", "method"),
    [
        ("add", BODY, BODY, "PUT"),
        ("set", {"comment": "local"}, {"comment": "local"}, "PATCH"),
        ("enable", {}, {"disabled": "false"}, "PATCH"),
        ("disable", {}, {"disabled": "true"}, "PATCH"),
        ("remove", {}, None, "DELETE"),
    ],
)
def test_one_exact_write(api, op, body, expected, method):
    client, calls, record = api
    payload = body if op == "add" else {".id": "*A", **body}
    proposal = dict(PROPOSAL, operation=op, payload=payload, current_state={"name": "fiction"})
    review = client.post(BASE + "review", json=proposal).json()
    assert [r.method for r in calls] == ([] if op == "add" else ["GET"])
    assert review["current"] == (None if op == "add" else record)
    assert review["body"] == expected
    assert review["method"] == method
    approve = decision(review)
    assert client.post(BASE + "decision", json={**approve, "payload": BODY}).status_code == 422
    assert client.post(BASE + "decision", json=approve).json()["status"] == "applied"
    assert client.post(BASE + "decision", json=approve).status_code == 409
    assert [r.method for r in calls] == ([method] if op == "add" else ["GET", "GET", method])
    write = calls[-1]
    assert (
        str(write.url)
        == review["router"] + review["path"]
        == "https://router.test" + PATH + ("" if op == "add" else "/*A")
    )
    assert (json.loads(write.content) if write.content else None) == expected


def test_no_direct_apply(api):
    client, calls, _ = api
    result = client.post(
        BASE + "apply", json=dict(proposal=PROPOSAL, confirmed=True, dry_run=False)
    )
    assert result.json()["status"] == "blocked"
    assert (
        client.post(BASE + "review", json=PROPOSAL, headers={"X-Action-Key": ""}).status_code == 403
    )
    assert not calls


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("routeros_allow_write", False),
        ("routeros_verify_tls", False),
        ("routeros_require_safe_mode", True),
        ("routeros_base_url", "http://router.test"),
        ("routeros_action_key", "short"),
    ],
)
def test_disabled(api, setting, value):
    client, calls, _ = api
    setattr(client.app.state.settings, setting, value)
    assert client.post(BASE + "review", json=PROPOSAL).status_code == 403
    assert not calls


@pytest.mark.parametrize(
    "changes",
    [
        dict(rest_path="/rest/execute"),
        dict(operation="remove", rest_path=PATH + "/*A?other", payload={}),
        dict(operation="set"),
        dict(payload={**BODY, "extra": "x"}),
        dict(payload={"comment": "empty"}),
        dict(payload={**BODY, "comment": "bad\nvalue"}),
    ],
)
def test_unsupported(api, changes):
    client, calls, _ = api
    assert client.post(BASE + "review", json={**PROPOSAL, **changes}).status_code == 422
    assert not calls


@pytest.mark.parametrize("case", ["cancel", "wrong", "expired", "retarget"])
def test_consumed_without_write(api, case, monkeypatch):
    client, calls, _ = api
    approve = decision(client.post(BASE + "review", json=PROPOSAL).json())
    attempt = approve.copy()
    if case == "cancel":
        attempt["confirmed"] = False
    elif case == "wrong":
        attempt["phrase"] = ""
    elif case == "expired":
        monkeypatch.setattr(approval, "monotonic", lambda: float("inf"))
    else:
        client.app.state.settings.routeros_base_url = "https://other.test"
    assert client.post(BASE + "decision", json=attempt).status_code == (
        200 if case == "cancel" else 409
    )
    assert client.post(BASE + "decision", json=approve).status_code == 409
    assert not calls


def test_stale_item(api):
    client, calls, record = api
    proposal = dict(PROPOSAL, operation="remove", rest_path=PATH + "/*A", payload={})
    approve = decision(client.post(BASE + "review", json=proposal).json())
    record["address"] = "192.0.2.2"
    assert client.post(BASE + "decision", json=approve).status_code == 409
    assert [r.method for r in calls] == ["GET", "GET"]


def test_uncertain_write_cannot_be_retried(api, monkeypatch):
    client, _, _ = api
    approve = decision(client.post(BASE + "review", json=PROPOSAL).json())

    async def timeout(*args):
        raise approval.RouterOSClientError("timeout")

    monkeypatch.setattr(approval.RouterOSClient, "execute_operation", timeout)
    assert client.post(BASE + "decision", json=approve).status_code == 502
    assert client.post(BASE + "decision", json=approve).status_code == 409
