"""Code-block-aware Markdown parser and chunker for manual.mikrotik.com/llms-full.txt."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
_SOURCE_URL_RE = re.compile(r"^(?:URL|Source|Link|Canonical):\s*(https?://\S+)\s*$", re.IGNORECASE)
_MD_LINK_URL_RE = re.compile(r"(https://manual\.mikrotik\.com/\S+)")
_ROUTEROS_PATH_RE = re.compile(
    r"(?:^|[\s`])(/(?:ip|ipv6|interface|routing|system|user|tool|queue|ppp|routing|"
    r"bridge|wireless|wifi|caps-man|mpls|certificate|container|disk|file|log|snmp|"
    r"zerotier|wireguard)(?:/[a-z0-9-]+)*)",
    re.IGNORECASE,
)
_DOC_SEPARATOR_RE = re.compile(r"^\s*-{3,}\s*$")
_FENCE_RE = re.compile(r"^\s*```")
_MD_LINK_INLINE_RE = re.compile(r"\[[^\]]+\]\([^)]+\)")
_NOISY_HEADING_SUFFIXES: tuple[str, ...] = (
    "> read more",
    "> see also",
    "> related articles",
    "> references",
    "> external links",
)


def is_low_value_chunk(heading_path: str, text: str) -> bool:
    """Detect boilerplate navigation/link-list chunks such as '## Read more'."""
    lower_heading = heading_path.strip().lower()
    if any(lower_heading.endswith(suffix) for suffix in _NOISY_HEADING_SUFFIXES):
        return True
    if lower_heading in {"read more", "see also", "related articles"}:
        return True

    # Drop chunks where most non-header content is just Markdown links
    stripped_links = _MD_LINK_INLINE_RE.sub("", text)
    plain_words = re.findall(r"[a-zA-Z0-9]{2,}", stripped_links)
    link_count = len(_MD_LINK_INLINE_RE.findall(text))
    return link_count >= 2 and len(plain_words) < 12


@dataclass(frozen=True, slots=True)
class DocChunk:
    """A single indexable chunk extracted from MikroTik documentation."""

    chunk_id: str
    title: str
    heading_path: str
    source_url: str
    routeros_path: str | None
    text: str
    content_hash: str


def _deterministic_id(source_url: str, heading_path: str, index: int, text: str) -> str:
    """Produce a stable UUID-shaped hex string for idempotent Qdrant upserts."""
    digest = hashlib.sha256(f"{source_url}|{heading_path}|{index}|{text}".encode()).hexdigest()
    # Format first 32 hex chars as UUID v4-compatible identifier expected by Qdrant
    return f"{digest[:8]}-{digest[8:12]}-{digest[12:16]}-{digest[16:20]}-{digest[20:32]}"


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "section"


def _extract_routeros_path(text: str, heading_path: str) -> str | None:
    """Infer the most specific RouterOS CLI path referenced by a chunk."""
    for candidate in (heading_path, text[:800]):
        match = _ROUTEROS_PATH_RE.search(candidate)
        if match:
            return match.group(1).rstrip("/.,;:)")
    return None


def _split_into_documents(raw_text: str, base_url: str) -> list[tuple[str, str, str]]:
    """Split llms-full.txt into (title, source_url, markdown_body) tuples.

    Supports both:
    - llmstxt.org documents separated by `---` lines with `URL:` / `Source:` headers
    - continuous Markdown where top-level `# Heading` starts a new page
    """
    lines = raw_text.splitlines()
    raw_sections: list[list[str]] = []
    current: list[str] = []
    in_fence = False

    for line in lines:
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            current.append(line)
            continue

        if not in_fence and _DOC_SEPARATOR_RE.match(line):
            if any(ln.strip() for ln in current):
                raw_sections.append(current)
            current = []
            continue

        if (
            not in_fence
            and line.startswith("# ")
            and any(ln.strip() and not _SOURCE_URL_RE.match(ln.strip()) for ln in current)
        ):
            # Start a new document when encountering another H1 outside code blocks
            if any(ln.strip() for ln in current):
                raw_sections.append(current)
            current = [line]
            continue

        current.append(line)

    if any(ln.strip() for ln in current):
        raw_sections.append(current)

    documents: list[tuple[str, str, str]] = []
    for section in raw_sections:
        title = "MikroTik Documentation"
        source_url = ""
        body_lines: list[str] = []

        for ln in section:
            stripped = ln.strip()
            if not source_url:
                url_match = _SOURCE_URL_RE.match(stripped)
                if url_match:
                    source_url = url_match.group(1).rstrip(")")
                    continue
                if stripped.startswith(">") and "manual.mikrotik.com" in stripped:
                    link_match = _MD_LINK_URL_RE.search(stripped)
                    if link_match:
                        source_url = link_match.group(1).rstrip(").,>")
                        continue

            if title == "MikroTik Documentation":
                h_match = _HEADING_RE.match(ln)
                if h_match and len(h_match.group(1)) == 1:
                    title = h_match.group(2).strip()
                    body_lines.append(ln)
                    continue

            body_lines.append(ln)

        body = "\n".join(body_lines).strip()
        if not body:
            continue

        if not source_url:
            source_url = f"{base_url.rstrip('/')}#{_slugify(title)}"

        documents.append((title, source_url, body))

    return documents


def _split_blocks(markdown_body: str, title: str) -> list[tuple[str, str]]:
    """Split a document into (heading_path, block_text) keeping code fences intact."""
    headings: dict[int, str] = {1: title}
    blocks: list[tuple[str, str]] = []
    buf: list[str] = []
    in_fence = False

    def flush() -> None:
        text = "\n".join(buf).strip()
        buf.clear()
        if not text:
            return
        path = " > ".join(headings[k] for k in sorted(headings) if headings[k])
        blocks.append((path, text))

    for line in markdown_body.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            buf.append(line)
            continue

        if not in_fence:
            h_match = _HEADING_RE.match(line)
            if h_match:
                flush()
                level = len(h_match.group(1))
                headings[level] = h_match.group(2).strip()
                for deeper in [k for k in list(headings) if k > level]:
                    del headings[deeper]
                buf.append(line)
                continue

        buf.append(line)

    flush()
    return blocks


def _split_large_block(text: str, chunk_size: int, chunk_overlap: int) -> list[str]:
    """Split an oversized block into overlapping chunks without breaking code fences."""
    if len(text) <= chunk_size:
        return [text]

    # Group lines into atomic units: either a paragraph line or an entire fenced code block
    units: list[str] = []
    buf: list[str] = []
    in_fence = False

    for line in text.splitlines():
        if _FENCE_RE.match(line):
            buf.append(line)
            in_fence = not in_fence
            if not in_fence:
                units.append("\n".join(buf))
                buf = []
            continue

        if in_fence:
            buf.append(line)
        elif not line.strip():
            if buf:
                units.append("\n".join(buf))
                buf = []
        else:
            buf.append(line)

    if buf:
        units.append("\n".join(buf))

    chunks: list[str] = []
    current = ""
    for unit in units:
        candidate = f"{current}\n\n{unit}".strip() if current else unit
        if len(candidate) <= chunk_size:
            current = candidate
            continue

        if current:
            chunks.append(current)
            tail = current[-chunk_overlap:].strip() if chunk_overlap > 0 else ""
            # Avoid starting overlap tail inside an unmatched code fence
            if tail.count("```") % 2 != 0:
                tail = ""
            current = f"{tail}\n\n{unit}".strip() if tail else unit
        else:
            # Single atomic unit exceeds chunk_size; keep it intact if code block
            chunks.append(unit[: chunk_size * 2])
            current = ""

    if current:
        chunks.append(current)

    return chunks


def chunk_mikrotik_manual(
    raw_text: str,
    *,
    base_url: str = "https://manual.mikrotik.com/docs",
    chunk_size: int = 1400,
    chunk_overlap: int = 200,
    min_chunk_chars: int = 40,
) -> list[DocChunk]:
    """Parse manual.mikrotik.com/llms-full.txt into structured, overlapping DocChunks."""
    documents = _split_into_documents(raw_text, base_url=base_url)
    all_chunks: list[DocChunk] = []

    for title, source_url, body in documents:
        blocks = _split_blocks(body, title=title)
        chunk_idx = 0

        for heading_path, block_text in blocks:
            parts = _split_large_block(block_text, chunk_size, chunk_overlap)
            for part in parts:
                cleaned = part.strip()
                if len(cleaned) < min_chunk_chars:
                    continue
                if is_low_value_chunk(heading_path, cleaned):
                    continue

                contextual_text = f"[{heading_path}]\n{cleaned}"
                content_hash = hashlib.sha256(contextual_text.encode()).hexdigest()
                routeros_path = _extract_routeros_path(cleaned, heading_path)
                chunk_id = _deterministic_id(source_url, heading_path, chunk_idx, content_hash)

                all_chunks.append(
                    DocChunk(
                        chunk_id=chunk_id,
                        title=title,
                        heading_path=heading_path,
                        source_url=source_url,
                        routeros_path=routeros_path,
                        text=contextual_text,
                        content_hash=content_hash,
                    )
                )
                chunk_idx += 1

    return all_chunks
