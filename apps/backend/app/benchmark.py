"""Run a fixed reference benchmark against the local RAG pipeline, outside chat traffic."""

import argparse
import asyncio
import csv
import hashlib
import json
import sqlite3
import sys
from collections import Counter
from collections.abc import Callable
from contextlib import closing, redirect_stdout
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import mean
from uuid import uuid4

from pydantic import Field

from app.agent.orchestrator import OllamaChatClient, RagOrchestrator
from app.archive import connect
from app.config import Settings, get_settings
from app.evaluation import RUBRIC, Sample, Verdict
from app.quality import Observation, Scores

DATASET = Path(__file__).with_name("routeros_v7.csv")
PROMPT = (
    RUBRIC
    + """
- correctness: integer 0..4, factual agreement with the reference answer.
  0 for missing or contradictory, 1 for very little correct, 2 for partial,
  3 for mostly correct with a minor omission, 4 for fully correct.
Accept equivalent wording and valid alternatives. Ignore citation labels when comparing.
Use the reference ONLY for correctness, never as supporting evidence for faithfulness."""
)


@dataclass(frozen=True)
class Case:
    id: str
    topic: str
    question: str
    reference: str
    source: str


class Grade(Verdict):
    correctness: int = Field(ge=0, le=4)


def cases() -> list[Case]:
    with DATASET.open(encoding="utf-8", newline="") as stream:
        return [Case(**row) for row in csv.DictReader(stream)]


def initialize(db: sqlite3.Connection) -> None:
    db.executescript("""
        CREATE TABLE IF NOT EXISTS benchmark_runs (
            id TEXT PRIMARY KEY, label TEXT NOT NULL, started_at TEXT DEFAULT CURRENT_TIMESTAMP,
            finished_at TEXT, expected INTEGER NOT NULL, config TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS benchmark_results (
            run_id TEXT REFERENCES benchmark_runs(id), case_id TEXT, topic TEXT,
            question TEXT, reference TEXT, source TEXT, answer TEXT, status TEXT NOT NULL,
            correctness REAL, metadata TEXT NOT NULL, PRIMARY KEY(run_id, case_id)
        );
    """)


def configuration(cfg: Settings, judge_model: str) -> dict:
    keys = {
        "llm_model",
        "llm_max_tokens",
        "llm_temperature",
        "embedding_model",
        "qdrant_collection",
        "rag_top_k",
        "rag_min_score",
        "rag_context_boost",
        "rag_query_rewrite",
        "rag_rerank",
        "rag_rerank_candidates",
        "rag_dense_limit",
        "rag_sparse_limit",
    }
    return {
        **cfg.model_dump(include=keys),
        "judge": judge_model,
        "dataset_sha256": hashlib.sha256(DATASET.read_bytes()).hexdigest(),
        "rubric_sha256": hashlib.sha256(PROMPT.encode()).hexdigest(),
    }


async def evaluate(
    case: Case,
    rag: RagOrchestrator,
    judge: OllamaChatClient,
    on_stage: Callable[[str], None] | None = None,
) -> tuple:
    row = Observation("json", rag.settings.llm_model, judge_model=judge.model)
    sample = Sample(case.question)
    if on_stage:
        on_stage("Retrieving and generating")
    try:
        response = await rag.answer_question(
            case.question, include_proposals=False, observation=row, sample=sample
        )
    except Exception:
        row.outcome = "error"
        return "", "generation_error", None, row
    row.latency_ms = response.latency_ms
    row.complete()
    if row.outcome != "generated":
        return response.answer, row.outcome, 0.0, row

    if on_stage:
        on_stage("Evaluating answer")
    payload = {
        "question": case.question,
        "answer": response.answer,
        "reference": case.reference,
        "excerpts": [
            {"id": cid, "heading": heading, "text": text} for cid, heading, text in sample.excerpts
        ],
    }
    try:
        async with asyncio.timeout(judge.timeout):
            raw = await judge.chat(
                [
                    {"role": "system", "content": PROMPT},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                ],
                format_json=True,
            )
        grade = Grade.model_validate_json(raw)
        row.scores = grade.scores([cid for cid, _, _ in sample.excerpts])
    except Exception:
        row.evaluation = "failed"
        return response.answer, "judge_error", None, row
    row.evaluation = "completed"
    return response.answer, "scored", grade.correctness / 4, row


async def run(
    db: sqlite3.Connection,
    selected: list[Case],
    label: str,
    rag: RagOrchestrator,
    judge: OllamaChatClient,
    *,
    run_id: str | None = None,
    on_stage: Callable[[str], None] | None = None,
    on_result: Callable[[str, float | None], None] | None = None,
) -> str:
    run_id = run_id or uuid4().hex
    with db:
        db.execute(
            "INSERT INTO benchmark_runs(id,label,expected,config) VALUES (?,?,?,?)",
            (run_id, label, len(selected), json.dumps(configuration(rag.settings, judge.model))),
        )
    print(f"Run {run_id}", file=sys.stderr, flush=True)
    for index, case in enumerate(selected, 1):
        answer, status, score, row = await evaluate(case, rag, judge, on_stage)
        with db:
            db.execute(
                """INSERT INTO benchmark_results
                (run_id,case_id,topic,question,reference,source,answer,status,correctness,metadata)
                VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    run_id,
                    case.id,
                    case.topic,
                    case.question,
                    case.reference,
                    case.source,
                    answer,
                    status,
                    score,
                    json.dumps(asdict(row)),
                ),
            )
        if on_result:
            on_result(status, score)
        print(f"[{index}/{len(selected)}] {case.id} {status} {score}", file=sys.stderr, flush=True)
    with db:
        db.execute("UPDATE benchmark_runs SET finished_at=CURRENT_TIMESTAMP WHERE id=?", (run_id,))
    return run_id


def report(db: sqlite3.Connection, run_id: str, details: bool = False) -> dict:
    record = db.execute("SELECT * FROM benchmark_runs WHERE id=?", (run_id,)).fetchone()
    if record is None:
        raise SystemExit("Unknown run ID")
    results = [
        dict(r)
        for r in db.execute(
            "SELECT * FROM benchmark_results WHERE run_id=? ORDER BY rowid", (run_id,)
        )
    ]
    for item in results:
        item["metadata"] = json.loads(item["metadata"])

    def average(values):
        return round(mean(values), 4) if values else None

    def summarize(items):
        scores = [item["metadata"]["scores"] for item in items if item["status"] == "scored"]
        return {
            "count": len(items),
            "statuses": dict(Counter(item["status"] for item in items)),
            "correctness": average(
                [i["correctness"] for i in items if i["correctness"] is not None]
            ),
            "mean_latency_ms": average(
                [i["metadata"]["latency_ms"] for i in items if i["status"] != "generation_error"]
            ),
            **{name: average([score[name] for score in scores]) for name in Scores.__annotations__},
        }

    return {
        **dict(record),
        "config": json.loads(record["config"]),
        "overall": summarize(results),
        "by_topic": {
            topic: summarize([r for r in results if r["topic"] == topic])
            for topic in sorted({r["topic"] for r in results})
        },
        **({"results": results} if details else {}),
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="List stored runs")
    mode.add_argument("--report", metavar="ID", help="Read a previous run without calling Ollama")
    parser.add_argument(
        "--details", action="store_true", help="Include questions, answers and scores"
    )
    parser.add_argument("--topic", choices=sorted({c.topic for c in cases()}))
    parser.add_argument("--limit", type=int)
    parser.add_argument("--label", default="baseline")
    args = parser.parse_args()
    cfg = get_settings()
    if not cfg.quality_db_path:
        parser.error("A SQLite path is required")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    with closing(connect(cfg.quality_db_path)) as db:
        initialize(db)
        if args.list:
            print(
                json.dumps(
                    [
                        dict(r)
                        for r in db.execute(
                            "SELECT id,label,started_at,finished_at,expected FROM benchmark_runs ORDER BY rowid DESC"
                        )
                    ],
                    indent=2,
                )
            )
            return
        run_id = args.report
        if not run_id:
            # The application configures its log handler at import time. Keep stdout valid JSON.
            with redirect_stdout(sys.stderr):
                from app.main import app

                selected = [c for c in cases() if not args.topic or c.topic == args.topic][
                    : args.limit
                ]
                judge = OllamaChatClient(
                    cfg.ollama_base_url,
                    cfg.rag_eval_model.strip() or cfg.llm_model,
                    temperature=0,
                    max_tokens=256,
                    timeout=cfg.llm_timeout_seconds,
                )
                try:
                    run_id = await run(db, selected, args.label, app.state.orchestrator, judge)
                finally:
                    await app.state.store.close()
        result = report(db, run_id, args.details)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        if (
            not args.report
            and {"generation_error", "judge_error"} & result["overall"]["statuses"].keys()
        ):
            raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
