"""One local, cancellable dashboard benchmark per dashboard process."""

import asyncio
import logging
from collections import Counter
from contextlib import closing, suppress
from pathlib import Path
from time import monotonic
from uuid import uuid4

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.agent.orchestrator import OllamaChatClient, RagOrchestrator
from app.archive import connect
from app.benchmark import cases, initialize, run
from app.config import Settings

logger = logging.getLogger(__name__)


class RunOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    label: str = Field(min_length=1, max_length=80)
    topic: str = ""
    limit: int = Field(ge=1, le=100)
    llm_model: str = Field(min_length=1)
    rag_eval_model: str = Field(min_length=1)
    llm_temperature: float = Field(ge=0, le=1)
    llm_max_tokens: int = Field(ge=128, le=8192)
    rag_top_k: int = Field(ge=1, le=20)
    rag_min_score: float = Field(ge=0, le=1)
    rag_dense_limit: int = Field(ge=5, le=100)
    rag_sparse_limit: int = Field(ge=5, le=100)
    rag_query_rewrite: bool
    rag_rerank: bool
    rag_rerank_candidates: int = Field(ge=5, le=40)


OVERRIDES = set(RunOptions.model_fields) - {"label", "topic", "limit"}


def tag(name: str) -> str:
    return name if ":" in name.rsplit("/", 1)[-1] else name + ":latest"


async def local_models(cfg: Settings) -> list[str]:
    """Use only the configured Ollama instance. Never pull or run a cloud tag."""
    try:
        async with httpx.AsyncClient(timeout=6, trust_env=False) as client:
            response = await client.get(cfg.ollama_base_url.rstrip("/") + "/api/tags")
            response.raise_for_status()
            return sorted(
                {
                    item["name"]
                    for item in response.json()["models"]
                    if not item.get("remote_host")
                    and not item.get("remote_model")
                    and not item["name"].lower().endswith((":cloud", "-cloud"))
                }
            )
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise HTTPException(
            503, "Cannot list local models. Check Ollama and its configured URL."
        ) from exc


async def validate_models(cfg: Settings) -> None:
    models = await local_models(cfg)
    roles = {cfg.llm_model, cfg.rag_eval_model}
    if not roles.issubset(models):
        raise HTTPException(422, "Choose installed local models. Refresh the model list.")
    embedding = tag(cfg.embedding_model)
    if embedding not in models:
        raise HTTPException(422, "The embedding model for this index is missing from Ollama.")
    async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
        for name in roles | {embedding}:
            try:
                response = await client.post(
                    cfg.ollama_base_url.rstrip("/") + "/api/show", json={"model": name}
                )
                response.raise_for_status()
                info = response.json()
                if info.get("remote_host") or info.get("remote_model"):
                    raise HTTPException(
                        422, "Remote Ollama models cannot be used for this benchmark."
                    )
                capabilities = info.get("capabilities")
                if capabilities and name in roles and "completion" not in capabilities:
                    raise HTTPException(
                        422, "Select chat-capable models for both generation and evaluation."
                    )
            except (httpx.HTTPError, ValueError, AttributeError) as exc:
                raise HTTPException(503, "Could not verify the selected Ollama models.") from exc


class Runner:
    def __init__(self, path: Path, settings: Settings):
        self.path = path
        self.settings = settings
        self.task: asyncio.Task | None = None
        self.current: dict = {"state": "idle"}
        self.started = 0.0

    async def close(self):
        if self.task and not self.task.done():
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task

    def start(self, options: RunOptions) -> dict:
        if self.task and not self.task.done():
            raise HTTPException(409, "A dashboard benchmark is already running.")
        selected = [c for c in cases() if not options.topic or c.topic == options.topic]
        if len(selected) < options.limit:
            raise HTTPException(422, "Select a valid topic and limit within its question count.")
        selected = selected[: options.limit]
        cfg = self.settings.model_copy(update=options.model_dump(include=OVERRIDES))
        job = self.current = {
            "id": uuid4().hex,
            "state": "checking",
            "options": options.model_dump(),
            "total": len(selected),
            "completed": 0,
            "statuses": Counter(),
            "question": None,
            "correctness": None,
            "error": None,
        }
        self.started = monotonic()
        scores = []

        def progress(status, score):
            job["statuses"][status] += 1
            if score is not None:
                scores.append(score)
                job["correctness"] = sum(scores) / len(scores)
            job["completed"] += 1
            index = job["completed"]
            job["question"] = selected[index].question if index < len(selected) else None

        async def execute():
            try:
                await validate_models(cfg)
                rag = RagOrchestrator.from_settings(cfg)
                try:
                    if not await rag.store.count_points():
                        raise HTTPException(
                            503, "No indexed passages. Check Qdrant and run make ingest."
                        )
                    judge = OllamaChatClient(
                        cfg.ollama_base_url,
                        cfg.rag_eval_model,
                        temperature=0,
                        max_tokens=256,
                        timeout=cfg.llm_timeout_seconds,
                    )
                    with closing(connect(self.path)) as db:
                        initialize(db)
                        job.update(state="running", question=selected[0].question)
                        await run(
                            db,
                            selected,
                            options.label,
                            rag,
                            judge,
                            run_id=job["id"],
                            on_result=progress,
                            on_stage=lambda stage: job.update(stage=stage),
                        )
                        job["state"] = "completed"
                finally:
                    await rag.store.close()
            except asyncio.CancelledError:
                if job["state"] != "completed":
                    job["state"] = "cancelled"
                raise
            except HTTPException as exc:
                job.update(state="failed", error=exc.detail)
            except Exception:
                logger.exception("Dashboard benchmark stopped")
                job.update(
                    state="failed",
                    error="Benchmark stopped. Check SQLite permissions and dashboard logs.",
                )
            finally:
                job.update(question=None, stage=None, elapsed=int(monotonic() - self.started))

        self.task = asyncio.create_task(execute())
        return job


def runner_routes(runner: Runner) -> APIRouter:
    router = APIRouter(prefix="/api/benchmark")

    @router.get("/options")
    async def options():
        cfg = runner.settings
        defaults = cfg.model_dump(include=OVERRIDES)
        defaults["llm_model"] = tag(cfg.llm_model)
        defaults["rag_eval_model"] = tag(cfg.rag_eval_model.strip() or cfg.llm_model)
        models = await local_models(cfg)
        return {
            "models": [m for m in models if m != tag(cfg.embedding_model)],
            "embedding": cfg.embedding_model,
            "collection": cfg.qdrant_collection,
            "topics": Counter(c.topic for c in cases()),
            "defaults": defaults,
        }

    @router.get("/status")
    async def status():
        job = runner.current.copy()
        if job["state"] in {"checking", "running"}:
            job["elapsed"] = int(monotonic() - runner.started)
        return job

    def check_origin(request: Request):
        if request.headers.get("x-dashboard-action") != "benchmark" or request.headers.get(
            "origin"
        ) != str(request.base_url).rstrip("/"):
            raise HTTPException(403, "Use the local dashboard to manage benchmarks.")

    @router.post("/start", status_code=202)
    async def start(options: RunOptions, request: Request):
        check_origin(request)
        return runner.start(options)

    @router.post("/{run_id}/cancel")
    async def cancel(run_id: str, request: Request):
        check_origin(request)
        if runner.current.get("id") != run_id or not runner.task or runner.task.done():
            raise HTTPException(409, "This run is no longer active.")
        job = runner.current
        await runner.close()
        if job["state"] in {"checking", "running"}:
            job.update(state="cancelled", question=None)
        return job

    return router
