"""Local judge rubric, failure isolation and backpressure."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from app.evaluation import Evaluator, Sample, Verdict
from app.quality import Observation

SAMPLE = Sample("question", "answer", [("C1", "heading", "body")])


def test_ranking_and_fraction_are_independent():
    verdict = Verdict(faithfulness=0, answer_relevance=2, relevant_ids=["C1", "C3"])
    scores = verdict.scores(["C1", "C2", "C3", "C4"])
    assert scores.context_precision == 0.8333
    assert scores.relevant_fraction == 0.5
    assert scores.answer_relevance == 0.5


@pytest.mark.parametrize(
    "raw",
    [
        "invalid",
        '{"faithfulness":true,"answer_relevance":2,"relevant_ids":[]}',
        '{"faithfulness":5,"answer_relevance":2,"relevant_ids":[]}',
        '{"faithfulness":2,"answer_relevance":2,"relevant_ids":["C2"]}',
        '{"faithfulness":2,"answer_relevance":2,"relevant_ids":["C1","C1"]}',
    ],
)
async def test_bad_verdict_is_not_a_zero_score(raw):
    evaluator = Evaluator(Mock(model="test", timeout=1, chat=AsyncMock(return_value=raw)))
    row = Observation("json", outcome="generated")
    evaluator.submit(row, SAMPLE)
    await asyncio.gather(*evaluator.jobs)
    assert row.evaluation == "failed"
    assert row.scores is None
    assert row.outcome == "generated"


async def test_limit_and_shutdown():
    async def blocked(*args, **kwargs):
        await asyncio.Event().wait()

    evaluator = Evaluator(Mock(model="test", timeout=1, chat=blocked), limit=1)
    first, second = Observation("sse"), Observation("json")
    evaluator.submit(first, SAMPLE)
    await asyncio.sleep(0)
    evaluator.submit(second, SAMPLE)
    assert second.evaluation == "skipped"
    assert first.evaluation == "pending"
    await evaluator.close()
    assert first.evaluation == "cancelled"
    assert not evaluator.jobs
