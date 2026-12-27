"""Ollama dense embeddings (qwen3-embedding:0.6b) and deterministic sparse vectors."""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter

import httpx

_TOKEN_RE = re.compile(r"[a-zA-Z0-9_/.-]{2,}")
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "are",
        "was",
        "were",
        "have",
        "has",
        "had",
        "not",
        "but",
        "you",
        "your",
        "can",
        "will",
        "into",
        "than",
        "then",
        "also",
        "when",
        "what",
        "which",
        "while",
        "where",
        "does",
    }
)
_SPARSE_HASH_SPACE = 2**20


def build_sparse_vector(text: str) -> tuple[list[int], list[float]]:
    """Build a deterministic BM25-like sparse vector for Qdrant hybrid search.

    Uses signed hashing into a 1M-dim sparse space with sublinear TF weighting.
    Requires zero GPU VRAM and handles exact RouterOS CLI tokens like
    `/ip/firewall/nat`, `dst-nat`, `vlan-filtering`, and error codes.
    """
    raw_tokens = _TOKEN_RE.findall(text.lower())
    tokens: list[str] = []
    for tok in raw_tokens:
        cleaned = tok.strip(".,;:()[]{}\"'")
        if len(cleaned) < 2 or cleaned in _STOPWORDS:
            continue
        tokens.append(cleaned)
        # Index path segments too so "/ip/firewall/filter" matches "firewall" & "filter"
        if "/" in cleaned:
            for seg in cleaned.split("/"):
                if len(seg) >= 2 and seg not in _STOPWORDS:
                    tokens.append(seg)

    if not tokens:
        return [], []

    counts = Counter(tokens)
    k1 = 1.5
    weighted: dict[int, float] = {}
    for tok, freq in counts.items():
        idx = int(hashlib.blake2b(tok.encode(), digest_size=4).hexdigest(), 16) % _SPARSE_HASH_SPACE
        tf_weight = (freq * (k1 + 1.0)) / (freq + k1)
        # Slightly boost RouterOS CLI tokens containing "/" or "-"
        if "/" in tok or "-" in tok:
            tf_weight *= 1.35
        weighted[idx] = weighted.get(idx, 0.0) + tf_weight

    # L2 normalize sparse vector for stable hybrid scoring
    norm = math.sqrt(sum(v * v for v in weighted.values())) or 1.0
    indices = sorted(weighted.keys())
    values = [round(weighted[i] / norm, 6) for i in indices]
    return indices, values


class OllamaEmbedder:
    """Async client for Ollama's /api/embed endpoint."""

    def __init__(
        self,
        base_url: str,
        model: str = "qwen3-embedding:0.6b",
        timeout: float = 120.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout

    async def embed_texts(self, texts: list[str], *, is_query: bool = False) -> list[list[float]]:
        """Embed a batch of texts using Ollama.

        For Qwen3-Embedding models, prefixing queries with a short retrieval
        instruction measurably improves asymmetric query-to-doc accuracy.
        """
        if not texts:
            return []

        if is_query and "qwen3-embedding" in self.model.lower():
            prepared = [
                f"Instruct: Retrieve the most relevant MikroTik RouterOS documentation passage.\nQuery: {t}"
                for t in texts
            ]
        else:
            prepared = texts

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(
                f"{self.base_url}/api/embed",
                json={"model": self.model, "input": prepared},
            )
            response.raise_for_status()
            data = response.json()
            embeddings = data.get("embeddings")
            if not isinstance(embeddings, list) or len(embeddings) != len(texts):
                raise ValueError(
                    f"Unexpected /api/embed response: expected {len(texts)} vectors, got {type(embeddings)}"
                )
            return embeddings

    async def embed_query(self, query: str) -> list[float]:
        """Embed a single user query."""
        vectors = await self.embed_texts([query], is_query=True)
        return vectors[0]

    async def health_check(self) -> bool:
        """Check whether Ollama is reachable."""
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(f"{self.base_url}/api/tags")
                return response.status_code == 200
        except httpx.HTTPError:
            return False
