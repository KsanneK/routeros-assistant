"""Attach a single replaceable rating to an existing completed chat turn."""

import logging
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter(prefix="/api/v1", tags=["chat"])
logger = logging.getLogger(__name__)


class Feedback(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    vote: Literal["up", "down"] | None


@router.post("/feedback")
async def feedback(payload: Feedback, request: Request) -> Feedback:
    row = request.app.state.quality.find(payload.request_id)
    if row is None or row.outcome not in {"generated", "low_score", "no_results"}:
        raise HTTPException(404, "Answer unavailable or expired")
    if row.vote != payload.vote:
        row.vote = payload.vote
        logger.info("chat_feedback", extra={"quality": payload.model_dump()})
    return payload
