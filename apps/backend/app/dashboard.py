"""Loopback dashboard. Read SQLite snapshots without starting chat or model clients."""

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import asynccontextmanager, closing, contextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.benchmark import report
from app.config import Settings, get_settings
from app.dashboard_runner import Runner, runner_routes

ASSETS = Path(__file__).with_name("dashboard_assets")


@contextmanager
def snapshot(path: Path) -> Iterator[sqlite3.Connection]:
    """Never create a database, initialize the writer, or cancel pending jobs."""
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        yield db


def tables(db: sqlite3.Connection) -> set[str]:
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def history(db: sqlite3.Connection, days: int) -> list[dict]:
    return [
        dict(row)
        for row in db.execute(
            """
        WITH attempts AS (
            SELECT date(created_at) AS day, vote, evaluation,
                   json_extract(metadata, '$.outcome') AS outcome,
                   json_extract(metadata, '$.grounded') AS grounded,
                   json_extract(metadata, '$.latency_ms') AS latency,
                   json_extract(scores, '$.faithfulness') AS faithfulness,
                   json_extract(scores, '$.answer_relevance') AS relevance
            FROM chat_results
            WHERE ? = 0 OR created_at >= date('now', ?)
        )
        SELECT day, COUNT(*) AS attempts,
               SUM(outcome='generated') AS generated,
               SUM(outcome IN ('no_results','low_score')) AS refusals,
               SUM(outcome='error') AS errors,
               SUM(outcome='interrupted') AS interrupted,
               SUM(CASE WHEN outcome='generated' THEN grounded ELSE 0 END) AS grounded,
               SUM(CASE WHEN outcome='generated' THEN latency ELSE 0 END) AS latency,
               COUNT(vote) AS rated, COUNT(*) FILTER (WHERE vote='up') AS positive,
               COUNT(*) FILTER (WHERE evaluation='completed') AS evaluated,
               AVG(faithfulness) AS faithfulness, AVG(relevance) AS relevance
        FROM attempts GROUP BY day ORDER BY day
    """,
            (days, f"-{max(0, days - 1)} days"),
        )
    ]


def runs(db: sqlite3.Connection) -> list[dict]:
    """Return compact summaries. Fetch answer text only on a run detail request."""
    results = []
    for row in db.execute("""
        SELECT r.*, COUNT(b.case_id) AS count, COUNT(b.correctness) AS measured,
               AVG(b.correctness) AS correctness,
               AVG(CASE WHEN b.status!='generation_error'
                        THEN json_extract(b.metadata,'$.latency_ms') END) AS latency,
               GROUP_CONCAT(b.case_id) AS ids
        FROM benchmark_runs r LEFT JOIN benchmark_results b ON b.run_id=r.id
        GROUP BY r.id ORDER BY r.started_at DESC, r.rowid DESC
    """):
        entry = dict(row)
        config = json.loads(entry.pop("config"))
        ids = sorted((entry.pop("ids") or "").split(","))
        signature = [config.get(k) for k in ("dataset_sha256", "rubric_sha256", "judge")]
        cohort = hashlib.sha256(json.dumps([signature, ids]).encode()).hexdigest()
        eligible = bool(
            all(signature)
            and config.get("llm_model")
            and entry["finished_at"]
            and entry["expected"] == entry["count"] == entry["measured"] > 0
        )
        results.append(
            {
                **entry,
                "model": config.get("llm_model"),
                "judge": config.get("judge"),
                "cohort": cohort,
                "eligible": eligible,
            }
        )
    return results


def create_dashboard(path: Path, settings: Settings | None = None) -> FastAPI:
    runner = Runner(path, settings or get_settings())

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            yield
        finally:
            await runner.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(runner_routes(runner))
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.middleware("http")
    async def local_only(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(sqlite3.Error)
    async def unavailable(request, exc):

        return JSONResponse(
            {"detail": "Cannot read the quality database. Check the path and permissions."},
            status_code=503,
        )

    @app.get("/")
    def index():
        return FileResponse(ASSETS / "index.html")

    @app.get("/api/overview")
    def overview(days: int = Query(30, ge=0, le=3650)):
        if not path.exists():
            return {"available": False, "days": [], "runs": []}
        with snapshot(path) as db:
            names = tables(db)
            return {
                "available": True,
                "days": history(db, days) if "chat_results" in names else [],
                "runs": runs(db) if {"benchmark_runs", "benchmark_results"} <= names else [],
            }

    @app.get("/api/runs/{run_id}")
    def detail(run_id: str):
        if path.exists():
            with snapshot(path) as db:
                if {"benchmark_runs", "benchmark_results"} <= tables(db) and db.execute(
                    "SELECT 1 FROM benchmark_runs WHERE id=?", (run_id,)
                ).fetchone():
                    return report(db, run_id, details=True)
        raise HTTPException(404, "Benchmark run not found")

    app.mount("/assets", StaticFiles(directory=ASSETS), name="assets")
    return app


app = create_dashboard(get_settings().quality_db_path or Path("../../data/quality/quality.sqlite3"))
