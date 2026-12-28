# RouterOS Assistant

Chrome extension (Manifest V3) that adds a side panel chat to MikroTik WebFig. Answers come from a local RAG stack (FastAPI, Qdrant, Ollama) indexed against the official RouterOS v7 manual (`https://manual.mikrotik.com/llms-full.txt`).

![RouterOS Assistant chat](docs/screenshot.png)

## What it does

- Answers RouterOS v7 questions using hybrid search (dense + sparse) in Qdrant, with inline citations (`[C1]`, `[C2]`, ...) linking back to the manual.
- Streams responses over SSE (`POST /api/v1/chat/stream`) with a cancel button.
- Renders RouterOS code blocks with **Copy**, **To terminal** (opens WebFig Terminal and pastes without pressing Enter), and **Open in WebFig** links parsed from CLI paths.
- Generates optional REST API change proposals with diffs, risk levels, and rollback commands. Writes are disabled by default (`ROUTEROS_ALLOW_WRITE=false`).
- Detects the active WebFig menu/path to boost relevant documentation.
- Supports Light, Dark, and System themes.

## Structure

```text
├── apps/
│   ├── backend/      # FastAPI, Qdrant hybrid search, Ollama client, RouterOS REST client
│   └── extension/    # Chrome Extension (Manifest V3, React, TypeScript, Vite)
├── packages/
│   └── contracts/    # Shared TypeScript API types and OpenAPI export script
├── docker/
│   └── docker-compose.yml
├── .github/workflows/
├── .env.example
└── Makefile
```

## Setup

1. Copy the example env file:
   ```bash
   cp .env.example .env
   ```

2. Pull the models in Ollama and start Qdrant + backend:
   ```bash
   ollama pull qwen3.5:9b
   ollama pull qwen3-embedding:0.6b
   make docker-up
   ```
   On Linux, if Ollama runs via `systemd`, expose it so the backend container can reach it at `host.docker.internal:11434`:
   ```bash
   sudo systemctl edit ollama
   ```
   ```ini
   [Service]
   Environment="OLLAMA_HOST=0.0.0.0:11434"
   ```
   ```bash
   sudo systemctl restart ollama
   ```

   To run Ollama inside Docker instead, use the `gpu` profile:
   ```bash
   OLLAMA_DOCKER_URL=http://ollama:11434 make docker-up-gpu
   ```

3. Index the RouterOS v7 manual:
   ```bash
   make ingest
   ```
   Check health with `curl http://localhost:8000/health`.

4. Build the extension:
   ```bash
   cd apps/extension
   npm install
   npm run typecheck
   npm run build
   ```
   Open `chrome://extensions`, enable **Developer mode**, click **Load unpacked**, and select `apps/extension/dist`.

## Answer quality

Both chat endpoints emit one INFO event named `chat_quality` per finalized attempt.
Match the response header `X-Request-ID` to `request_id`. In production JSON logs,
the fields are under `quality`. In development they follow the event name.
Events contain the model, transport, outcome, retrieval count and top score,
distinct valid and invalid citation ID counts before cleanup, grounding and confidence.
They omit questions, answers, context, excerpts, exception text and proposals.
Successful query rewrites also omit the original and rewritten question.

To enable the optional aggregate endpoint, set `QUALITY_STATS_ENABLED=true` in
the root `.env` and rebuild the backend. The endpoint has no authentication.
Keep it disabled on untrusted networks or restrict access at a reverse proxy.
The default Compose file publishes port 8000 on all interfaces.

```bash
make docker-up  # use make docker-up-gpu for the GPU profile
curl -i http://localhost:8000/api/v1/chat \
  -H 'Content-Type: application/json' \
  -d '{"question":"What does connection-state mean?","include_proposals":false}'
curl -sS http://localhost:8000/api/v1/quality | python -m json.tool
curl -sS 'http://localhost:8000/api/v1/quality?transport=sse' | python -m json.tool
docker logs --tail 100 -f mikrotik-backend 2>&1 | grep --line-buffered chat_quality
```

The window holds the last 500 finalized attempts per process in memory, even
when the endpoint is disabled. A restart clears it. The optional `transport`
filter (`json` or `sse`) applies **after** eviction. Validation errors never
enter the window. Collect logs externally for longer retention or multiple workers.
Rates range from 0 to 1. Empty samples return `null` for rates, means and percentiles.

| Field | Interpretation |
| --- | --- |
| `requests`, `outcomes` | Total attempts split into generated answers, no results, low scores, errors and interruptions. An SSE error can arrive over HTTP 200. Closing a stream before completion counts as interrupted. |
| `refusal_rate` | No results plus low scores divided by generated answers plus these refusals. Check ingestion and retrieval settings if this rises. |
| `grounded_rate` | Fraction of generated answers meeting the score threshold with at least one valid citation and no invalid IDs. |
| `missing_citation_rate`, `invalid_citation_rate` | Fractions of generated answers with zero valid IDs or any unknown ID. An answer citing only unknown IDs contributes to both. |
| `mean_confidence` | Mean guardrail score across generated answers. The heuristic combines match strength, citation presence and an invalid-ID penalty. |
| `p95_latency_ms`, `p95_retrieval_ms`, `p95_first_token_ms` | Nearest-rank 95th percentiles for generated answers. Total server time includes optional proposals. Retrieval includes rewriting, hybrid search and reranking. First-token time starts at stream processing and only includes SSE answers with tokens. |

Compare the same set of questions before and after tuning. Inspect `rewrite_ms`,
`search_ms` and `rerank_ms` in individual logs when retrieval slows down.
Skipped steps can take zero milliseconds. If refusals rise while grounding improves,
the model may simply be answering fewer questions. Check a sample against the cited
manual sections: a valid citation ID cannot establish that a claim is true, and
confidence is not a calibrated probability of correctness.

## Optional tuning

These variables can be set in `.env` if needed:

- `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`, `OLLAMA_MAX_LOADED_MODELS=2` for lower VRAM usage.
- `HSA_OVERRIDE_GFX_VERSION=x.y.z` for AMD ROCm GPUs that require an architecture override.
- `EMBEDDING_MODEL=bge-m3` (or any other Ollama embedding model); vector dimensions are detected automatically during ingestion.

## Safety defaults

- Invalid `[Cn]` citations are stripped, and questions with retrieval scores below `RAG_MIN_SCORE` return a refusal instead of guessing.
- `ROUTEROS_ALLOW_WRITE=false` by default, so action proposals stay in dry-run mode.
- Dangerous REST paths (`reset-configuration`, `shutdown`, `reboot`, `file/remove`, `system/package`) are blocked by the validator.
- **To terminal** never presses Enter automatically.

## Dev commands

```bash
make backend-test     # pytest
make backend-lint     # ruff check + format check
make extension-build  # tsc + vite build
make contracts-gen    # export OpenAPI JSON + regenerate TS types
```

## License

[MIT](LICENSE)
