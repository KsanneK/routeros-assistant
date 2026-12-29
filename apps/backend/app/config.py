"""Typed application settings loaded from environment variables."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Central configuration for the FastAPI backend, RAG, Ollama, and RouterOS."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_env: str = "development"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    log_level: str = "INFO"
    quality_stats_enabled: bool = False
    quality_db_path: Path | None = Path("../../data/quality/quality.sqlite3")
    rag_eval_enabled: bool = False
    rag_eval_model: str = ""
    api_cors_origins: str = "chrome-extension://*,http://localhost:5173,http://127.0.0.1:8000"

    # Documentation ingestion
    mikrotik_manual_url: str = "https://manual.mikrotik.com/llms-full.txt"
    data_raw_dir: Path = Path("../../data/raw")
    ingest_chunk_size: int = Field(default=1400, ge=300, le=6000)
    ingest_chunk_overlap: int = Field(default=200, ge=0, le=1000)

    # Qdrant vector store
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: str | None = None
    qdrant_collection: str = "mikrotik_docs_v7"
    qdrant_embedding_dim: int = Field(default=1024, ge=64, le=4096)

    # Ollama LLM & embeddings
    ollama_base_url: str = "http://localhost:11434"
    llm_model: str = "qwen3.5:9b"
    llm_temperature: float = Field(default=0.0, ge=0.0, le=1.0)
    llm_max_tokens: int = Field(default=1536, ge=128, le=8192)
    llm_timeout_seconds: float = Field(default=120.0, ge=5.0, le=600.0)
    embedding_model: str = "qwen3-embedding:0.6b"
    embedding_batch_size: int = Field(default=32, ge=1, le=256)

    # RAG retrieval & anti-hallucination thresholds
    rag_top_k: int = Field(default=6, ge=1, le=20)
    rag_dense_limit: int = Field(default=20, ge=5, le=100)
    rag_sparse_limit: int = Field(default=20, ge=5, le=100)
    rag_min_score: float = Field(default=0.25, ge=0.0, le=1.0)
    rag_context_boost: float = Field(default=0.12, ge=0.0, le=0.5)
    rag_query_rewrite: bool = True
    rag_rerank: bool = True
    rag_rerank_candidates: int = Field(default=15, ge=5, le=40)

    # RouterOS REST API defaults
    routeros_base_url: str | None = None
    routeros_username: str | None = None
    routeros_password: str | None = None
    routeros_verify_tls: bool = True
    routeros_timeout_seconds: float = Field(default=15.0, ge=2.0, le=60.0)
    routeros_action_key: str | None = None
    routeros_allow_write: bool = False
    routeros_require_safe_mode: bool = True

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.api_cors_origins.split(",") if o.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached singleton settings instance."""
    return Settings()
