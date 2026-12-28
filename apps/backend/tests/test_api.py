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


def _build_test_app():
    cfg = Settings(app_env="test", qdrant_url="http://localhost:6333", routeros_allow_write=False)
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
