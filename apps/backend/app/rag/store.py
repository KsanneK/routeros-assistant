"""Qdrant hybrid vector store (dense + sparse RRF fusion + WebFig context boost)."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from qdrant_client import AsyncQdrantClient, models

from app.rag.chunker import DocChunk, is_low_value_chunk
from app.rag.embeddings import OllamaEmbedder, build_sparse_vector
from app.schemas import Citation, WebFigContext

logger = logging.getLogger(__name__)

DENSE_VECTOR_NAME = "dense"
SPARSE_VECTOR_NAME = "sparse"


@dataclass(slots=True)
class RetrievedChunk:
    chunk_id: str
    title: str
    heading_path: str
    source_url: str
    routeros_path: str | None
    text: str
    score: float


def normalize_webfig_path(context: WebFigContext | None) -> str | None:
    """Convert a WebFig menu/path (e.g. 'IP > Firewall' or '#IP:Firewall.Filter') to '/ip/firewall'."""
    if context is None:
        return None
    raw = (context.active_path or context.active_menu or "").strip()
    if not raw:
        return None

    cleaned = raw.lstrip("#").replace(":", "/").replace(">", "/").replace(".", "/")
    segments = [seg.strip().lower().replace(" ", "-") for seg in cleaned.split("/") if seg.strip()]
    if not segments:
        return None
    return "/" + "/".join(segments)


class HybridQdrantStore:
    """Manages hybrid dense + sparse Qdrant collection for MikroTik documentation."""

    def __init__(
        self,
        url: str,
        collection_name: str,
        embedding_dim: int = 1024,
        api_key: str | None = None,
    ) -> None:
        self.url = url
        self.collection_name = collection_name
        self.embedding_dim = embedding_dim
        self.client = AsyncQdrantClient(url=url, api_key=api_key or None)

    async def ensure_collection(self) -> None:
        """Create hybrid dense + sparse collection if it does not already exist."""
        exists = await self.client.collection_exists(self.collection_name)
        if exists:
            return

        logger.info(
            "Creating Qdrant collection '%s' (dim=%d, dense+sparse)",
            self.collection_name,
            self.embedding_dim,
        )
        await self.client.create_collection(
            collection_name=self.collection_name,
            vectors_config={
                DENSE_VECTOR_NAME: models.VectorParams(
                    size=self.embedding_dim,
                    distance=models.Distance.COSINE,
                )
            },
            sparse_vectors_config={
                SPARSE_VECTOR_NAME: models.SparseVectorParams(
                    index=models.SparseIndexParams(on_disk=False)
                )
            },
        )
        await self.client.create_payload_index(
            collection_name=self.collection_name,
            field_name="routeros_path",
            field_schema=models.PayloadSchemaType.KEYWORD,
        )

    async def upsert_chunks(self, chunks: list[DocChunk], dense_vectors: list[list[float]]) -> int:
        """Upsert a batch of chunks with both dense and sparse vectors."""
        points: list[models.PointStruct] = []
        for chunk, vec in zip(chunks, dense_vectors, strict=True):
            sp_indices, sp_values = build_sparse_vector(chunk.text)
            points.append(
                models.PointStruct(
                    id=chunk.chunk_id,
                    vector={
                        DENSE_VECTOR_NAME: vec,
                        SPARSE_VECTOR_NAME: models.SparseVector(
                            indices=sp_indices, values=sp_values
                        ),
                    },
                    payload={
                        "title": chunk.title,
                        "heading_path": chunk.heading_path,
                        "source_url": chunk.source_url,
                        "routeros_path": chunk.routeros_path,
                        "text": chunk.text,
                        "content_hash": chunk.content_hash,
                    },
                )
            )

        await self.client.upsert(collection_name=self.collection_name, points=points, wait=True)
        return len(points)

    async def hybrid_search(
        self,
        query: str,
        embedder: OllamaEmbedder,
        *,
        top_k: int = 6,
        dense_limit: int = 20,
        sparse_limit: int = 20,
        context: WebFigContext | None = None,
        context_boost: float = 0.12,
    ) -> list[RetrievedChunk]:
        """Run hybrid dense + sparse search fused with Reciprocal Rank Fusion."""
        query_dense = await embedder.embed_query(query)
        sp_indices, sp_values = build_sparse_vector(query)

        prefetch: list[models.Prefetch] = [
            models.Prefetch(
                query=query_dense,
                using=DENSE_VECTOR_NAME,
                limit=dense_limit,
            )
        ]
        if sp_indices:
            prefetch.append(
                models.Prefetch(
                    query=models.SparseVector(indices=sp_indices, values=sp_values),
                    using=SPARSE_VECTOR_NAME,
                    limit=sparse_limit,
                )
            )

        # Run hybrid RRF for ranking AND fetch dense cosine similarities in parallel
        # so displayed confidence reflects true semantic relevance rather than raw 1/(rank+2).
        candidate_limit = max(top_k * 5, 30)
        response = await self.client.query_points(
            collection_name=self.collection_name,
            prefetch=prefetch,
            query=models.FusionQuery(fusion=models.Fusion.RRF),
            limit=candidate_limit,
            with_payload=True,
        )
        dense_response = await self.client.query_points(
            collection_name=self.collection_name,
            query=query_dense,
            using=DENSE_VECTOR_NAME,
            limit=candidate_limit,
            with_payload=False,
        )
        dense_scores: dict[str, float] = {
            str(pt.id): float(pt.score or 0.0) for pt in dense_response.points
        }

        normalized_ctx = normalize_webfig_path(context)
        results: list[RetrievedChunk] = []

        for point in response.points:
            payload = point.payload or {}
            heading_path = str(payload.get("heading_path", ""))
            text = str(payload.get("text", ""))
            if is_low_value_chunk(heading_path, text):
                continue

            pid = str(point.id)
            raw_rrf = float(point.score or 0.0)
            # Prefer real cosine similarity when present; fall back to scaled RRF.
            score = dense_scores.get(pid, min(1.0, raw_rrf * 1.6))
            score = max(0.0, min(1.0, score))
            ros_path = payload.get("routeros_path")

            if (
                normalized_ctx
                and isinstance(ros_path, str)
                and (
                    ros_path.lower().startswith(normalized_ctx)
                    or normalized_ctx.startswith(ros_path.lower())
                )
            ):
                score = min(1.0, score + context_boost)

            results.append(
                RetrievedChunk(
                    chunk_id=pid,
                    title=str(payload.get("title", "MikroTik Docs")),
                    heading_path=heading_path,
                    source_url=str(payload.get("source_url", "https://manual.mikrotik.com")),
                    routeros_path=ros_path if isinstance(ros_path, str) else None,
                    text=text,
                    score=round(score, 4),
                )
            )

        results.sort(key=lambda r: r.score, reverse=True)
        return results[:top_k]

    async def count_points(self) -> int:
        try:
            exists = await self.client.collection_exists(self.collection_name)
            if not exists:
                return 0
            info = await self.client.get_collection(self.collection_name)
            return int(info.points_count or 0)
        except Exception:
            return 0

    async def health_check(self) -> tuple[bool, int]:
        try:
            count = await self.count_points()
            return True, count
        except Exception:
            return False, 0

    async def close(self) -> None:
        await self.client.close()


def to_citations(chunks: list[RetrievedChunk]) -> list[Citation]:
    """Convert retrieved chunks into public API Citation models."""
    citations: list[Citation] = []
    for idx, ch in enumerate(chunks, start=1):
        snippet = ch.text.strip().replace("\n", " ")
        if len(snippet) > 280:
            snippet = snippet[:277].rstrip() + "..."
        citations.append(
            Citation(
                id=f"C{idx}",
                title=ch.title,
                heading_path=ch.heading_path,
                source_url=ch.source_url,
                score=ch.score,
                snippet=snippet,
                routeros_path=ch.routeros_path,
            )
        )
    return citations
