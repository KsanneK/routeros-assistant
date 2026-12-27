"""Chat endpoints (standard JSON and SSE streaming) backed by hybrid RAG."""

import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import StreamingResponse

from app.agent.orchestrator import RagOrchestrator
from app.schemas import ChatRequest, ChatResponse

router = APIRouter(prefix="/api/v1", tags=["chat"])


@router.post("/chat", response_model=ChatResponse)
async def chat(payload: ChatRequest, request: Request) -> ChatResponse:
    orchestrator: RagOrchestrator = request.app.state.orchestrator
    try:
        return await orchestrator.answer_question(
            payload.question,
            history=payload.history,
            context=payload.context,
            top_k=payload.top_k,
            include_proposals=payload.include_proposals,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to generate RAG response: {exc}",
        ) from exc


@router.post("/chat/stream")
async def chat_stream(payload: ChatRequest, request: Request) -> StreamingResponse:
    orchestrator: RagOrchestrator = request.app.state.orchestrator

    async def event_generator() -> AsyncIterator[str]:
        try:
            async for event in orchestrator.stream_question(
                payload.question,
                history=payload.history,
                context=payload.context,
                top_k=payload.top_k,
                include_proposals=payload.include_proposals,
            ):
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        except Exception as exc:
            err_event = {"type": "error", "message": f"Failed to stream RAG response: {exc}"}
            yield f"data: {json.dumps(err_event, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
