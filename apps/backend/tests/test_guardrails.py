"""Unit tests for anti-hallucination guardrails and sparse vector builder."""

from app.agent.guardrails import evaluate_grounding, strip_invalid_citations
from app.rag.embeddings import build_sparse_vector
from app.schemas import Citation


def _make_citation(cid: str, score: float = 0.72) -> Citation:
    return Citation(
        id=cid,
        title="Firewall",
        heading_path="Firewall > Filter",
        source_url="https://manual.mikrotik.com/docs/firewall/filter",
        score=score,
        snippet="Drop invalid packets.",
        routeros_path="/ip/firewall/filter",
    )


def test_evaluate_grounding_accepts_valid_citations() -> None:
    citations = [_make_citation("C1", 0.8), _make_citation("C2", 0.65)]
    report = evaluate_grounding("Use action=drop for invalid [C1] and fasttrack [C2].", citations)
    assert report.grounded is True
    assert report.cited_ids == ["C1", "C2"]
    assert report.invalid_ids == []
    assert report.confidence >= 0.75


def test_evaluate_grounding_flags_invalid_citations() -> None:
    citations = [_make_citation("C1", 0.7)]
    report = evaluate_grounding("Set parameter-x [C1] and hallucinated [C99].", citations)
    assert report.grounded is False
    assert report.invalid_ids == ["C99"]
    cleaned = strip_invalid_citations("Set parameter-x [C1] and hallucinated [C99].", {"C1"})
    assert "[C99]" not in cleaned
    assert "[C1]" in cleaned


def test_build_sparse_vector_indexes_routeros_segments() -> None:
    idx_full, val_full = build_sparse_vector("/ip/firewall/filter action=drop")
    idx_seg, _ = build_sparse_vector("firewall filter")
    assert idx_full
    assert len(idx_full) == len(val_full)
    # Path segments must overlap with plain keyword search
    assert set(idx_full).intersection(idx_seg)
