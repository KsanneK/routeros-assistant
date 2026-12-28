"""Bounded per-worker chat telemetry. Never retain prompts, passages or output text."""

import logging
import sqlite3
from collections import Counter, deque
from dataclasses import asdict, dataclass, field
from math import ceil
from statistics import mean
from time import perf_counter
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from app.agent.guardrails import GroundingReport

if TYPE_CHECKING:
    from app.archive import Archive

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Scores:
    faithfulness: float
    answer_relevance: float
    context_precision: float
    relevant_fraction: float


@dataclass(slots=True)
class Observation:
    transport: Literal["json", "sse"]
    model: str = ""
    request_id: str = field(default_factory=lambda: uuid4().hex)
    outcome: str = "interrupted"
    retrieval_count: int | None = None
    top_score: float | None = None
    rewrite_ms: int | None = None
    search_ms: int | None = None
    rerank_ms: int | None = None
    retrieval_ms: int | None = None
    first_token_ms: int | None = None
    latency_ms: int = 0
    grounded: bool | None = None
    confidence: float | None = None
    valid_ids: int = 0
    invalid_ids: int = 0
    vote: Literal["up", "down"] | None = None
    evaluation: str = "disabled"
    judge_model: str | None = None
    scores: Scores | None = None

    def generated(self, report: GroundingReport) -> None:
        self.grounded = report.grounded
        self.confidence = report.confidence
        self.valid_ids = len(report.cited_ids)
        self.invalid_ids = len(report.invalid_ids)

    def complete(self) -> None:
        if self.grounded is not None:
            self.outcome = "generated"
        elif self.retrieval_count:
            self.outcome = "low_score"
        else:
            self.outcome = "no_results"


class QualityWindow:
    """Read and update synchronously on the FastAPI event loop."""

    def __init__(self, capacity: int = 500) -> None:
        self.archive: Archive | None = None
        self.rows: deque[Observation] = deque(maxlen=capacity)

    def record(self, row: Observation, started: float) -> None:
        row.latency_ms = int((perf_counter() - started) * 1000)
        self.rows.append(row)
        if self.archive:
            try:
                self.archive.record(row)
            except sqlite3.Error:
                logger.exception("Could not archive chat metadata")
        logger.info("chat_quality", extra={"quality": asdict(row)})

    def find(self, request_id: str) -> Observation | None:
        row = next((r for r in reversed(self.rows) if r.request_id == request_id), None)
        if row is None and self.archive:
            return self.archive.find(request_id)
        return row

    def evaluated(self, row: Observation) -> None:
        if self.archive:
            try:
                self.archive.evaluated(row)
            except sqlite3.Error:
                logger.exception("Could not archive evaluation")

    def summary(self, transport: Literal["json", "sse"] | None = None) -> dict:
        rows = [r for r in self.rows if transport is None or r.transport == transport]
        outcomes = Counter(r.outcome for r in rows)
        answers = [r for r in rows if r.outcome == "generated"]
        completed = len(answers) + outcomes["no_results"] + outcomes["low_score"]
        grounded = sum(r.grounded is True for r in answers)

        votes = Counter(r.vote for r in rows if r.vote)
        rated = votes.total()
        evaluated = [r for r in answers if r.scores is not None]

        def averages(group: list[Observation]) -> dict:
            return {
                name: round(mean(getattr(r.scores, name) for r in group), 4) if group else None
                for name in Scores.__annotations__
            }

        def by_vote(vote: str) -> dict:
            group = [r for r in evaluated if r.vote == vote]
            return {"count": len(group), "means": averages(group)}

        def rate(count: int, total: int) -> float | None:
            return round(count / total, 4) if total else None

        def p95(values: list[int]) -> int | None:
            return sorted(values)[ceil(len(values) * 0.95) - 1] if values else None

        return {
            "feedback": {
                "up": votes["up"],
                "down": votes["down"],
                "positive_rate": rate(votes["up"], rated),
                "coverage": rate(rated, completed),
            },
            "evaluation": {
                "states": dict(Counter(r.evaluation for r in answers)),
                "count": len(evaluated),
                "means": averages(evaluated),
                "by_vote": {vote: by_vote(vote) for vote in ("up", "down")},
            },
            "capacity": self.rows.maxlen,
            "requests": len(rows),
            "outcomes": {
                key: outcomes[key]
                for key in ("generated", "no_results", "low_score", "error", "interrupted")
            },
            "grounded_rate": rate(grounded, len(answers)),
            "refusal_rate": rate(completed - len(answers), completed),
            "missing_citation_rate": rate(sum(not r.valid_ids for r in answers), len(answers)),
            "invalid_citation_rate": rate(sum(r.invalid_ids > 0 for r in answers), len(answers)),
            "mean_confidence": round(
                mean(r.confidence for r in answers if r.confidence is not None), 4
            )
            if answers
            else None,
            "p95_latency_ms": p95([r.latency_ms for r in answers]),
            "p95_retrieval_ms": p95(
                [r.retrieval_ms for r in answers if r.retrieval_ms is not None]
            ),
            "p95_first_token_ms": p95(
                [r.first_token_ms for r in answers if r.first_token_ms is not None]
            ),
        }
