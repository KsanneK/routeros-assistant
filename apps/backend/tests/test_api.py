"""API integration tests using FastAPI TestClient with mocked RAG dependencies."""

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.rag.store import RetrievedChunk
from app.schemas import ActionProposal


class _FakeStore:
    async def ensure_collection(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def health_check(self) -> tuple[bool, int]:
        return True, 1234

    async def hybrid_search(self, *args, **kwargs):
        return [
            RetrievedChunk(
                chunk_id="id-1",
                title="Firewall Filter",
                heading_path="Firewall Filter > Basic Rules",
                source_url="https://manual.mikrotik.com/docs/firewall/filter",
                routeros_path="/ip/firewall/filter",
                text="Use action=drop with connection-state=invalid to drop invalid packets.",
                score=0.82,
            )
        ]


class _FakeEmbedder:
    async def health_check(self) -> bool:
        return True


class _FakeLLM:
    async def chat(self, messages, *, format_json: bool = False) -> str:
        if format_json:
            return '{"proposals": []}'
        return "To drop invalid packets use a rule with `action=drop` and `connection-state=invalid` [C1]."


def _build_test_app(*, quality=False):
    cfg = Settings(
        app_env="test",
        quality_stats_enabled=quality,
        rag_query_rewrite=False,
        qdrant_url="http://localhost:6333",
        routeros_allow_write=False,
    )
    app = create_app(cfg)
    app.state.store = _FakeStore()
    app.state.embedder = _FakeEmbedder()
    app.state.llm = _FakeLLM()
    app.state.orchestrator.store = app.state.store
    app.state.orchestrator.embedder = app.state.embedder
    app.state.orchestrator.llm = app.state.llm
    return app


def test_health_and_context_endpoints() -> None:
    with TestClient(_build_test_app()) as client:
        res = client.get("/health")
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "ok"
        assert body["qdrant_points"] == 1234

        ctx = client.post(
            "/api/v1/context",
            json={
                "url": "https://192.168.88.1/webfig/#IP:Firewall.Filter",
                "active_path": "IP:Firewall.Filter",
            },
        )
        assert ctx.status_code == 200
        assert ctx.json()["normalized_path"] == "/ip/firewall/filter"


def test_chat_endpoint_returns_grounded_answer() -> None:
    with TestClient(_build_test_app()) as client:
        res = client.post(
            "/api/v1/chat",
            json={
                "question": "How do I drop invalid packets in RouterOS firewall?",
                "include_proposals": False,
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["grounded"] is True
        assert "[C1]" in body["answer"]
        assert (
            body["citations"][0]["source_url"] == "https://manual.mikrotik.com/docs/firewall/filter"
        )


def test_apply_action_dry_run_and_write_guard() -> None:
    prop = ActionProposal(
        id="prop-123",
        summary="Drop invalid packets",
        operation="add",
        rest_path="/rest/ip/firewall/filter",
        cli_command="/ip firewall filter add chain=input connection-state=invalid action=drop",
        payload={"chain": "input", "connection-state": "invalid", "action": "drop"},
        rollback_command='/ip firewall filter remove [find where comment="copilot"]',
    )
    with TestClient(_build_test_app()) as client:
        dry = client.post(
            "/api/v1/actions/apply", json={"proposal": prop.model_dump(), "dry_run": True}
        )
        assert dry.status_code == 200
        assert dry.json()["status"] == "dry_run"

        blocked = client.post(
            "/api/v1/actions/apply",
            json={"proposal": prop.model_dump(), "dry_run": False, "confirmed": True},
        )
        assert blocked.status_code == 200
        assert blocked.json()["status"] == "blocked"


def test_quality_opt_in_and_empty_window():
    with TestClient(_build_test_app()) as client:
        assert client.get("/api/v1/quality").status_code == 404
    with TestClient(_build_test_app(quality=True)) as client:
        stats = client.get("/api/v1/quality").json()
        assert stats["requests"] == 0
        assert stats["grounded_rate"] is None
        assert stats["p95_latency_ms"] is None
        assert client.get("/api/v1/quality?transport=invalid").status_code == 422


def test_quality_counts_generated_answers_and_raw_citations(capsys):
    app = _build_test_app(quality=True)

    async def stream(messages):
        yield "private-output [C"
        yield "88] [C88]"

    app.state.llm.chat_stream = stream
    payload = {"question": "private-question"}
    with TestClient(app) as client:
        res = client.post("/api/v1/chat", json=payload)
        assert res.status_code == 200
        streamed = client.post("/api/v1/chat/stream", json=payload)
        assert streamed.headers["x-request-id"] != res.headers["x-request-id"]
        assert '"answer": "private-output"' in streamed.text
        stats = client.get("/api/v1/quality").json()
        assert stats["requests"] == stats["outcomes"]["generated"] == 2
        assert stats["grounded_rate"] == 0.5
        assert stats["invalid_citation_rate"] == stats["missing_citation_rate"] == 0.5
        assert stats["mean_confidence"] == 0.5605
        assert stats["p95_first_token_ms"] >= 0
        assert stats["p95_latency_ms"] >= stats["p95_retrieval_ms"]
        assert client.get("/api/v1/quality?transport=json").json()["grounded_rate"] == 1
        assert client.get("/api/v1/quality?transport=sse").json()["grounded_rate"] == 0
        logs = capsys.readouterr().out
        assert logs.count("chat_quality") == 2
        assert streamed.headers["x-request-id"] in logs
        assert '"invalid_ids": 1' in logs
        assert "private-" not in logs + str(stats)


def test_refusals_and_errors_do_not_dilute_answer_metrics():
    from unittest.mock import AsyncMock

    app = _build_test_app(quality=True)
    chunks = [
        RetrievedChunk(
            chunk_id="low",
            title="Test",
            heading_path="Test",
            source_url="https://example.org",
            routeros_path=None,
            text="Test",
            score=0.01,
        )
    ]
    payload = {"question": "Show firewall rules"}
    with TestClient(app) as client:
        app.state.store.hybrid_search = AsyncMock(return_value=[])
        assert client.post("/api/v1/chat", json=payload).status_code == 200
        app.state.store.hybrid_search.return_value = chunks
        assert '"type": "done"' in client.post("/api/v1/chat/stream", json=payload).text
        app.state.store.hybrid_search.side_effect = RuntimeError("offline")
        assert client.post("/api/v1/chat", json=payload).status_code == 502
        assert '"type": "error"' in client.post("/api/v1/chat/stream", json=payload).text
        stats = client.get("/api/v1/quality").json()
        assert stats["outcomes"] == dict(
            generated=0, no_results=1, low_score=1, error=2, interrupted=0
        )
        assert stats["refusal_rate"] == 1
        assert stats["mean_confidence"] is None
        assert stats["grounded_rate"] is None


async def test_closed_stream_records_interruption():
    from fastapi import Request

    from app.api.chat import chat_stream
    from app.schemas import ChatRequest

    app = _build_test_app(quality=True)
    response = await chat_stream(
        ChatRequest(question="Show firewall rules"), Request({"type": "http", "app": app})
    )
    await anext(response.body_iterator)
    await response.body_iterator.aclose()
    stats = app.state.quality.summary()
    assert stats["requests"] == stats["outcomes"]["interrupted"] == 1
    assert stats["refusal_rate"] is None
