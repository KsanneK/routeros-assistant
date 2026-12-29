import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.live import router
from app.config import Settings
from app.routeros.client import RouterOSClient, RouterOSClientError

KEY = "a" * 32
BODY = {"scope": "vlan", "question": "Jakie mam VLAN-y?"}
URL = "/api/v1/chat/live"


@pytest.fixture
async def api(monkeypatch):
    app = FastAPI()
    app.include_router(router)
    app.state.settings = Settings(
        _env_file=None,
        routeros_action_key=KEY,
        routeros_base_url="https://router.test",
        routeros_username="reader",
        routeros_password="example",
        routeros_allow_write=False,
        routeros_verify_tls=True,
        ollama_base_url="http://localhost:11434",
        llm_model="local",
    )
    chat = AsyncMock(return_value="VLAN 10")
    app.state.orchestrator = SimpleNamespace(llm=SimpleNamespace(chat=chat))
    read = AsyncMock(
        return_value=[{"vlan-id": "10", "comment": "SECRET", "private-key": "SECRET"}] * 31
    )
    monkeypatch.setattr(RouterOSClient, "get", read)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test", headers={"X-Action-Key": KEY}
    ) as client:
        yield client, read, chat, app.state.settings


async def test_read_without_write_permission(api):
    client, read, chat, cfg = api
    result = await client.post(URL, json=BODY)
    assert result.status_code == 200
    assert result.headers["cache-control"] == "no-store"
    snapshot = result.json()["snapshot"]
    assert snapshot["truncated"] and len(snapshot["rows"]) == 30
    assert "SECRET" not in result.text + str(chat.await_args)
    assert "vlan-id" in str(chat.await_args)
    read.assert_awaited_once_with(
        "/rest/interface/vlan?.proplist=name,vlan-id,interface,running,disabled"
    )


@pytest.mark.parametrize("change", [{"scope": "system/script"}, {"path": "/rest/user"}])
async def test_reject_arbitrary_paths(api, change):
    client, read, chat, cfg = api
    assert (await client.post(URL, json=BODY | change)).status_code == 422
    read.assert_not_awaited()


async def test_denied(api):
    client, read, chat, cfg = api
    assert (await client.post(URL, json=BODY, headers={"X-Action-Key": "wrong"})).status_code == 403
    cfg.routeros_verify_tls = False
    assert (await client.post(URL, json=BODY)).status_code == 403
    cfg.routeros_verify_tls = True
    cfg.ollama_base_url = "https://remote.example"
    assert (await client.post(URL, json=BODY)).status_code == 403
    read.assert_not_awaited()
    chat.assert_not_awaited()


async def test_failure_is_private(api):
    client, read, chat, cfg = api
    read.side_effect = RouterOSClientError("SECRET")
    result = await client.post(URL, json=BODY)
    assert result.status_code == 502 and "SECRET" not in result.text
    chat.assert_not_awaited()


async def test_auto_version_with_persistent_read_token(api):
    client, read, chat, cfg = api
    pair = await client.post(URL + "/pair")
    assert pair.headers["cache-control"] == "no-store"
    token = pair.json()["token"]
    assert token != KEY
    client.headers.clear()
    client.headers["X-Live-Token"] = token
    assert (await client.post(URL + "/pair")).status_code == 403
    assert (await client.post(URL + "/pair", headers={"X-Action-Key": token})).status_code == 403
    read.return_value = [{"version": "7.25.2"}]
    chat.side_effect = ['{"scope":"system"}', "7.25.2"] * 2
    body = {"scope": "auto", "question": "Jaką wersję RouterOS mam?"}
    for _ in range(2):
        result = await client.post(URL, json=body)
        assert result.json()["snapshot"]["source"] == "system/resource"
    assert read.await_count == 2
    assert read.await_args.args[0].startswith("/rest/system/resource?")
    assert token not in str(chat.await_args_list)
    cfg.routeros_base_url = "https://different.test"
    assert (await client.post(URL, json=body)).status_code == 403
    cfg.routeros_base_url = "https://router.test"
    cfg.routeros_action_key = "b" * 32
    assert (await client.post(URL, json=body)).status_code == 403
    assert read.await_count == 2


async def test_documentation_no_router_read(api):
    client, read, chat, cfg = api
    chat.return_value = '{"scope":"documentation"}'
    result = await client.post(
        URL, json={"scope": "auto", "question": "Jak sprawdzić wersję RouterOS?"}
    )
    assert result.json() == {"route": "documentation"}
    read.assert_not_awaited()


@pytest.mark.parametrize("reply", ["oops", '{"scope":"scripts"}', '{"scope":"dns","path":"other"}'])
async def test_bad_route_stops_before_read(api, reply):
    client, read, chat, cfg = api
    chat.return_value = reply
    assert (await client.post(URL, json=BODY | {"scope": "auto"})).status_code == 502
    read.assert_not_awaited()


@pytest.mark.parametrize("configured", [True, False])
async def test_wireguard_state_and_key_filtering(api, configured):
    client, read, chat, _ = api
    interfaces = [{"name": "wg1", "private-key": "SECRET", "disabled": "true"}]
    peers = [{"interface": "wg1", "preshared-key": "SECRET", "public-key": "SECRET", "rx": "12"}]
    read.side_effect = [interfaces, peers] if configured else [[], []]
    chat.side_effect = ['{"scope":"wireguard"}', "Example"]
    result = await client.post(
        URL, json={"scope": "auto", "question": "Czy mam skonfigurowany WireGuard?"}
    )
    assert result.status_code == 200
    snapshot = result.json()["snapshot"]
    assert snapshot["counts"] == {
        "interface/wireguard": int(configured),
        "interface/wireguard/peers": int(configured),
    }
    assert "SECRET" not in result.text + str(chat.await_args_list)
    assert "key" not in str(read.await_args_list)
    assert [call.args[0].split("?")[0] for call in read.await_args_list] == [
        "/rest/interface/wireguard",
        "/rest/interface/wireguard/peers",
    ]
    if configured:
        assert snapshot["rows"]["interface/wireguard"][0]["disabled"] == "true"


async def test_peer_failure_does_not_imply_absence(api):
    client, read, chat, _ = api
    read.side_effect = [[{"name": "wg1"}], RouterOSClientError("SECRET")]
    result = await client.post(URL, json=BODY | {"scope": "wireguard"})
    assert result.status_code == 502 and "SECRET" not in result.text
    chat.assert_not_awaited()


async def test_unsupported_setting_does_not_fall_back_to_docs(api):
    client, read, chat, _ = api
    chat.return_value = '{"scope":"unsupported"}'
    result = await client.post(URL, json={"scope": "auto", "question": "Czy mam OSPF?"})
    assert result.status_code == 422
    read.assert_not_awaited()


def test_every_scope_has_fields_and_classifier_entry():
    from app.api.live import ROUTING_PROMPT, SOURCES, Scope

    assert set(SOURCES) == set(Scope)
    for scope, (path, fields) in SOURCES.items():
        assert f"\n{scope.value}:" in ROUTING_PROMPT
        assert path and fields
        assert not {"private-key", "preshared-key", "password", "secret"}.intersection(
            fields.split()
        )


async def test_default_route_without_router_config(api):
    client, read, chat, cfg = api
    client.headers.clear()
    cfg.routeros_action_key = None
    cfg.routeros_base_url = None
    chat.return_value = '{"scope":"documentation"}'
    result = await client.post(URL, json={"question": "Jak skonfigurować WireGuard?"})
    assert result.json() == {"route": "documentation"}
    chat.assert_awaited_once()
    read.assert_not_awaited()


@pytest.mark.parametrize("scope", ["auto", "wireguard"])
async def test_unpaired_cannot_read_or_fall_back_to_docs(api, scope):
    client, read, chat, _ = api
    client.headers.clear()
    chat.return_value = '{"scope":"wireguard"}'
    result = await client.post(URL, json={"question": "Czy mam WireGuard?", "scope": scope})
    assert result.status_code == 403
    assert "Pair" in result.json()["detail"]
    assert chat.await_count == int(scope == "auto")
    read.assert_not_awaited()


async def test_follow_up_hint_is_validated_and_does_not_force_a_live_read(api):
    client, read, chat, _ = api
    question = {"question": "Jak dodać peera?", "previous_scope": "wireguard"}
    result = await client.post(URL, json=question | {"previous_scope": "untrusted"})
    assert result.status_code == 422
    chat.assert_not_awaited()
    chat.return_value = '{"scope":"documentation"}'
    result = await client.post(URL, json=question)
    assert result.json() == {"route": "documentation"}
    assert "Previous topic: wireguard." in chat.await_args.args[0][0]["content"]
    read.assert_not_awaited()


async def test_follow_up_can_switch_topics(api):
    client, read, chat, _ = api
    chat.side_effect = ['{"scope":"system"}', "7.25.2"]
    read.return_value = [{"version": "7.25.2"}]
    result = await client.post(
        URL, json={"question": "A jaka jest moja wersja RouterOS?", "previous_scope": "wireguard"}
    )
    assert result.json()["scope"] == "system"
    assert result.json()["snapshot"]["source"] == "system/resource"
    read.assert_awaited_once()


VLAN_QUESTION = {
    "question": "Jakie mam VLAN-y, jakie adresy IP są do nich przypisane i czy każdy ma skonfigurowany serwer DHCP?"
}
VLAN_PLAN = '{"scopes":["vlan","addresses","dhcp"]}'


async def test_parallel_vlan_reads_and_exact_join(api):
    client, read, chat, _ = api
    # The first GET cannot finish until all three have started.
    barrier = asyncio.Barrier(3)
    fixtures = {
        "/rest/interface/vlan": [
            {"name": "office", "vlan-id": "10", "interface": "bridge"},
            {"name": "iot", "vlan-id": "20", "interface": "bridge"},
            {"name": "guest", "vlan-id": "10", "interface": "ether2", "disabled": "true"},
        ],
        "/rest/ip/address": [
            {"interface": "bridge", "address": "192.0.2.1/24"},
            {"interface": "office", "address": "198.51.100.1/25", "comment": "SECRET"},
            {"interface": "office", "address": "198.51.100.129/25"},
        ],
        "/rest/ip/dhcp-server": [
            {"name": "server1", "interface": "office", "disabled": "false"},
            {"name": "server2", "interface": "iot", "disabled": True},
            {"name": "server3", "interface": "iot", "invalid": "true"},
            {"name": "other", "interface": "ether2"},
        ],
    }

    async def get(url):
        await asyncio.wait_for(barrier.wait(), timeout=2)
        return fixtures[url.split("?")[0]]

    read.side_effect = get
    chat.side_effect = [VLAN_PLAN, "Example"]
    result = await client.post(URL, json=VLAN_QUESTION)
    assert result.status_code == 200
    assert read.await_count == 3
    assert chat.await_count == 2
    assert "SECRET" not in result.text + str(chat.await_args_list)
    payload = result.json()
    assert payload["scopes"] == ["vlan", "addresses", "dhcp"]
    assert payload["vlan_report"]["missing"] == {"ipv4": 2, "dhcp": 1}
    office, iot, guest = payload["vlan_report"]["rows"]
    assert [ip["value"] for ip in office["ipv4"]] == ["198.51.100.1/25", "198.51.100.129/25"]
    assert office["dhcp"] == [{"value": "server1", "status": "enabled"}]
    assert [item["status"] for item in iot["dhcp"]] == ["disabled", "invalid"]
    assert guest["disabled"] and guest["dhcp"] == [] and guest["ipv4"] == []
    evidence = json.loads(chat.await_args.args[0][1]["content"])["snapshot"]
    assert evidence["vlan_summary"]["missing"] == {"ipv4": 2, "dhcp": 1}
    assert set(evidence["rows"]) == {"interface/vlan", "ip/address", "ip/dhcp-server"}


async def test_join_before_sampling_and_scoped_follow_up(api):
    client, read, chat, _ = api
    chat.side_effect = ['{"scopes":["vlan","dhcp","vlan"]}', "Example"]
    read.side_effect = [
        [{"name": f"vlan{i}"} for i in range(31)],
        [{"name": f"other{i}", "interface": "other"} for i in range(30)]
        + [{"name": "late", "interface": "vlan0"}, {"name": "later", "interface": "vlan30"}],
    ]
    result = await client.post(
        URL,
        json={
            "question": "A które mają DHCP?",
            "previous_scope": ["vlan", "addresses"],
        },
    )
    assert "Previous topic: vlan, addresses." in chat.await_args_list[0].args[0][0]["content"]
    assert read.await_count == 2
    payload = result.json()
    report = payload["vlan_report"]
    assert report["total"] == 31 and report["missing"] == {"dhcp": 29}
    assert report["rows"][0]["dhcp"][0]["value"] == "late"
    assert report["rows"][30]["dhcp"][0]["value"] == "later"
    assert "ipv4" not in report["rows"][0]
    assert payload["snapshot"]["truncated"]
    assert len(payload["snapshot"]["rows"]["ip/dhcp-server"]) == 30
    assert "later" not in str(chat.await_args)
    assert payload["snapshot"]["vlan_summary"]["matches"][0]["dhcp"] == 1


async def test_unrelated_multi_read_does_not_fetch_vlan_resources(api):
    client, read, chat, _ = api
    chat.side_effect = ['{"scopes":["system","packages"]}', "Example"]
    read.side_effect = [{"version": "7.25"}, [{"name": "routeros"}]]
    result = await client.post(URL, json={"question": "Wersja systemu i pakiety?"})
    assert result.json()["vlan_report"] is None
    assert result.json()["snapshot"]["counts"] == {"system/resource": 1, "system/package": 1}
    assert read.await_count == 2


@pytest.mark.parametrize(
    "plan",
    [
        {"scopes": []},
        {"scopes": "vlan"},
        {"scopes": ["vlan", "/rest/user"]},
        {"scopes": ["addresses", "documentation"]},
        {"scopes": ["vlan"], "path": "other"},
        {"scopes": ["system", "addresses", "vlan", "dhcp", "dns", "bridge"]},
    ],
)
async def test_reject_entire_invalid_plan_before_read(api, plan):
    client, read, chat, _ = api
    chat.return_value = json.dumps(plan)
    assert (await client.post(URL, json=VLAN_QUESTION)).status_code == 502
    read.assert_not_awaited()


async def test_multi_read_requires_authentication(api):
    client, read, chat, _ = api
    client.headers.clear()
    chat.return_value = VLAN_PLAN
    assert (await client.post(URL, json=VLAN_QUESTION)).status_code == 403
    read.assert_not_awaited()


@pytest.mark.parametrize(
    "servers", [RouterOSClientError("SECRET"), [{"name": "missing-interface"}]]
)
async def test_failed_or_unmatchable_dhcp_must_not_look_absent(api, servers):
    client, read, chat, _ = api
    chat.return_value = VLAN_PLAN
    read.side_effect = [[{"name": "office"}], [], servers]
    result = await client.post(URL, json=VLAN_QUESTION)
    assert result.status_code == 502 and "SECRET" not in result.text
    chat.assert_awaited_once()
