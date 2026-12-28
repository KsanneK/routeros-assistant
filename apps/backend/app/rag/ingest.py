"""CLI pipeline to download, chunk, embed, and index manual.mikrotik.com/llms-full.txt."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import httpx

from app.config import get_settings
from app.logging_config import configure_logging
from app.rag.chunker import chunk_mikrotik_manual
from app.rag.embeddings import OllamaEmbedder
from app.rag.store import HybridQdrantStore

logger = logging.getLogger(__name__)


async def download_manual(url: str, target_path: Path) -> Path:
    """Download llms-full.txt to local disk for reproducible ingestion."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    logger.info("Downloading MikroTik manual from %s", url)
    async with httpx.AsyncClient(timeout=120.0, follow_redirects=True) as client:
        response = await client.get(url)
        response.raise_for_status()
        target_path.write_text(response.text, encoding="utf-8")
    logger.info("Saved %.2f MB to %s", len(response.text) / 1_048_576, target_path)
    return target_path


async def run_ingest(source_file: Path | None = None, force_download: bool = False) -> int:
    """Run full idempotent ingestion pipeline into Qdrant."""
    settings = get_settings()
    raw_file = source_file or (settings.data_raw_dir / "llms-full.txt")

    if force_download or not raw_file.exists():
        await download_manual(settings.mikrotik_manual_url, raw_file)
    else:
        logger.info("Using cached manual at %s", raw_file)

    raw_text = raw_file.read_text(encoding="utf-8")
    chunks = chunk_mikrotik_manual(
        raw_text,
        base_url="https://manual.mikrotik.com/docs",
        chunk_size=settings.ingest_chunk_size,
        chunk_overlap=settings.ingest_chunk_overlap,
    )
    logger.info("Parsed %d chunks from %s", len(chunks), raw_file)

    embedder = OllamaEmbedder(
        base_url=settings.ollama_base_url,
        model=settings.embedding_model,
        timeout=settings.llm_timeout_seconds,
    )
    store = HybridQdrantStore(
        url=settings.qdrant_url,
        collection_name=settings.qdrant_collection,
        embedding_dim=settings.qdrant_embedding_dim,
        api_key=settings.qdrant_api_key,
    )

    try:
        # Auto-detect embedding dimension from a tiny probe before creating collection
        probe = await embedder.embed_query("MikroTik RouterOS firewall filter")
        store.embedding_dim = len(probe)
        logger.info("Embedding model '%s' returned %d dimensions", embedder.model, len(probe))
        await store.ensure_collection()

        batch_size = settings.embedding_batch_size
        indexed = 0
        for start in range(0, len(chunks), batch_size):
            batch = chunks[start : start + batch_size]
            vectors = await embedder.embed_texts([c.text for c in batch], is_query=False)
            indexed += await store.upsert_chunks(batch, vectors)
            if indexed % (batch_size * 5) == 0 or indexed == len(chunks):
                logger.info(
                    "Indexed %d / %d chunks (%.1f%%)",
                    indexed,
                    len(chunks),
                    indexed * 100 / max(len(chunks), 1),
                )

        logger.info("Ingestion complete: %d chunks indexed in '%s'", indexed, store.collection_name)
        return indexed
    finally:
        await store.close()


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    asyncio.run(run_ingest())


if __name__ == "__main__":
    main()
