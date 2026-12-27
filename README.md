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
