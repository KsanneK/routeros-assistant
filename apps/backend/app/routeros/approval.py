"""One reviewed RouterOS REST request per short-lived approval."""

import re
import secrets
from dataclasses import dataclass
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

from fastapi import HTTPException

from app.config import Settings
from app.routeros.client import RouterOSClient, RouterOSClientError
from app.schemas import ActionOperation, ActionProposal

TTL = 120
COMMON = {"comment", "disabled"}
FIELDS = {
    "/rest/ip/dns/static": COMMON | {"name", "type", "address", "ttl"},
    "/rest/ip/dhcp-server/lease": COMMON | {"address", "mac-address", "server", "lease-time"},
    "/rest/ip/firewall/address-list": COMMON | {"list", "address", "timeout"},
    "/rest/ip/firewall/filter": COMMON
    | {
        "chain",
        "action",
        "protocol",
        "src-address",
        "dst-address",
        "src-port",
        "dst-port",
        "src-address-list",
        "dst-address-list",
        "in-interface",
        "out-interface",
        "in-interface-list",
        "out-interface-list",
        "connection-state",
        "log",
        "log-prefix",
    },
}
IMPACT = {
    "/rest/ip/dns/static": "Changes local DNS resolution. Clients may be redirected or lose access.",
    "/rest/ip/dhcp-server/lease": "Changes DHCP address assignment. A client may lose connectivity.",
    "/rest/ip/firewall/address-list": "Affects every firewall rule using this address list.",
    "/rest/ip/firewall/filter": "Changes traffic filtering. You may lose management access or expose services.",
}
METHODS = {"add": "PUT", "set": "PATCH", "enable": "PATCH", "disable": "PATCH", "remove": "DELETE"}


@dataclass(frozen=True)
class Plan:
    operation: ActionOperation
    path: str
    resource: str
    body: dict[str, str]


def plan(proposal: ActionProposal) -> Plan:
    op = proposal.operation
    path = proposal.rest_path
    body = dict(proposal.payload)
    item = body.pop(".id", None)
    if op != "add" and path in FIELDS and isinstance(item, str):
        path = f"{path}/{item}"
    resource = path if op == "add" else path.rpartition("/")[0]
    if resource not in FIELDS:
        raise HTTPException(422, "This RouterOS resource is not enabled for execution.")
    if op == "add":
        if ".id" in proposal.payload:
            raise HTTPException(422, "A new item cannot specify an ID.")
    else:
        suffix = path.rsplit("/", 1)[1]
        if not re.fullmatch(r"\*[0-9A-Fa-f]+", suffix) or (
            ".id" in proposal.payload and item != suffix
        ):
            raise HTTPException(422, "Specify one exact RouterOS item ID, such as *A.")
    if op in {"enable", "disable", "remove"}:
        expected = {} if op == "remove" else {"disabled": "true" if op == "disable" else "false"}
        if body and body != expected:
            raise HTTPException(422, "Unexpected fields for this operation.")
        body = expected
    if op in {"add", "set"} and not body:
        raise HTTPException(422, "Empty changes are not allowed.")
    if body.keys() - FIELDS[resource]:
        raise HTTPException(422, "The request includes fields outside the allowed set.")
    for value in body.values():
        if not isinstance(value, str) or not value.isprintable() or len(value) > 512:
            raise HTTPException(
                422, "Only printable RouterOS string values up to 512 characters are supported."
            )
    if op == "add":
        required = {
            "/rest/ip/dns/static": ("name", "address"),
            "/rest/ip/dhcp-server/lease": ("address", "mac-address"),
            "/rest/ip/firewall/address-list": ("list", "address"),
            "/rest/ip/firewall/filter": ("chain", "action"),
        }
        if any(not body.get(key, "").strip() for key in required[resource]):
            raise HTTPException(422, "Missing required fields for this resource.")
    if "type" in body and body["type"] not in {"A", "AAAA"}:
        raise HTTPException(422, "Only A and AAAA DNS records are supported.")
    if resource.endswith("/filter") and (
        "action" in body and body.get("action") not in {"accept", "drop", "reject", "log"}
    ):
        raise HTTPException(
            422,
            "New filters require a chain and an allowed action (accept, drop, reject, log).",
        )
    return Plan(op, path, resource, body)


def target(cfg: Settings) -> str:
    if not cfg.routeros_allow_write:
        raise HTTPException(403, "Router writes are disabled on the backend.")
    if cfg.routeros_require_safe_mode:
        raise HTTPException(
            403, "RouterOS Safe Mode cannot be guaranteed over REST. Writes are blocked."
        )
    return verified_origin(cfg)


def verified_origin(cfg: Settings) -> str:
    url = (cfg.routeros_base_url or "").rstrip("/")
    try:
        parts = urlsplit(url)
        valid = (
            parts.scheme == "https"
            and parts.hostname
            and not parts.username
            and not parts.password
            and not parts.path
            and not parts.query
            and not parts.fragment
            and parts.port != 0
        )
    except ValueError:
        valid = False
    if (
        not valid
        or not cfg.routeros_verify_tls
        or not cfg.routeros_username
        or not cfg.routeros_password
    ):
        raise HTTPException(
            403, "Configure a verified HTTPS router origin and credentials on the backend."
        )
    return url


def client(cfg: Settings) -> RouterOSClient:
    return RouterOSClient(
        base_url=target(cfg),
        username=cfg.routeros_username or "",
        password=cfg.routeros_password or "",
        verify_tls=True,
        timeout=cfg.routeros_timeout_seconds,
    )


async def current(router: RouterOSClient, change: Plan) -> dict[str, Any] | None:
    if change.operation == "add":
        return None
    try:
        record = await router.get(change.path)
    except RouterOSClientError as exc:
        raise HTTPException(409, "Cannot verify the current item. No write sent.") from exc
    if (
        not isinstance(record, dict)
        or record.get(".id") != change.path.rsplit("/", 1)[1]
        or record.get("dynamic") in ("true", True)
    ):
        raise HTTPException(409, "Expected one matching static RouterOS item. No write sent.")
    # Ignore counters and lease timers, which change independently of configuration.
    transient = {"bytes", "packets", "last-seen", "expires-after", "creation-time", "uptime"}
    return {k: v for k, v in record.items() if k not in transient and not k.startswith("active-")}


@dataclass(frozen=True)
class Pending:
    change: Plan
    origin: str
    username: str
    before: dict[str, Any] | None
    phrase: str
    expires: float


class Approvals:
    """Single-worker registry. Consume before awaiting any network I/O."""

    def __init__(self):
        self.items: dict[str, Pending] = {}

    def issue(self, change: Plan, cfg: Settings, before: dict | None) -> tuple[str, Pending]:
        now = monotonic()
        self.items = {key: value for key, value in self.items.items() if value.expires > now}
        if len(self.items) >= 100:
            raise HTTPException(429, "Too many pending reviews. Wait two minutes.")
        token = secrets.token_urlsafe(32)
        phrase = f"{change.operation.upper()} {secrets.randbelow(10000):04d}"
        entry = Pending(change, target(cfg), cfg.routeros_username or "", before, phrase, now + TTL)
        self.items[token] = entry
        return token, entry

    def consume(self, token: str, phrase: str, cfg: Settings) -> Pending:
        entry = self.items.pop(token, None)
        if not entry or entry.expires <= monotonic() or entry.phrase != phrase:
            raise HTTPException(409, "Review expired, used or incorrect. No write sent.")
        if entry.origin != target(cfg) or entry.username != cfg.routeros_username:
            raise HTTPException(409, "Router settings changed. Review again.")
        return entry
