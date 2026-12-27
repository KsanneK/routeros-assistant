"""Anti-hallucination guardrails: citation checks, grounding score, refusal policy."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.schemas import Citation

_CITATION_TAG_RE = re.compile(r"\[C(\d+)\]")


@dataclass(slots=True)
class GroundingReport:
    grounded: bool
    confidence: float
    cited_ids: list[str]
    invalid_ids: list[str]
    warnings: list[str]


def evaluate_grounding(
    answer: str,
    citations: list[Citation],
    *,
    min_score: float = 0.25,
) -> GroundingReport:
    """Verify that the LLM answer is backed by retrieved, cited documentation."""
    warnings: list[str] = []

    if not citations:
        return GroundingReport(
            grounded=False,
            confidence=0.0,
            cited_ids=[],
            invalid_ids=[],
            warnings=["No documentation excerpts were found for this question."],
        )

    valid_ids = {c.id for c in citations}
    raw_refs = [f"C{num}" for num in _CITATION_TAG_RE.findall(answer)]
    cited_ids = list(dict.fromkeys(r for r in raw_refs if r in valid_ids))
    invalid_ids = list(dict.fromkeys(r for r in raw_refs if r not in valid_ids))

    if invalid_ids:
        warnings.append(
            f"The model referenced non-existent citations ({', '.join(invalid_ids)}) — they were stripped."
        )

    top_score = max(c.score for c in citations)
    if top_score < min_score:
        warnings.append(
            f"Low documentation match (max score={top_score:.2f} < {min_score:.2f}). Verify this answer manually."
        )

    if not cited_ids:
        warnings.append("The answer contains no explicit [Cn] citations — treat it with caution.")

    citation_factor = 1.0 if cited_ids else 0.55
    penalty = 0.15 * len(invalid_ids)
    confidence = max(0.0, min(1.0, (top_score * citation_factor) - penalty))

    grounded = bool(citations) and top_score >= min_score and bool(cited_ids) and not invalid_ids
    return GroundingReport(
        grounded=grounded,
        confidence=round(confidence, 3),
        cited_ids=cited_ids,
        invalid_ids=invalid_ids,
        warnings=warnings,
    )


def strip_invalid_citations(answer: str, valid_ids: set[str]) -> str:
    """Remove hallucinated citation markers like [C99] from the response text."""

    def _replace(match: re.Match[str]) -> str:
        cid = f"C{match.group(1)}"
        return match.group(0) if cid in valid_ids else ""

    cleaned = _CITATION_TAG_RE.sub(_replace, answer)
    return re.sub(r"[ \t]{2,}", " ", cleaned).strip()
