"""Chat endpoints (standard JSON and SSE streaming) backed by hybrid RAG."""

import json
from collections.abc import AsyncIterator
from time import perf_counter

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse

from app.agent.orchestrator import RagOrchestrator
from app.evaluation import Sample
from app.quality import Observation
from app.schemas import ChatRequest, ChatResponse

router = APIRouter(prefix="/api/v1", tags=["chat"])


@router.post("/chat", response_model=ChatResponse)
async def chat(payload: ChatRequest, request: Request, response: Response) -> ChatResponse:
    orchestrator: RagOrchestrator = request.app.state.orchestrator
    sample = Sample(payload.question) if request.app.state.evaluator else None
    row = Observation("json", request.app.state.settings.llm_model)
    headers = {"X-Request-ID": row.request_id}
    response.headers.update(headers)
    started = perf_counter()
    try:
        answer = await orchestrator.answer_question(
            payload.question,
            history=payload.history,
            context=payload.context,
            top_k=payload.top_k,
            include_proposals=payload.include_proposals,
            observation=row,
            sample=sample,
        )
        row.complete()
        if sample and sample.excerpts:
            request.app.state.evaluator.submit(row, sample)
        return answer
    except Exception as exc:
        row.outcome = "error"
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to generate RAG response: {exc}",
            headers=headers,
        ) from exc
    finally:
        request.app.state.quality.record(row, started)


@router.post("/chat/stream")
async def chat_stream(payload: ChatRequest, request: Request) -> StreamingResponse:
    orchestrator: RagOrchestrator = request.app.state.orchestrator
    sample = Sample(payload.question) if request.app.state.evaluator else None
    row = Observation("sse", request.app.state.settings.llm_model)

    async def event_generator() -> AsyncIterator[str]:
        started = perf_counter()
        try:
            async for event in orchestrator.stream_question(
                payload.question,
                history=payload.history,
                context=payload.context,
                top_k=payload.top_k,
                include_proposals=payload.include_proposals,
                observation=row,
                sample=sample,
            ):
                if (
                    event["type"] == "done"
                    and sample
                    and sample.excerpts
                    and request.app.state.settings.quality_stats_enabled
                ):
                    event["evaluation_available"] = True
                data = json.dumps(event, ensure_ascii=False)
                if event["type"] == "token" and row.first_token_ms is None:
                    row.first_token_ms = int((perf_counter() - started) * 1000)
                if event["type"] == "done":
                    row.complete()
                    if sample and sample.excerpts:
                        request.app.state.evaluator.submit(row, sample)
                    request.app.state.quality.record(row, started)
                yield f"data: {data}\n\n"
        except Exception as exc:
            row.outcome = "error"
            err_event = {"type": "error", "message": f"Failed to stream RAG response: {exc}"}
            yield f"data: {json.dumps(err_event, ensure_ascii=False)}\n\n"
        finally:
            if row.outcome in {"error", "interrupted"}:
                request.app.state.quality.record(row, started)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "X-Request-ID": row.request_id,
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
