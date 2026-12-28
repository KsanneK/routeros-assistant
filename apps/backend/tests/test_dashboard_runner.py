"""Local job controls, validation and SQLite integration without external services."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import dashboard_runner as jobs
from app.archive import connect
from app.benchmark import report
from app.config import Settings
from app.dashboard import create_dashboard

ORIGIN = "http://127.0.0.1:8010"
HEADERS = {"origin": ORIGIN, "x-dashboard-action": "benchmark"}


def options(cfg, **values):
    return {
        **cfg.model_dump(include=jobs.OVERRIDES),
        "rag_eval_model": "judge:latest",
        "topic": "dns",
        "label": "experiment",
        "limit": 2,
        **values,
    }


def test_options_and_start_validation(tmp_path, monkeypatch):
    cfg = Settings(routeros_password="secret-value", qdrant_api_key="secret-key")
    monkeypatch.setattr(
        jobs,
        "local_models",
        AsyncMock(return_value=[cfg.llm_model, cfg.embedding_model, "judge:latest"]),
    )
    path = tmp_path / "test.sqlite3"
    with TestClient(create_dashboard(path, cfg), base_url=ORIGIN) as client:
        res = client.get("/api/benchmark/options")
        assert "secret-" not in res.text
        assert res.json()["models"] == [cfg.llm_model, "judge:latest"]
        assert res.json()["topics"]["dns"] == 10
        assert client.get("/api/benchmark/status").json() == {"state": "idle"}
        url = "/api/benchmark/start"
        assert client.post(url, json=options(cfg)).status_code == 403
        assert (
            client.post(
                url, json=options(cfg), headers={**HEADERS, "origin": "http://example.org"}
            ).status_code
            == 403
        )
        for changes in (
            {"topic": "unknown"},
            {"limit": 11},
            {"rag_min_score": 1.5},
            {"llm_max_tokens": 1},
            {"rag_top_k": False},
            {"ollama_base_url": "somewhere"},
            {"label": " "},
        ):
            assert (
                client.post(url, json=options(cfg, **changes), headers=HEADERS).status_code == 422
            )
        assert not path.exists()


async def test_model_discovery_and_revalidation(monkeypatch):
    cfg = Settings(llm_model="test:latest", rag_eval_model="test:latest")
    client = AsyncMock()
    client.__aenter__.return_value = client

    def response(data):
        result = Mock()
        result.json.return_value = data
        return result

    client.get.return_value = response(
        {
            "models": [
                {"name": "test:latest"},
                {"name": cfg.embedding_model},
                {"name": "some:cloud"},
                {"name": "hosted:latest", "remote_host": "remote"},
            ]
        }
    )
    monkeypatch.setattr(jobs.httpx, "AsyncClient", lambda **kwargs: client)
    assert await jobs.local_models(cfg) == sorted([cfg.llm_model, cfg.embedding_model])
    client.post.return_value = response({"capabilities": ["completion"]})
    await jobs.validate_models(cfg)
    client.post.return_value = response({"remote_model": "hosted"})
    with pytest.raises(HTTPException, match="Remote"):
        await jobs.validate_models(cfg)
    client.post.return_value = response({"capabilities": ["embedding"]})
    with pytest.raises(HTTPException, match="chat-capable"):
        await jobs.validate_models(cfg)
    cfg.llm_model = "unknown"
    with pytest.raises(HTTPException, match="installed"):
        await jobs.validate_models(cfg)


@pytest.mark.parametrize("cancel", [False, True])
async def test_job_progress_isolation_and_partial_results(tmp_path, monkeypatch, cancel):
    cfg = Settings(rag_top_k=6)
    runner = jobs.Runner(tmp_path / "db", cfg)
    started = asyncio.Event()
    release = asyncio.Event()
    store = Mock(count_points=AsyncMock(return_value=4), close=AsyncMock())

    async def answer(question, *, include_proposals, observation, sample):
        assert not include_proposals
        if runner.current["completed"]:
            started.set()
            await release.wait()
        observation.grounded = True
        sample.excerpts = [("C1", "Heading", "Excerpt")]
        return Mock(answer="Answer", latency_ms=150)

    def create(settings):
        return Mock(settings=settings, store=store, answer_question=answer)

    monkeypatch.setattr(jobs, "validate_models", AsyncMock())
    monkeypatch.setattr(jobs.RagOrchestrator, "from_settings", create)
    verdict = '{"faithfulness":4,"answer_relevance":3,"correctness":2,"relevant_ids":["C1"]}'
    monkeypatch.setattr(jobs.OllamaChatClient, "chat", AsyncMock(return_value=verdict))
    params = jobs.RunOptions(
        **options(cfg, rag_top_k=9, rag_query_rewrite=False, llm_model="other:latest")
    )
    job = runner.start(params)
    await asyncio.wait_for(started.wait(), timeout=3)
    assert cfg.rag_top_k == 6
    assert job["completed"] == 1 and job["state"] == "running"
    assert job["correctness"] == 0.5
    assert job["stage"] == "Retrieving and generating"
    with pytest.raises(HTTPException) as exc:
        runner.start(params)
    assert exc.value.status_code == 409
    if cancel:
        await runner.close()
    else:
        release.set()
        await runner.task
    store.close.assert_awaited_once()
    assert job["state"] == ("cancelled" if cancel else "completed")
    db = connect(runner.path)
    result = report(db, job["id"])
    db.close()
    assert result["config"]["rag_top_k"] == 9
    assert result["config"]["llm_model"] == "other:latest"
    assert result["config"]["judge"] == "judge:latest"
    assert result["overall"]["count"] == (1 if cancel else 2)
    assert bool(result["finished_at"]) is not cancel


async def test_failed_checks_leave_no_run(tmp_path, monkeypatch):
    cfg = Settings()
    runner = jobs.Runner(tmp_path / "db", cfg)
    error = HTTPException(503, "Ollama unavailable")
    monkeypatch.setattr(jobs, "validate_models", AsyncMock(side_effect=error))
    job = runner.start(jobs.RunOptions(**options(cfg)))
    await runner.task
    assert job["state"] == "failed" and job["error"] == error.detail
    assert not runner.path.exists()
