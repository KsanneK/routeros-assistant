"""Read-only dashboard integration tests against the live archive and benchmark schema."""

import json
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from app.archive import Archive, connect
from app.benchmark import initialize
from app.dashboard import create_dashboard, snapshot
from app.quality import Observation, Scores


def client(path):
    return TestClient(create_dashboard(path), base_url="http://127.0.0.1:8010")


def test_missing_database_and_static_assets(tmp_path):
    path = tmp_path / "missing.sqlite3"
    with client(path) as api:
        assert api.get("/api/overview").json() == {"available": False, "days": [], "runs": []}
        assert api.get("/api/overview?days=-1").status_code == 422
        assert api.get("/api/runs/unknown").status_code == 404
        assert api.get("/", headers={"host": "example.com"}).status_code == 400
        for url in ("/", "/assets/dashboard.css", "/assets/dashboard.js"):
            response = api.get(url)
            assert response.status_code == 200
            assert "default-src 'self'" in response.headers["content-security-policy"]
        assert not path.exists()


def test_daily_history_preserves_pending_jobs_and_excludes_chat_text(tmp_path):
    path = tmp_path / "quality archive.sqlite3"
    archive = Archive(path)
    with closing(archive.db) as db:
        past = Observation("json", outcome="error")
        archive.record(past)
        with db:
            db.execute("UPDATE chat_results SET created_at=datetime('now','-30 days')")
        row = Observation(
            "sse", outcome="generated", grounded=True, latency_ms=540, evaluation="completed"
        )
        archive.record(row)
        row.scores = Scores(0, 0.75, 1, 1)
        archive.evaluated(row)
        archive.vote(row.request_id, "down")
        archive.record(
            Observation(
                "json", outcome="generated", grounded=False, evaluation="pending", latency_ms=460
            )
        )
        archive.record(Observation("json", outcome="low_score", latency_ms=5000))
        with client(path) as api:
            response = api.get("/api/overview")
            assert row.request_id not in response.text
            assert response.json()["runs"] == []
            (day,) = response.json()["days"]
            assert day["grounded"] == day["rated"] == day["evaluated"] == day["refusals"] == 1
            assert day["attempts"] == 3 and day["generated"] == 2
            assert day["positive"] == 0 and day["latency"] == 1000
            assert day["faithfulness"] == 0 and day["relevance"] == 0.75
            assert len(api.get("/api/overview?days=0").json()["days"]) == 2
        assert (
            db.execute("SELECT COUNT(*) FROM chat_results WHERE evaluation='pending'").fetchone()[0]
            == 1
        )
        with snapshot(path) as reader, pytest.raises(sqlite3.OperationalError):
            reader.execute("UPDATE chat_results SET vote=NULL")


def test_comparable_groups_and_drilldown(tmp_path):
    path = tmp_path / "bench.db"
    with closing(connect(path)) as db, db:
        initialize(db)

        def add(key, ids=("a", "b"), judge="judge", finished=True, failed=False):
            config = dict(dataset_sha256="v1", rubric_sha256="r1", judge=judge, llm_model=key)
            db.execute(
                "INSERT INTO benchmark_runs(id,label,expected,config,finished_at) VALUES (?,?,?,?,?)",
                (key, key, 2, json.dumps(config), "done" if finished else None),
            )
            for case in ids:
                status, score = ("scored", 1.0) if case == "a" else ("low_score", 0.0)
                if failed:
                    status, score = "judge_error", None
                metadata = dict(
                    latency_ms=900,
                    scores={
                        "faithfulness": 1,
                        "answer_relevance": 1,
                        "context_precision": 1,
                        "relevant_fraction": 1,
                    },
                )
                db.execute(
                    "INSERT INTO benchmark_results VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        key,
                        case,
                        "dns",
                        "Question",
                        "Reference",
                        "source",
                        "Generated text",
                        status,
                        score,
                        json.dumps(metadata),
                    ),
                )

        add("first")
        add("second", ("b", "a"))
        add("different", ("a", "c"))
        add("judge", judge="other")
        add("partial", ("a",), finished=False)
        add("failed", failed=True)
    with client(path) as api:
        response = api.get("/api/overview")
        assert "Generated text" not in response.text
        rows = {r["id"]: r for r in response.json()["runs"]}
        assert rows["first"]["eligible"] and rows["first"]["correctness"] == 0.5
        assert rows["first"]["cohort"] == rows["second"]["cohort"]
        for key in ("different", "judge"):
            assert rows[key]["cohort"] != rows["first"]["cohort"]
        for key in ("partial", "failed"):
            assert not rows[key]["eligible"]
        detail = api.get("/api/runs/first").json()
        assert detail["by_topic"]["dns"]["correctness"] == 0.5
        assert detail["results"][0]["answer"] == "Generated text"
        assert api.get("/api/runs/unknown").status_code == 404
