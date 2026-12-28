"""Attach a single replaceable rating to an existing completed chat turn."""

import logging
import sqlite3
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
        archive = request.app.state.quality.archive
        if archive:
            try:
                archive.vote(row.request_id, payload.vote)
            except sqlite3.Error as exc:
                raise HTTPException(503, "Could not save feedback") from exc
        row.vote = payload.vote
        logger.info("chat_feedback", extra={"quality": payload.model_dump()})
    return payload
