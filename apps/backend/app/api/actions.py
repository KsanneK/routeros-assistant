"""Action proposal and safe apply (dry-run / confirmed) endpoints for RouterOS."""

from fastapi import APIRouter, Request

from app.agent.orchestrator import RagOrchestrator
from app.config import Settings
from app.routeros.client import RouterOSClient, RouterOSClientError
from app.routeros.validator import build_diff, build_rollback_command, validate_proposal
from app.schemas import (
    ApplyActionRequest,
    ApplyActionResponse,
    ProposeActionRequest,
    ProposeActionResponse,
)

router = APIRouter(prefix="/api/v1/actions", tags=["actions"])


@router.post("/propose", response_model=ProposeActionResponse)
async def propose_action(payload: ProposeActionRequest, request: Request) -> ProposeActionResponse:
    orchestrator: RagOrchestrator = request.app.state.orchestrator
    proposals, citations, grounded, warnings = await orchestrator.propose_actions(
        payload.goal, context=payload.context
    )
    return ProposeActionResponse(
        proposals=proposals,
        citations=citations,
        grounded=grounded,
        warnings=warnings,
    )


@router.post("/apply", response_model=ApplyActionResponse)
async def apply_action(payload: ApplyActionRequest, request: Request) -> ApplyActionResponse:
    settings: Settings = request.app.state.settings
    proposal = payload.proposal

    validation_errors = validate_proposal(proposal)
    diff = build_diff(proposal.current_state, proposal.payload, proposal.operation)
    rollback = proposal.rollback_command or build_rollback_command(
        proposal.rest_path, proposal.operation, proposal.payload, proposal.current_state
    )

    if validation_errors:
        return ApplyActionResponse(
            status="blocked",
            proposal_id=proposal.id,
            message="Action blocked by the RouterOS safety validator.",
            diff=diff,
            cli_preview=proposal.cli_command,
            rollback_command=rollback,
            warnings=validation_errors,
        )

    if payload.dry_run:
        return ApplyActionResponse(
            status="dry_run",
            proposal_id=proposal.id,
            message="Dry-run simulation completed. No changes were sent to the router.",
            diff=diff,
            cli_preview=proposal.cli_command,
            rollback_command=rollback,
            warnings=proposal.warnings,
        )

    if not settings.routeros_allow_write:
        return ApplyActionResponse(
            status="blocked",
            proposal_id=proposal.id,
            message="Router write mode is disabled (ROUTEROS_ALLOW_WRITE=false).",
            diff=diff,
            cli_preview=proposal.cli_command,
            rollback_command=rollback,
            warnings=[
                "Set ROUTEROS_ALLOW_WRITE=true in .env to allow applying changes via the REST API."
            ],
        )

    if not payload.confirmed:
        return ApplyActionResponse(
            status="blocked",
            proposal_id=proposal.id,
            message="Explicit user confirmation is required (confirmed=true).",
            diff=diff,
            cli_preview=proposal.cli_command,
            rollback_command=rollback,
            warnings=["Change was not applied without confirmation."],
        )

    router_url = payload.router_url or settings.routeros_base_url
    username = payload.username or settings.routeros_username
    password = payload.password or settings.routeros_password
    if not router_url or not username or not password:
        return ApplyActionResponse(
            status="failed",
            proposal_id=proposal.id,
            message="Missing RouterOS REST API credentials (URL / username / password).",
            diff=diff,
            cli_preview=proposal.cli_command,
            rollback_command=rollback,
            warnings=["Configure RouterOS credentials in the extension settings or .env."],
        )

    client = RouterOSClient(
        base_url=router_url,
        username=username,
        password=password,
        verify_tls=settings.routeros_verify_tls,
        timeout=settings.routeros_timeout_seconds,
    )

    try:
        router_response = await client.execute_operation(
            proposal.operation, proposal.rest_path, proposal.payload
        )
        return ApplyActionResponse(
            status="applied",
            proposal_id=proposal.id,
            message="Change applied to the router via the REST API.",
            diff=diff,
            cli_preview=proposal.cli_command,
            rollback_command=rollback,
            router_response=router_response,
            warnings=proposal.warnings,
        )
    except RouterOSClientError as exc:
        return ApplyActionResponse(
            status="failed",
            proposal_id=proposal.id,
            message=f"RouterOS execution failed: {exc}",
            diff=diff,
            cli_preview=proposal.cli_command,
            rollback_command=rollback,
            warnings=[str(exc)],
        )
