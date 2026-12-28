"""FastAPI application factory and entrypoint."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Literal

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.agent.orchestrator import OllamaChatClient, RagOrchestrator
from app.api import actions, chat, context
from app.config import Settings, get_settings
from app.logging_config import configure_logging
from app.quality import QualityWindow
from app.rag.embeddings import OllamaEmbedder
from app.rag.store import HybridQdrantStore
from app.schemas import HealthResponse


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    store: HybridQdrantStore = app.state.store
    # Health reports degraded dependencies during startup.
    with suppress(Exception):
        await store.ensure_collection()
    yield
    await store.close()


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    configure_logging(level=cfg.log_level, json_output=(cfg.app_env == "production"))

    app = FastAPI(
        title="RouterOS Assistant API",
        description=(
            "Production-grade RAG backend for MikroTik RouterOS v7 documentation "
            "powered by Qdrant hybrid search, Ollama qwen3.5:9b, and qwen3-embedding:0.6b."
        ),
        version=__version__,
        lifespan=lifespan,
    )

    store = HybridQdrantStore(
        url=cfg.qdrant_url,
        collection_name=cfg.qdrant_collection,
        embedding_dim=cfg.qdrant_embedding_dim,
        api_key=cfg.qdrant_api_key,
    )
    embedder = OllamaEmbedder(
        base_url=cfg.ollama_base_url,
        model=cfg.embedding_model,
        timeout=cfg.llm_timeout_seconds,
    )
    llm = OllamaChatClient(
        base_url=cfg.ollama_base_url,
        model=cfg.llm_model,
        temperature=cfg.llm_temperature,
        max_tokens=cfg.llm_max_tokens,
        timeout=cfg.llm_timeout_seconds,
    )

    app.state.quality = QualityWindow()
    if cfg.quality_stats_enabled:

        @app.get("/api/v1/quality", tags=["system"])
        async def quality(transport: Literal["json", "sse"] | None = None) -> dict:
            """Aggregate the last 500 chat attempts in this worker."""
            return app.state.quality.summary(transport)

    app.state.settings = cfg
    app.state.store = store
    app.state.embedder = embedder
    app.state.llm = llm
    app.state.orchestrator = RagOrchestrator(cfg, store, embedder, llm)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list,
        allow_origin_regex=r"^chrome-extension://.*$",
        allow_credentials=True,
        allow_methods=["GET", "POST", "OPTIONS"],
        expose_headers=["X-Request-ID"],
        allow_headers=["*"],
    )

    app.include_router(chat.router)
    app.include_router(context.router)
    app.include_router(actions.router)

    @app.get("/health", response_model=HealthResponse, tags=["system"])
    async def health() -> HealthResponse:
        qdrant_ok, points = await app.state.store.health_check()
        ollama_ok = await app.state.embedder.health_check()
        overall = "ok" if (qdrant_ok and ollama_ok) else "degraded"
        return HealthResponse(
            status=overall,
            version=__version__,
            qdrant_ok=qdrant_ok,
            qdrant_points=points,
            ollama_ok=ollama_ok,
            llm_model=cfg.llm_model,
            embedding_model=cfg.embedding_model,
        )

    return app


app = create_app()
