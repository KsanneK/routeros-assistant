"""Offline regression checks for durable chat and the reference benchmark."""

import json
from collections import Counter
from contextlib import closing
from unittest.mock import AsyncMock, Mock

from app.archive import Archive, connect
from app.benchmark import cases, initialize, report, run
from app.config import Settings
from app.quality import Observation, Scores

VERDICT = '{"faithfulness":4,"answer_relevance":3,"correctness":2,"relevant_ids":["C1"]}'


def test_late_judge_preserves_vote_and_pending_jobs_are_recovered(tmp_path):
    path = tmp_path / "db"
    archive = Archive(path)
    first, second = (Observation("json", evaluation="pending") for _ in range(2))
    archive.record(first)
    archive.record(second)
    archive.vote(first.request_id, "up")
    first.evaluation = "completed"
    first.scores = Scores(1, 1, 1, 1)
    archive.evaluated(first)
    archive.db.close()
    reopened = Archive(path)
    assert reopened.find(first.request_id).vote == "up"
    assert reopened.find(first.request_id).scores == first.scores
    assert reopened.find(second.request_id).evaluation == "cancelled"
    reopened.db.close()


def test_reference_set():
    items = cases()
    assert len(items) == len({c.id for c in items}) == len({c.question for c in items}) == 100
    assert list(Counter(c.topic for c in items).values()) == [10] * 10
    for case in items:
        assert case.question.endswith("?")
        assert case.reference.strip()
        assert case.source.startswith("https://manual.mikrotik.com/docs/")


async def answer(question, *, include_proposals, observation, sample):
    assert not include_proposals
    assert sample.question == question
    observation.grounded = True
    sample.excerpts = [("C1", "Heading", "Evidence")]
    return Mock(answer="Generated answer [C1]", latency_ms=71)


async def test_all_cases_are_isolated_and_reportable_after_reopen(tmp_path):
    path = tmp_path / "results.sqlite3"
    judge = Mock(model="judge", timeout=1, chat=AsyncMock(return_value=VERDICT))
    rag = Mock(
        settings=Settings(routeros_password="private-value"),
        answer_question=AsyncMock(side_effect=answer),
    )
    with closing(connect(path)) as db:
        initialize(db)
        run_id = await run(db, cases(), "baseline", rag, judge)
    assert judge.chat.await_count == rag.answer_question.await_count == 100
    assert (
        json.loads(judge.chat.call_args.args[0][1]["content"])["reference"] == cases()[-1].reference
    )
    with closing(connect(path)) as db:
        result = report(db, run_id, details=True)
        assert result["overall"]["statuses"] == {"scored": 100}
        assert result["overall"]["correctness"] == 0.5
        assert result["by_topic"]["dns"]["faithfulness"] == 1
        assert result["results"][0]["answer"] == "Generated answer [C1]"
        assert result["finished_at"]
        assert "private-value" not in json.dumps(result)
    archive = Archive(path)
    assert not archive.recent(500)
    archive.db.close()


async def test_failures_are_distinct_from_refusals(tmp_path):
    async def generate(question, **kwargs):
        if question == cases()[0].question:
            raise TimeoutError
        if question == cases()[1].question:
            return Mock(answer="No results", latency_ms=12)
        return await answer(question, **kwargs)

    judge = Mock(model="judge", timeout=1, chat=AsyncMock(side_effect=["invalid", VERDICT]))
    rag = Mock(settings=Settings(), answer_question=generate)
    with closing(connect(tmp_path / "db")) as db:
        initialize(db)
        run_id = await run(db, cases()[:4], "partial", rag, judge)
        summary = report(db, run_id)["overall"]
        assert summary["statuses"] == {
            "generation_error": 1,
            "no_results": 1,
            "judge_error": 1,
            "scored": 1,
        }
        assert summary["correctness"] == 0.25
        assert summary["faithfulness"] == 1
