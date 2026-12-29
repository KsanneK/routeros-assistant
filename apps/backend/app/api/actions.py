"""Action proposal and safe apply (dry-run / confirmed) endpoints for RouterOS."""

import secrets

from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict

from app.agent.orchestrator import RagOrchestrator
from app.config import Settings
from app.routeros.approval import IMPACT, METHODS, TTL, client, current, plan
from app.routeros.client import RouterOSClientError
from app.routeros.validator import build_diff, build_rollback_command, validate_proposal
from app.schemas import (
    ActionProposal,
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

    return ApplyActionResponse(
        status="blocked",
        proposal_id=proposal.id,
        message="Direct writes are disabled. Review this change in the side panel.",
        diff=diff,
        cli_preview=proposal.cli_command,
        rollback_command=rollback,
    )


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    token: str
    phrase: str
    confirmed: bool


@router.post("/review")
async def review(
    proposal: ActionProposal,
    request: Request,
    response: Response,
    x_action_key: str = Header(default=""),
) -> dict:
    cfg: Settings = request.app.state.settings
    response.headers["Cache-Control"] = "no-store"
    key = cfg.routeros_action_key or ""
    if len(key) < 32 or not secrets.compare_digest(key.encode(), x_action_key.encode()):
        raise HTTPException(403, "Configure a matching action key in the backend and side panel.")
    change = plan(proposal)
    router = client(cfg)
    before = await current(router, change)
    token, entry = request.app.state.approvals.issue(change, cfg, before)
    return {
        "token": token,
        "phrase": entry.phrase,
        "expires_in": TTL,
        "router": entry.origin,
        "username": entry.username,
        "operation": change.operation,
        "method": METHODS[change.operation],
        "path": change.path,
        "body": change.body if change.operation != "remove" else None,
        "current": before,
        "impact": IMPACT[change.resource],
        "diff": build_diff(before, change.body, change.operation),
    }


@router.post("/decision")
async def decide(payload: Decision, request: Request) -> dict:
    approvals = request.app.state.approvals
    if not payload.confirmed:
        approvals.items.pop(payload.token, None)
        return {"status": "cancelled", "message": "Review cancelled. No write sent."}
    cfg = request.app.state.settings
    entry = approvals.consume(payload.token, payload.phrase, cfg)
    router = client(cfg)
    change = entry.change
    if await current(router, change) != entry.before:
        raise HTTPException(409, "The item changed after review. No write sent. Review again.")
    try:
        result = await router.execute_operation(change.operation, change.path, change.body)
    except RouterOSClientError as exc:
        raise HTTPException(
            502, "Could not confirm the result. Inspect the router before retrying."
        ) from exc
    return {
        "status": "applied",
        "message": "RouterOS accepted the reviewed change.",
        "item_id": result.get(".id"),
    }
