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
    async def chat(self, messages, *, format_json: bool = False, max_tokens=None) -> str:
        if max_tokens == 32:
            return '{"intent":"information"}'
        if format_json:
            return '{"proposals": []}'
        return "To drop invalid packets use a rule with `action=drop` and `connection-state=invalid` [C1]."


def _build_test_app(*, quality=False, evaluate=False, db_path=None):
    cfg = Settings(
        app_env="test",
        quality_stats_enabled=quality,
        quality_db_path=db_path,
        rag_eval_enabled=evaluate,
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


def test_vote_change_removal_and_expiry():
    from app.quality import QualityWindow

    app = _build_test_app(quality=True)
    app.state.quality = QualityWindow(capacity=1)
    with TestClient(app) as client:
        response = client.post("/api/v1/chat", json={"question": "Explain filtering"})
        request_id = response.headers["x-request-id"]

        def vote(value):
            return client.post("/api/v1/feedback", json={"request_id": request_id, "vote": value})

        assert vote("bad").status_code == 422
        assert vote("up").status_code == vote("up").status_code == 200
        assert client.get("/api/v1/quality").json()["feedback"]["up"] == 1
        assert vote("down").status_code == 200
        assert client.get("/api/v1/quality").json()["feedback"] == {
            "up": 0,
            "down": 1,
            "coverage": 1,
            "positive_rate": 0,
        }
        assert vote(None).status_code == 200
        assert client.get("/api/v1/quality").json()["feedback"]["positive_rate"] is None
        client.post("/api/v1/chat", json={"question": "Explain VLANs"})
        assert vote("up").status_code == 404


def test_local_evaluation_and_votes_for_both_transports(capsys):
    import json
    from unittest.mock import AsyncMock

    app = _build_test_app(quality=True, evaluate=True)

    async def stream(messages):
        yield "private-output [C1] [C98]"

    app.state.llm.chat_stream = stream
    judge = AsyncMock(return_value='{"faithfulness":3,"answer_relevance":4,"relevant_ids":["C1"]}')
    app.state.evaluator.client.chat = judge
    with TestClient(app) as client:
        for path in ("/api/v1/chat", "/api/v1/chat/stream"):
            response = client.post(path, json={"question": "private-question"})
            request_id = response.headers["x-request-id"]
            assert client.post(
                "/api/v1/feedback", json={"request_id": request_id, "vote": "down"}
            ).is_success
            detail = client.get(f"/api/v1/quality/{request_id}").json()
            assert detail["status"] == "completed"
            assert detail["scores"]["faithfulness"] == 0.75
        assert '"evaluation_available": true' in response.text
        assert judge.await_count == 2
        data = json.loads(judge.call_args.args[0][1]["content"])
        assert data["answer"] == "private-output [C1]"
        assert data["excerpts"][0]["id"] == "C1"
        assert data["excerpts"][0]["text"].startswith("Use action=drop")
        results = client.get("/api/v1/quality?transport=sse").json()["evaluation"]
        assert results["by_vote"]["down"]["count"] == 1
        assert results["by_vote"]["up"]["means"]["faithfulness"] is None
        assert results["means"]["context_precision"] == 1
        assert "private-" not in capsys.readouterr().out


def test_refusal_is_rateable_but_not_judged_and_errors_are_not_rateable():
    from unittest.mock import AsyncMock

    app = _build_test_app(evaluate=True)
    app.state.evaluator.client.chat = AsyncMock()
    app.state.store.hybrid_search = AsyncMock(return_value=[])
    with TestClient(app) as client:
        for expected in [200, 404]:
            res = client.post("/api/v1/chat", json={"question": "Show routes"})
            request_id = res.headers["x-request-id"]
            assert (
                client.post(
                    "/api/v1/feedback", json={"request_id": request_id, "vote": "up"}
                ).status_code
                == expected
            )
            assert client.get(f"/api/v1/quality/{request_id}").status_code == 404
            app.state.store.hybrid_search.side_effect = RuntimeError("offline")
        app.state.evaluator.client.chat.assert_not_awaited()


def test_restart_restores_scores_and_feedback_without_chat_text(tmp_path):
    import sqlite3
    from contextlib import closing
    from unittest.mock import AsyncMock

    path = tmp_path / "nested" / "quality.sqlite3"
    app = _build_test_app(quality=True, evaluate=True, db_path=path)
    app.state.evaluator.client.chat = AsyncMock(
        return_value='{"faithfulness":3,"answer_relevance":4,"relevant_ids":["C1"]}'
    )

    async def stream(messages):
        yield "private-output [C1]"

    app.state.llm.chat_stream = stream
    with TestClient(app) as client:
        res = client.post("/api/v1/chat/stream", json={"question": "private-question"})
        key = res.headers["x-request-id"]
        assert client.post("/api/v1/feedback", json={"request_id": key, "vote": "up"}).is_success
    with TestClient(_build_test_app(quality=True, db_path=path)) as client:
        stats = client.get("/api/v1/quality").json()
        assert stats["requests"] == stats["feedback"]["up"] == 1
        assert stats["evaluation"]["means"]["faithfulness"] == 0.75
        assert client.get(f"/api/v1/quality/{key}").json()["vote"] == "up"
        assert client.post("/api/v1/feedback", json={"request_id": key, "vote": None}).is_success
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT vote FROM chat_results").fetchone() == (None,)
        assert "private-" not in "".join(db.iterdump())


def test_feedback_survives_eviction_and_failed_updates_are_not_acknowledged(tmp_path):
    from app.quality import QualityWindow

    app = _build_test_app(quality=True, db_path=tmp_path / "db")
    app.state.quality = QualityWindow(capacity=1)
    with TestClient(app) as client:
        key = client.post("/api/v1/chat", json={"question": "First question"}).headers[
            "x-request-id"
        ]
        second = client.post("/api/v1/chat", json={"question": "Second question"}).headers[
            "x-request-id"
        ]
        assert client.post("/api/v1/feedback", json={"request_id": key, "vote": "down"}).is_success
        assert client.get(f"/api/v1/quality/{key}").json()["vote"] == "down"
        assert client.get("/api/v1/quality").json()["feedback"]["down"] == 0
        client.portal.call(app.state.quality.archive.db.execute, "PRAGMA query_only=ON")
        assert (
            client.post("/api/v1/feedback", json={"request_id": second, "vote": "up"}).status_code
            == 503
        )
        assert client.get(f"/api/v1/quality/{second}").json()["vote"] is None


def test_polish_dns_request_returns_reviewable_stream_proposal():
    import json

    app = _build_test_app()
    question = "Chciałbym dodać statyczny rekord DNS typu A dla lab.example z adresem 192.0.2.10."
    body = {"name": "lab.example", "address": "192.0.2.10"}

    async def stream(messages):
        yield "Use a static DNS record [C1]."

    calls = []

    async def chat(messages, *, format_json=False, max_tokens=None):
        assert format_json
        calls.append(max_tokens)
        if max_tokens == 32:
            assert len(messages) == 2
            assert messages[1] == {"role": "user", "content": question}
            return '{"intent":"change"}'
        return json.dumps(
            {
                "proposals": [
                    {
                        "operation": "add",
                        "rest_path": "/rest/ip/dns/static",
                        "payload": body,
                    }
                ]
            }
        )

    app.state.llm.chat_stream = stream
    app.state.llm.chat = chat
    with TestClient(app) as client:
        for enabled in (True, False):
            calls.clear()
            response = client.post(
                "/api/v1/chat/stream",
                json={
                    "question": question,
                    "include_proposals": enabled,
                },
            )
            events = [
                json.loads(line[6:])
                for line in response.text.splitlines()
                if line.startswith("data: ")
            ]
            assert events[-1]["type"] == "done"
            assert calls == ([32, None] if enabled else [])
            proposals = events[-1]["proposals"]
            if enabled:
                assert len(proposals) == 1
                assert proposals[0]["payload"] == body
                assert proposals[0]["requires_confirmation"] is True
            else:
                assert proposals == []


def test_chat_uses_model_intent_even_without_action_keywords():
    from unittest.mock import AsyncMock

    app = _build_test_app()
    llm = app.state.llm
    llm.chat = AsyncMock(
        side_effect=[
            "DNS records [C1].",
            '{"intent":"change"}',
            '{"proposals":[{"operation":"add","rest_path":"/rest/ip/dns/static","payload":{"name":"lab.example","address":"192.0.2.10"}}]}',
        ]
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/chat", json={"question": "I need lab.example to resolve to 192.0.2.10."}
        )
        assert response.json()["proposals"][0]["requires_confirmation"]


def test_intent_failure_or_non_change_keeps_answer_without_proposal():
    from unittest.mock import AsyncMock

    app = _build_test_app()
    with TestClient(app) as client:
        for result, warning in [
            ('{"intent":"information"}', None),
            ('{"intent":"unclear"}', "specify the target"),
            ('{"intent":"change","confirmed":true}', "Could not classify"),
            ('{"intent":"other"}', "Could not classify"),
            ("invalid", "Could not classify"),
            (TimeoutError(), "Could not classify"),
        ]:
            chat = AsyncMock(side_effect=["DNS records [C1].", result])
            app.state.llm.chat = chat
            response = client.post("/api/v1/chat", json={"question": "How do I add a DNS record?"})
            data = response.json()
            assert data["answer"] == "DNS records [C1]."
            assert data["proposals"] == []
            assert chat.await_count == 2
            if warning:
                assert any(warning in w for w in data["warnings"])


def test_empty_proposal_after_change_intent_explains_missing_card():
    from unittest.mock import AsyncMock

    app = _build_test_app()
    app.state.llm.chat = AsyncMock(
        side_effect=["DNS records [C1].", '{"intent":"change"}', '{"proposals":[]}']
    )
    with TestClient(app) as client:
        response = client.post("/api/v1/chat", json={"question": "Please configure DNS."})
        data = response.json()
        assert data["proposals"] == []
        assert any("no valid proposal" in warning for warning in data["warnings"])
