"""Unit tests for RouterOS REST validator, risk classifier, diff, and rollback."""

from app.routeros.validator import (
    build_diff,
    build_rollback_command,
    classify_risk,
    validate_proposal,
    validate_rest_path,
)
from app.schemas import ActionProposal


def test_validate_rest_path_blocks_dangerous_paths() -> None:
    ok, err = validate_rest_path("/rest/system/reset-configuration")
    assert ok is False
    assert err is not None

    ok, _ = validate_rest_path("/ip/firewall/filter")
    assert ok is False

    ok, err = validate_rest_path("/rest/ip/firewall/filter")
    assert ok is True
    assert err is None


def test_classify_risk() -> None:
    assert classify_risk("/rest/ip/firewall/filter", "set") == "high"
    assert classify_risk("/rest/ip/dns/static", "add") == "low"
    assert classify_risk("/rest/ip/dns/static/*1", "remove") == "high"


def test_build_diff_and_rollback() -> None:
    diff = build_diff({"action": "accept", "disabled": "false"}, {"action": "drop"}, "set")
    assert "action" in diff
    assert diff["action"].before == "accept"
    assert diff["action"].after == "drop"

    rb = build_rollback_command(
        "/rest/ip/firewall/filter",
        "add",
        {"comment": "copilot-test"},
    )
    assert 'remove [find where comment="copilot-test"]' in rb


def test_validate_proposal_requires_id_for_set() -> None:
    prop = ActionProposal(
        id="prop-1",
        summary="Disable rule",
        operation="disable",
        rest_path="/rest/ip/firewall/filter",
        cli_command="/ip firewall filter disable",
        payload={},
        rollback_command="",
    )
    errors = validate_proposal(prop)
    assert errors
