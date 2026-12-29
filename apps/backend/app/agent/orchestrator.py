"""Agent orchestrator combining hybrid RAG, Ollama (qwen3.5:9b), and guardrails."""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx

from app.agent.guardrails import evaluate_grounding, strip_invalid_citations
from app.agent.prompts import (
    INTENT_SYSTEM_PROMPT,
    PROPOSAL_SYSTEM_PROMPT,
    QUERY_REWRITE_SYSTEM_PROMPT,
    RAG_SYSTEM_PROMPT,
    RERANK_SYSTEM_PROMPT,
    build_rag_user_prompt,
)
from app.config import Settings
from app.evaluation import Sample
from app.quality import Observation
from app.rag.embeddings import OllamaEmbedder
from app.rag.store import HybridQdrantStore, RetrievedChunk, normalize_webfig_path, to_citations
from app.routeros.validator import (
    build_rollback_command,
    classify_risk,
    validate_rest_path,
)
from app.schemas import (
    ActionProposal,
    ChatMessage,
    ChatResponse,
    Citation,
    WebFigContext,
)

logger = logging.getLogger(__name__)


class OllamaChatClient:
    """Minimal async client for Ollama /api/chat supporting qwen3.5:9b."""

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        temperature: float = 0.0,
        max_tokens: int = 1536,
        timeout: float = 120.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        format_json: bool = False,
        max_tokens: int | None = None,
    ) -> str:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "think": False,
            "options": {
                "temperature": self.temperature,
                "num_predict": max_tokens if max_tokens is not None else self.max_tokens,
            },
        }
        if format_json:
            payload["format"] = "json"

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(f"{self.base_url}/api/chat", json=payload)
            response.raise_for_status()
            data = response.json()
            return str(data.get("message", {}).get("content", "")).strip()

    async def chat_stream(
        self,
        messages: list[dict[str, str]],
    ) -> AsyncIterator[str]:
        """Stream assistant tokens from Ollama /api/chat line-by-line."""
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "think": False,
            "options": {
                "temperature": self.temperature,
                "num_predict": self.max_tokens,
            },
        }
        async with (
            httpx.AsyncClient(timeout=self.timeout) as client,
            client.stream("POST", f"{self.base_url}/api/chat", json=payload) as response,
        ):
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line.strip():
                    continue
                data = json.loads(line)
                chunk = data.get("message", {}).get("content", "")
                if chunk:
                    yield str(chunk)
                if data.get("done"):
                    break


def _format_webfig_hint(context: WebFigContext | None) -> str | None:
    if context is None:
        return None
    lines: list[str] = []
    if context.active_menu:
        lines.append(f"- Active menu: {context.active_menu}")
    normalized = normalize_webfig_path(context)
    if normalized:
        lines.append(f"- RouterOS path: {normalized}")
    if context.routeros_version:
        lines.append(f"- RouterOS version: {context.routeros_version}")
    if context.selected_item:
        lines.append(f"- Selected item: {context.selected_item}")
    return "\n".join(lines) if lines else None


class RagOrchestrator:
    """Coordinates retrieval, grounded answer generation, and safe action proposals."""

    def __init__(
        self,
        settings: Settings,
        store: HybridQdrantStore,
        embedder: OllamaEmbedder,
        llm: OllamaChatClient,
    ) -> None:
        self.settings = settings
        self.store = store
        self.embedder = embedder
        self.llm = llm

    @classmethod
    def from_settings(cls, cfg: Settings) -> RagOrchestrator:
        """Create isolated retrieval and generation clients for a given configuration."""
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

        return cls(cfg, store, embedder, llm)

    async def _rewrite_query(self, question: str, context: WebFigContext | None) -> str:
        """Rewrite/translate user question into a concise English RouterOS v7 search query."""
        if not self.settings.rag_query_rewrite:
            return question

        hint = normalize_webfig_path(context)
        user_content = f"Question: {question}"
        if hint:
            user_content += f"\nActive WebFig path: {hint}"

        try:
            rewritten = await self.llm.chat(
                [
                    {"role": "system", "content": QUERY_REWRITE_SYSTEM_PROMPT},
                    {"role": "user", "content": user_content},
                ],
                max_tokens=64,
            )
            cleaned = rewritten.strip().strip("\"'`").splitlines()[0].strip()
            if len(cleaned) >= 3:
                logger.info("Query rewritten")
                return cleaned
        except Exception as exc:
            logger.warning("Query rewrite failed, falling back to original query: %s", exc)
        return question

    async def _rerank_chunks(
        self,
        query: str,
        candidates: list[RetrievedChunk],
        top_k: int,
    ) -> list[RetrievedChunk]:
        """Rerank retrieved chunks using the local LLM (listwise JSON ranking)."""
        if not self.settings.rag_rerank or len(candidates) <= 1:
            return candidates[:top_k]

        lines: list[str] = [f"Query: {query}", "", "Candidates:"]
        for idx, ch in enumerate(candidates, start=1):
            preview = ch.text.strip().replace("\n", " ")
            if len(preview) > 320:
                preview = preview[:317].rstrip() + "..."
            lines.append(f"{idx}. [{ch.heading_path}] {preview}")

        try:
            raw = await self.llm.chat(
                [
                    {"role": "system", "content": RERANK_SYSTEM_PROMPT},
                    {"role": "user", "content": "\n".join(lines)},
                ],
                format_json=True,
                max_tokens=128,
            )
            data = json.loads(raw)
            order = data.get("order")
            if not isinstance(order, list):
                return candidates[:top_k]

            seen: set[int] = set()
            ranked: list[RetrievedChunk] = []
            for item in order:
                if isinstance(item, int) and 1 <= item <= len(candidates) and item not in seen:
                    seen.add(item)
                    ranked.append(candidates[item - 1])

            for idx, ch in enumerate(candidates, start=1):
                if idx not in seen:
                    ranked.append(ch)

            logger.info("Reranked %d candidates -> top %d", len(candidates), top_k)
            return ranked[:top_k]
        except Exception as exc:
            logger.warning("Reranking failed, falling back to hybrid order: %s", exc)
            return candidates[:top_k]

    async def _retrieve(
        self,
        query: str,
        context: WebFigContext | None,
        top_k: int | None = None,
        observation: Observation | None = None,
    ) -> tuple[list[RetrievedChunk], list[Citation]]:
        started = time.perf_counter()
        k = top_k or self.settings.rag_top_k
        search_query = await self._rewrite_query(query, context)
        rewritten = time.perf_counter()
        fetch_k = max(k, self.settings.rag_rerank_candidates) if self.settings.rag_rerank else k
        candidates = await self.store.hybrid_search(
            query=search_query,
            embedder=self.embedder,
            top_k=fetch_k,
            dense_limit=self.settings.rag_dense_limit,
            sparse_limit=self.settings.rag_sparse_limit,
            context=context,
            context_boost=self.settings.rag_context_boost,
        )
        searched = time.perf_counter()
        chunks = await self._rerank_chunks(search_query, candidates, top_k=k)
        if observation is not None:
            ranked = time.perf_counter()
            observation.rewrite_ms = int((rewritten - started) * 1000)
            observation.search_ms = int((searched - rewritten) * 1000)
            observation.rerank_ms = int((ranked - searched) * 1000)
            observation.retrieval_ms = int((ranked - started) * 1000)
            observation.retrieval_count = len(chunks)
            observation.top_score = max((c.score for c in chunks), default=None)
        return chunks, to_citations(chunks)

    async def answer_question(
        self,
        question: str,
        *,
        history: list[ChatMessage] | None = None,
        context: WebFigContext | None = None,
        top_k: int | None = None,
        include_proposals: bool = True,
        sample: Sample | None = None,
        observation: Observation | None = None,
    ) -> ChatResponse:
        started = time.perf_counter()
        chunks, citations = await self._retrieve(question, context, top_k, observation)

        if not chunks:
            return ChatResponse(
                answer=(
                    "No matching excerpts were found in the indexed MikroTik documentation. "
                    "Make sure ingestion has been executed (`make ingest`) and try rephrasing the question."
                ),
                grounded=False,
                confidence=0.0,
                citations=[],
                proposals=[],
                warnings=["No search results returned from Qdrant."],
                model=self.settings.llm_model,
                embedding_model=self.settings.embedding_model,
                retrieval_count=0,
                latency_ms=int((time.perf_counter() - started) * 1000),
            )

        top_score = max(c.score for c in chunks)
        if top_score < self.settings.rag_min_score:
            return ChatResponse(
                answer=(
                    "No sufficiently relevant excerpt was found in the MikroTik documentation to answer "
                    "without risking hallucination. Try specifying a section name or RouterOS v7 command "
                    "(e.g. `/ip firewall filter`, `wireguard`, `vlan-filtering`)."
                ),
                grounded=False,
                confidence=round(top_score, 3),
                citations=citations,
                proposals=[],
                warnings=[
                    f"Top match score ({top_score:.2f}) is below threshold ({self.settings.rag_min_score:.2f})."
                ],
                model=self.settings.llm_model,
                embedding_model=self.settings.embedding_model,
                retrieval_count=len(chunks),
                latency_ms=int((time.perf_counter() - started) * 1000),
            )

        context_blocks = [
            (cit.id, ch.heading_path, ch.text) for cit, ch in zip(citations, chunks, strict=True)
        ]
        user_prompt = build_rag_user_prompt(question, context_blocks, _format_webfig_hint(context))

        messages: list[dict[str, str]] = [{"role": "system", "content": RAG_SYSTEM_PROMPT}]
        for msg in (history or [])[-6:]:
            messages.append({"role": msg.role, "content": msg.content})
        messages.append({"role": "user", "content": user_prompt})

        raw_answer = await self.llm.chat(messages)
        report = evaluate_grounding(raw_answer, citations, min_score=self.settings.rag_min_score)
        if observation is not None:
            observation.generated(report)
        clean_answer = strip_invalid_citations(raw_answer, {c.id for c in citations})
        if sample is not None:
            sample.answer = clean_answer
            sample.excerpts = context_blocks

        proposals: list[ActionProposal] = []
        if include_proposals:
            proposals = await self._chat_proposals(
                question, chunks, citations, context, report.warnings
            )

        return ChatResponse(
            answer=clean_answer,
            grounded=report.grounded,
            confidence=report.confidence,
            citations=citations,
            proposals=proposals,
            warnings=report.warnings,
            model=self.settings.llm_model,
            embedding_model=self.settings.embedding_model,
            retrieval_count=len(chunks),
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    async def stream_question(
        self,
        question: str,
        *,
        history: list[ChatMessage] | None = None,
        context: WebFigContext | None = None,
        top_k: int | None = None,
        include_proposals: bool = True,
        sample: Sample | None = None,
        observation: Observation | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield structured SSE event dicts for a streaming grounded RAG response."""
        started = time.perf_counter()
        chunks, citations = await self._retrieve(question, context, top_k, observation)

        if not chunks:
            answer = (
                "No matching excerpts were found in the indexed MikroTik documentation. "
                "Make sure ingestion has been executed (`make ingest`) and try rephrasing the question."
            )
            yield {"type": "citations", "citations": [], "retrieval_count": 0}
            yield {"type": "token", "content": answer}
            yield {
                "type": "done",
                "answer": answer,
                "grounded": False,
                "confidence": 0.0,
                "warnings": ["No search results returned from Qdrant."],
                "proposals": [],
                "model": self.settings.llm_model,
                "embedding_model": self.settings.embedding_model,
                "latency_ms": int((time.perf_counter() - started) * 1000),
            }
            return

        yield {
            "type": "citations",
            "citations": [c.model_dump() for c in citations],
            "retrieval_count": len(chunks),
        }

        top_score = max(c.score for c in chunks)
        if top_score < self.settings.rag_min_score:
            answer = (
                "No sufficiently relevant excerpt was found in the MikroTik documentation to answer "
                "without risking hallucination. Try specifying a section name or RouterOS v7 command "
                "(e.g. `/ip firewall filter`, `wireguard`, `vlan-filtering`)."
            )
            yield {"type": "token", "content": answer}
            yield {
                "type": "done",
                "answer": answer,
                "grounded": False,
                "confidence": round(top_score, 3),
                "warnings": [
                    f"Top match score ({top_score:.2f}) is below threshold ({self.settings.rag_min_score:.2f})."
                ],
                "proposals": [],
                "model": self.settings.llm_model,
                "embedding_model": self.settings.embedding_model,
                "latency_ms": int((time.perf_counter() - started) * 1000),
            }
            return

        context_blocks = [
            (cit.id, ch.heading_path, ch.text) for cit, ch in zip(citations, chunks, strict=True)
        ]
        user_prompt = build_rag_user_prompt(question, context_blocks, _format_webfig_hint(context))

        messages: list[dict[str, str]] = [{"role": "system", "content": RAG_SYSTEM_PROMPT}]
        for msg in (history or [])[-6:]:
            messages.append({"role": msg.role, "content": msg.content})
        messages.append({"role": "user", "content": user_prompt})

        collected: list[str] = []
        async for token in self.llm.chat_stream(messages):
            collected.append(token)
            yield {"type": "token", "content": token}

        raw_answer = "".join(collected).strip()
        report = evaluate_grounding(raw_answer, citations, min_score=self.settings.rag_min_score)
        if observation is not None:
            observation.generated(report)
        clean_answer = strip_invalid_citations(raw_answer, {c.id for c in citations})
        if sample is not None:
            sample.answer = clean_answer
            sample.excerpts = context_blocks

        proposals: list[ActionProposal] = []
        if include_proposals:
            proposals = await self._chat_proposals(
                question, chunks, citations, context, report.warnings
            )

        yield {
            "type": "done",
            "answer": clean_answer,
            "grounded": report.grounded,
            "confidence": report.confidence,
            "warnings": report.warnings,
            "proposals": [p.model_dump() for p in proposals],
            "model": self.settings.llm_model,
            "embedding_model": self.settings.embedding_model,
            "latency_ms": int((time.perf_counter() - started) * 1000),
        }

    async def _chat_proposals(
        self,
        question: str,
        chunks: list[RetrievedChunk],
        citations: list[Citation],
        context: WebFigContext | None,
        warnings: list[str],
    ) -> list[ActionProposal]:
        """Classify the original message in isolation. Intent never authorizes a write."""
        try:
            raw = await self.llm.chat(
                [
                    {"role": "system", "content": INTENT_SYSTEM_PROMPT},
                    {"role": "user", "content": question},
                ],
                format_json=True,
                max_tokens=32,
            )
            result = json.loads(raw)
            if result not in (
                {"intent": "change"},
                {"intent": "information"},
                {"intent": "unclear"},
            ):
                raise ValueError("Invalid intent")
        except Exception:
            logger.warning("Ollama intent classification failed")
            warnings.append("Could not classify this request. No change was proposed.")
            return []

        if result["intent"] == "information":
            return []
        if result["intent"] == "unclear":
            warnings.append(
                "For a change proposal, specify the target and the desired configuration."
            )
            return []
        proposals = await self._generate_proposals(question, chunks, citations, context)
        if not proposals:
            warnings.append(
                "Change requested, but no valid proposal was generated. Check the target and required fields."
            )
        return proposals

    async def propose_actions(
        self, goal: str, context: WebFigContext | None = None
    ) -> tuple[list[ActionProposal], list[Citation], bool, list[str]]:
        chunks, citations = await self._retrieve(goal, context, top_k=self.settings.rag_top_k)
        if not chunks or max(c.score for c in chunks) < self.settings.rag_min_score:
            return (
                [],
                citations,
                False,
                ["Insufficient matching documentation to safely generate a configuration change."],
            )
        proposals = await self._generate_proposals(goal, chunks, citations, context)
        return proposals, citations, bool(proposals), []

    async def _generate_proposals(
        self,
        goal: str,
        chunks: list[RetrievedChunk],
        citations: list[Citation],
        context: WebFigContext | None,
    ) -> list[ActionProposal]:
        context_blocks = [
            (cit.id, ch.heading_path, ch.text) for cit, ch in zip(citations, chunks, strict=True)
        ]
        prompt = build_rag_user_prompt(goal, context_blocks, _format_webfig_hint(context))

        try:
            raw = await self.llm.chat(
                [
                    {"role": "system", "content": PROPOSAL_SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ],
                format_json=True,
            )
            data = json.loads(raw)
        except Exception as exc:
            logger.warning("Failed to parse action proposal JSON: %s", exc)
            return []

        if not isinstance(data, dict):
            return []
        raw_items = data.get("proposals", [])
        if not isinstance(raw_items, list):
            return []

        proposals: list[ActionProposal] = []
        for item in raw_items[:3]:
            if not isinstance(item, dict):
                continue
            rest_path = str(item.get("rest_path", "")).strip()
            operation = str(item.get("operation", "")).strip().lower()
            if operation not in {"add", "set", "remove", "enable", "disable"}:
                continue

            ok, err = validate_rest_path(rest_path)
            warnings = (
                [w for w in item["warnings"] if isinstance(w, str)]
                if isinstance(item.get("warnings"), list)
                else []
            )
            if not ok and err:
                warnings.append(f"Blocked automatically: {err}")
                continue

            payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
            risk = classify_risk(rest_path, operation)
            rollback = build_rollback_command(rest_path, operation, payload)

            proposals.append(
                ActionProposal(
                    id=f"prop-{uuid.uuid4().hex[:8]}",
                    summary=str(item.get("summary", "Proposed RouterOS change")),
                    operation=operation,  # type: ignore[arg-type]
                    rest_path=rest_path,
                    cli_command=str(item.get("cli_command", "")),
                    payload=payload,
                    rollback_command=rollback,
                    risk_level=risk,
                    requires_confirmation=True,
                    warnings=warnings,
                    citations=citations[:3],
                )
            )
        return proposals
