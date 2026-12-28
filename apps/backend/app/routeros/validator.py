"""Safety validator, risk scoring, diff builder, and rollback generator for RouterOS changes."""

from __future__ import annotations

import re
from typing import Any

from app.schemas import ActionProposal, FieldDiff, RiskLevel

# Paths that can permanently lock out management or destroy system state
BLOCKED_REST_PREFIXES: tuple[str, ...] = (
    "/rest/system/reset-configuration",
    "/rest/system/shutdown",
    "/rest/system/reboot",
    "/rest/file/remove",
    "/rest/system/package",
)

HIGH_RISK_PREFIXES: tuple[str, ...] = (
    "/rest/ip/firewall",
    "/rest/ipv6/firewall",
    "/rest/user",
    "/rest/ip/service",
    "/rest/interface/bridge",
    "/rest/routing",
    "/rest/system/identity",
)

ALLOWED_REST_ROOT_RE = re.compile(r"^/rest/[a-z0-9-]+(?:/[a-z0-9-*]+)*$", re.IGNORECASE)


def validate_rest_path(rest_path: str) -> tuple[bool, str | None]:
    """Ensure rest_path is a clean RouterOS v7 REST path and not on the denylist."""
    cleaned = rest_path.strip()
    if not cleaned.startswith("/rest/"):
        return False, f"REST path must start with '/rest/': got '{cleaned}'"
    if ".." in cleaned or "?" in cleaned or "#" in cleaned:
        return False, f"REST path contains disallowed characters: '{cleaned}'"
    if not ALLOWED_REST_ROOT_RE.match(cleaned):
        return False, f"REST path has invalid syntax: '{cleaned}'"

    lower = cleaned.lower()
    for blocked in BLOCKED_REST_PREFIXES:
        if lower.startswith(blocked):
            return False, f"Action on '{blocked}' is blocked by safety policy."

    return True, None


def classify_risk(rest_path: str, operation: str) -> RiskLevel:
    """Estimate operational risk level for a proposed RouterOS change."""
    lower = rest_path.lower()
    if operation == "remove":
        return "high"
    for prefix in HIGH_RISK_PREFIXES:
        if lower.startswith(prefix):
            return "high" if operation in {"set", "disable", "remove"} else "medium"
    if operation in {"enable", "disable", "set"}:
        return "medium"
    return "low"


def rest_path_to_cli(rest_path: str) -> str:
    """Convert '/rest/ip/firewall/filter' -> '/ip firewall filter'."""
    parts = [p for p in rest_path.removeprefix("/rest/").split("/") if p and not p.startswith("*")]
    return "/" + " ".join(parts)


def build_rollback_command(
    rest_path: str,
    operation: str,
    payload: dict[str, Any],
    current_state: dict[str, Any] | None = None,
) -> str:
    """Generate a best-effort RouterOS CLI rollback command."""
    cli_base = rest_path_to_cli(rest_path)
    comment = payload.get("comment")
    item_id = (current_state or {}).get(".id") or payload.get(".id")
    selector = (
        f'[find where .id="{item_id}"]'
        if item_id
        else (f'[find where comment="{comment}"]' if comment else "")
    )

    if operation == "add":
        if selector:
            return f"{cli_base} remove {selector}"
        return f"# Manually remove the added rule in {cli_base} (e.g. {cli_base} print)"
    if operation == "enable":
        return f"{cli_base} disable {selector or '<id>'}"
    if operation == "disable":
        return f"{cli_base} enable {selector or '<id>'}"
    if operation == "set" and current_state:
        restore_args = " ".join(
            f'{k}="{current_state[k]}"' for k in payload if k in current_state and k != ".id"
        )
        if restore_args:
            return f"{cli_base} set {selector or '<id>'} {restore_args}"
    return f"# Verify and restore previous state from backup/export in {cli_base}"


def build_diff(
    current_state: dict[str, Any] | None,
    proposed_payload: dict[str, Any],
    operation: str,
) -> dict[str, FieldDiff]:
    """Compute a field-level before/after diff for UI preview."""
    before = current_state or {}
    diff: dict[str, FieldDiff] = {}

    if operation == "remove":
        for key, value in before.items():
            if not key.startswith("."):
                diff[key] = FieldDiff(before=value, after=None)
        return diff

    for key, new_val in proposed_payload.items():
        old_val = before.get(key)
        if old_val != new_val:
            diff[key] = FieldDiff(before=old_val, after=new_val)
    return diff


def validate_proposal(proposal: ActionProposal) -> list[str]:
    """Return a list of blocking validation errors for an ActionProposal."""
    errors: list[str] = []
    ok, path_err = validate_rest_path(proposal.rest_path)
    if not ok and path_err:
        errors.append(path_err)
    if (
        proposal.operation in {"set", "remove", "enable", "disable"}
        and "*" not in proposal.rest_path
        and ".id" not in proposal.payload
    ):
        errors.append(
            f"Operation '{proposal.operation}' requires an explicit item ID in rest_path or payload['.id']."
        )
    return errors
