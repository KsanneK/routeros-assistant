# RouterOS Assistant

Chrome extension (Manifest V3) that adds a side panel chat to MikroTik WebFig. Answers come from a local RAG stack (FastAPI, Qdrant, Ollama) indexed against the official RouterOS v7 manual (`https://manual.mikrotik.com/llms-full.txt`).

![RouterOS Assistant chat](docs/screenshot.png)

## What it does

- Answers RouterOS v7 questions using hybrid search (dense + sparse) in Qdrant, with inline citations (`[C1]`, `[C2]`, ...) linking back to the manual.
- Streams responses over SSE (`POST /api/v1/chat/stream`) with a cancel button.
- Renders RouterOS code blocks with **Copy**, **To terminal** (opens WebFig Terminal and pastes without pressing Enter), and **Open in WebFig** links parsed from CLI paths.
- Supports [per-change RouterOS approval](#approve-a-routeros-change) with a live preview and a single-use decision. Writes are disabled by default (`ROUTEROS_ALLOW_WRITE=false`).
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
Compose publishes backend port 8000 on 127.0.0.1 only.

```bash
make docker-up  # use make docker-up-gpu for the GPU profile
curl -i http://localhost:8000/api/v1/chat \
  -H 'Content-Type: application/json' \
  -d '{"question":"What does connection-state mean?","include_proposals":false}'
curl -sS http://localhost:8000/api/v1/quality | python -m json.tool
curl -sS 'http://localhost:8000/api/v1/quality?transport=sse' | python -m json.tool
docker logs --tail 100 -f mikrotik-backend 2>&1 | grep --line-buffered chat_quality
```

The window restores the last 500 finalized attempts from SQLite at startup.
The optional `transport` filter (`json` or `sse`) applies **after** selecting
the window. Validation errors never enter the window.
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

### Local Ollama evaluation and thumbs feedback

To run the judge and see scores in the side panel, set these root `.env` values
on a trusted local setup, then rebuild both components:

```dotenv
QUALITY_STATS_ENABLED=true
RAG_EVAL_ENABLED=true
RAG_EVAL_MODEL=
```

```bash
make docker-up  # or make docker-up-gpu
(cd apps/extension && npm ci && npm run typecheck && npm run build)
```

Reload the unpacked extension at `chrome://extensions` and reopen the side panel.
Leave the judge model blank to reuse `LLM_MODEL`. To use another model, pull it
into the same Ollama instance first and set its local tag in `RAG_EVAL_MODEL`.
Use a local Ollama URL and locally installed models for offline inference.
No API keys, additional services or new ingestion are required.

1. Ask a question. After a successful stream, click **Helpful** (👍) or **Not helpful** (👎).
   Choose the other thumb to change the vote or click the selected one to remove it.
   Voting works even when both flags are off. Refusals can be rated. Interrupted
   requests and errors cannot. A vote does not train a model or change retrieval.
2. Click **Check evaluation** on a generated answer to fetch its scores. If pending,
   check again later. The button reads an existing result without triggering inference.
3. Inspect the aggregate window and compare scores for positive and negative votes:

```bash
curl -sS 'http://localhost:8000/api/v1/quality?transport=sse' | jq '{feedback,evaluation}'
docker logs -f mikrotik-backend 2>&1 | grep --line-buffered -E 'rag_evaluation|chat_feedback'
```

For API clients, substitute the returned `X-Request-ID` in the following commands:

```bash
ID='REPLACE_WITH_REQUEST_ID'
curl -sS "http://localhost:8000/api/v1/quality/$ID"
curl -sS -X POST http://localhost:8000/api/v1/feedback -H 'Content-Type: application/json' \
  -d "{\"request_id\":\"$ID\",\"vote\":\"up\"}"
```

`vote` accepts `"up"`, `"down"` or JSON `null`. The latest vote per response wins.
The feedback endpoint has no user accounts or authentication. Anyone with the
request ID and backend access can replace a vote. Keep access and logs private.
Both quality GET routes require `QUALITY_STATS_ENABLED=true`. The detail route
returns the current vote and evaluation even after a restart or window eviction.
Known completed IDs remain rateable while their records exist in SQLite.

| Measure | Interpretation |
| --- | --- |
| `faithfulness` | Judge rating of support for factual claims and commands in the retrieved excerpts, from 0 to 4 divided by 4. |
| `answer_relevance` | Judge rating of how directly the answer satisfies the question, from 0 to 4 divided by 4. |
| `context_precision` | Mean precision at ranks the judge marked useful. Zero if none. Useful ranks 1 and 3 yield (1 + 2/3) / 2. |
| `relevant_fraction` | Useful excerpts divided by all returned excerpts. Detects irrelevant trailing results even if context precision is high. |
| `feedback.positive_rate` | Upvotes divided by all active votes. Check `coverage`, the fraction of completed turns rated, before interpreting this. |
| `evaluation.by_vote` | Count and mean scores for each vote among successfully judged generated answers. Unrated turns still contribute to overall means. |

**Runtime and limits.** Each generated answer can add one background Ollama call.
It receives the current question, cleaned answer, and original ranked headings and
passages, without separate history, WebFig context or proposals. The telemetry
window and events store metadata and scores only. One judge call runs at a time,
with at most eight outstanding jobs per process. Overflow is `skipped`. Timeouts,
invalid JSON, out-of-range scores and unknown IDs are `failed`. Only `completed`
jobs contribute to means. A busy judge can slow subsequent chats on shared hardware.

These are reference-free estimates. The judge may share the generator's biases,
miss conversational context or receive truncated input if its context is too small.
Use the same judge and question set across runs. For example, low faithfulness
despite high context precision suggests reviewing the generated claims against
the sources. High scores with downvotes warrant manual review of user intent.
No score validates a command for execution on a particular router.

## SQLite history and local RouterOS benchmark

The backend opens `data/quality/quality.sqlite3` on startup, even when the quality
GET routes are disabled. Compose mounts the directory at `/data/quality`.
For a host process launched from `apps/backend`, override `QUALITY_DB_PATH` if needed.
The directory must be writable by the backend user. If your Linux UID or GID
differs from 1000, pass `HOST_UID=$(id -u) HOST_GID=$(id -g) make docker-up`.
Use a single backend worker per database. Startup marks abandoned live judge jobs
as cancelled because their input is never saved.

- `chat_results` holds request IDs, timestamps, telemetry, judge scores and the
  latest vote. It excludes chat questions, answers, passages, history and credentials.
- `benchmark_runs` and `benchmark_results` are separate from live chat. They
  include the fixed test questions, reference answers, sources, generated answers,
  scores, timing and selected model and retrieval settings. Benchmark traffic
  never enters the live quality window.
- Storage grows until you archive or remove it. Protect database files, reports
  and request IDs. Use SQLite's backup command for a consistent live copy.
  Never copy the main file alone while write-ahead logging is active.

Inspect daily feedback across all retained chat attempts with the SQLite CLI:

```bash
sqlite3 -header -column data/quality/quality.sqlite3 "
  SELECT date(created_at) AS day, count(*) AS attempts,
         count(vote) AS rated, sum(CASE WHEN vote='up' THEN 1 ELSE 0 END) AS helpful
  FROM chat_results GROUP BY day ORDER BY day DESC;"
```

### Run and review a benchmark

The [English dataset](apps/backend/app/routeros_v7.csv) contains 100 single-turn
questions, ten per topic. It covers DHCP server, DHCP client, DNS, NTP, simple
queues, bridge VLANs, bonding, VRRP, routing and logging. Each case has a stable
ID, a concise reference and a chapter link from the [MikroTik manual index](https://manual.mikrotik.com/llms.txt).
These are authored references for regression testing. Review them against your
target release before treating scores as an acceptance criterion.

Start the backend and local Ollama with the configured models and index the
manual once as described in Setup. Both quality flags can stay off. The CLI
runs retrieval and generation sequentially through the application orchestrator
with proposals disabled. It never invokes a router action. It sends the reference
only to the judge, after generation. The judge uses `RAG_EVAL_MODEL` or falls back
to `LLM_MODEL`. Use locally installed models and a local Ollama server.
The CLI does not download the source links or require a cloud service.

```bash
make benchmark ARGS="--topic dns --limit 2 --label smoke"
make benchmark ARGS="--label baseline" > baseline.json
make benchmark ARGS="--list"
RUN_ID=$(jq -r .id baseline.json)
make benchmark ARGS="--report $RUN_ID --details" > details.json
jq '.results[] | select(.correctness == null or .correctness < 0.75) |
    {case_id, status, question, reference, answer, correctness, source}' details.json
```

For host installations run `python -m app.benchmark` with the same arguments
from `apps/backend` and export the environment settings for your local services.
Progress goes to stderr and JSON goes to stdout. Each result commits separately.
An interrupted run has a null `finished_at`. Use `--list` and `--report ID` to
inspect partial results without invoking either model or Qdrant. The CLI exits
with status 1 after reporting generation or judge errors on a new run.

**Interpretation.** The judge scores correctness against the reference on a
0–4 scale normalized to 0–1. A retrieval refusal counts as zero because each
case has an expected answer. Generation and judge errors have null correctness
and are excluded from that mean. The four reference-free metrics use only
successfully scored cases. Mean latency covers generation and retrieval,
including refusals, excluding judge time and generation failures.

Compare `overall` and `by_topic` with the same question subset, dataset hash,
judge, rubric hash and indexed manual. Check `expected`, `count` and `statuses`
before comparing means. After changing a retrieval option in `.env`, recreate
the backend, run another label and compare both reports:

```bash
make docker-up
make benchmark ARGS="--label tuned" > tuned.json
jq '{label, overall, dns: .by_topic.dns}' baseline.json tuned.json
```

A judge can reward its own mistakes or overlook missing context. Read the
individual answers when scores change. Model tags and collection names do
not pin model weights or the indexed corpus.

## Local quality dashboard

Run `make dashboard` from the repository root with the usual Compose `.env` file.
Open [http://127.0.0.1:8010](http://127.0.0.1:8010). Stop it with Ctrl+C.
This builds the backend image and starts a separate dashboard process. It
does not start the chat API, Qdrant or Ollama. With the backend dependencies
already installed you can also run it directly:

```bash
cd apps/backend
python -m uvicorn app.dashboard:app --host 127.0.0.1 --port 8010
```

History views open read-only snapshots of the backend SQLite file independently
of `QUALITY_STATS_ENABLED`. Starting a benchmark writes only benchmark data.
The dashboard does not start the chat application or modify pending chat jobs.
Keep it on loopback. It has no login, exposes benchmark answers and can start
compute-intensive jobs. All scripts, styles and charts are bundled locally.

![Quality overview with synthetic chat and benchmark data](docs/quality-dashboard.png)

*Illustrative data from a temporary SQLite fixture. No demonstration data is installed.*

- **Overview** shows daily chat activity and mean judge scores over 7, 30 or
  90 UTC calendar days or all recorded history. Days without samples leave
  gaps. Expand daily measurements for exact values. Grounding and mean latency
  use generated answers. Helpful rate uses rated turns, including refusals,
  grouped by chat date with the latest vote. Recent benchmarks ignore the
  chat range. Select **Refresh** to read new records.
- **Compare runs** shows candidate minus baseline differences in percentage
  points and seconds, topic scores and stored settings. A warning identifies
  incompatible or incomplete runs. For comparable runs, expand lower-scoring
  questions to inspect both answers against the reference.
- **Model ranking** uses the selected run's case IDs, dataset hash, judge and
  rubric hash. Only finished runs with a correctness value for every expected
  case qualify. Refusals count as zero. Each matching run contributes equally
  to its model's mean. A model here represents the whole RAG setup. Check
  retrieval settings and the indexed corpus before attributing differences
  to model weights.
- **Answer review** defaults to missing scores and correctness below 75%.
  Filter by topic, refusal or technical error, or search the case ID, question,
  answer and reference. Generated text is rendered as plain text. Ordinary
  chat text is never stored, so only benchmark answers are available here.

If the database is empty, collect chat data or open **Run benchmark**.
The dashboard works with the existing schema and does not require reindexing.

### Launch benchmarks in the dashboard

Open [Run benchmark](http://127.0.0.1:8010/#runner). History remains available
without model services. New runs need a writable SQLite directory, the indexed
Qdrant collection and a local Ollama server with the required models installed.

For Ollama running on the host, start the usual stack with `make docker-up`
and run `make dashboard` in another terminal. If you use the Docker GPU profile,
give both commands the same Ollama URL:

```bash
export OLLAMA_DOCKER_URL=http://ollama:11434
make docker-up-gpu
make dashboard
```

1. Enter a run label. Select all topics or one topic and adjust the question
   count. The runner takes the first N cases in dataset order, as the CLI does.
2. Select the answer and judge models. The dashboard reads installed tags from
   the configured Ollama server. **Refresh** reloads the list. It never pulls
   models. The runner checks selected models before starting and rejects remote
   model entries and known non-chat models. Use the same judge for comparisons.
3. Adjust top K, minimum match score, dense and sparse candidate limits, query
   rewriting, reranking, rerank candidate count, temperature and output token
   limit. These choices affect only the submitted run. The embedding model and
   collection stay fixed to match the index. Nothing changes in the chat worker
   or `.env`.
4. Select **Start benchmark**. The live panel polls every second during a run.
   It shows elapsed time, the current question and stage, committed results,
   running correctness, refusals and errors. Correctness includes refusals as
   zero and excludes technical errors. **Review answers** opens saved cases.
5. Closing the browser tab leaves the job running. Return to the tab to reconnect.
   **Cancel run** stops the dashboard task and keeps committed cases. Partial
   runs show as unfinished in history and do not enter model rankings.

![Benchmark controls and live progress with simulated model responses](docs/benchmark-runner.png)

Use one dashboard process. It accepts one active dashboard run at a time.
The CLI is independent and can compete for the same resources. Stopping the
dashboard process interrupts its job. A restart preserves committed rows but
does not resume work. The runner uses the existing benchmark tables and never
adds synthetic traffic to chat statistics. No router actions are requested.

## Optional tuning

These variables can be set in `.env` if needed:

- `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`, `OLLAMA_MAX_LOADED_MODELS=2` for lower VRAM usage.
- `HSA_OVERRIDE_GFX_VERSION=x.y.z` for AMD ROCm GPUs that require an architecture override.
- `EMBEDDING_MODEL=bge-m3` (or any other Ollama embedding model); vector dimensions are detected automatically during ingestion.

## Approve a RouterOS change

The side panel can submit one structured [RouterOS v7 REST](https://manual.mikrotik.com/docs/developer-guides/rest-api/) change at a time. Writes are off by default. Generated CLI text, rollback hints and chat replies never authorize a REST request.

![Review of a test DNS change in the side panel](docs/router-approval.png)

### Configure a trusted local backend

1. Start with a lab router. Enable `www-ssl` on a trusted management network and use a dedicated account with the minimum permissions for REST reads and the intended writes. The backend must trust the certificate and the hostname must match. For a private CA, mount a trusted CA bundle in the backend container and set `SSL_CERT_FILE` to its path. Keep a backup and an independent management connection.
2. Generate a private action key with `python -c "import secrets; print(secrets.token_urlsafe(32))"`. Put it and the router settings in the root `.env`. Never paste secrets into chat. Replace all placeholders below.
3. **REST changes have no automatic rollback here.** Keep `ROUTEROS_REQUIRE_SAFE_MODE=true` to block execution if you need Safe Mode. Only opt in to the following settings if you accept this limitation.

```dotenv
ROUTEROS_BASE_URL=https://router.example
ROUTEROS_USERNAME=your-dedicated-account
ROUTEROS_PASSWORD=your-router-password
ROUTEROS_VERIFY_TLS=true
ROUTEROS_ACTION_KEY=replace-with-your-random-key
ROUTEROS_ALLOW_WRITE=true
ROUTEROS_REQUIRE_SAFE_MODE=false
```

4. Recreate the backend with `make docker-up`, rebuild with `make extension-build` and reload the extension in Chrome. Use a single backend worker and a loopback URL such as `http://127.0.0.1:8000`. Saving extension settings again removes legacy router credentials stored by earlier versions. The configured backend selects the router independently of the WebFig tab.

### How chat decides when to offer a change

After answering a question with sufficient retrieval results, the backend asks the configured local Ollama chat model to classify the original message. This short JSON call runs for both regular and streaming chat when `include_proposals=true`. It can delay the final card or completion event. Benchmark requests skip this step.

- **Change** requests a structured proposal. A desired outcome such as “I need lab.example to resolve to 192.0.2.10 on this router” can trigger a card without an imperative verb.
- **Information** keeps the answer without a card, for example “How do I add an A record?”
- **Unclear** asks for more detail. Include the target and desired state in one message because the classifier does not see prior turns, generated answers or retrieved text.

Classification errors and empty proposal results show a warning. There is no keyword fallback. Classification never contacts RouterOS or grants approval.

### Review every operation

Ask for a specific change, for example “Add a static DNS record for lab.example pointing to 192.0.2.1”. If a proposal appears, check the displayed backend origin. Enter the **action key** in the card and choose **Review change**. For an existing item, supply its exact RouterOS ID in the question and choose **Read item & review** to fetch that single item. The extension clears the key field and does not persist it.

Check the router, account, impact, HTTP method, path, current record and request body. Cancel with **Cancel** or Escape. To proceed, type the displayed phrase and select **Approve & apply** within two minutes. Each proposal needs a separate review. If the result is uncertain, inspect the router before attempting another change.

Supported resources are static DNS records, static DHCP leases, IPv4 firewall address list entries and filter rules. The backend [allowlist](apps/backend/app/routeros/approval.py) limits fields and operations. Add uses PUT, edit and enable/disable use PATCH, and remove uses DELETE. No bulk selectors, arbitrary scripts or automatic retries. Existing records are read again before writing. A changed record blocks the write, although another administrator could still change it between the last read and write. Additions do not check for duplicates. Firewall changes can disconnect you.

### API and trust boundaries

`POST /api/v1/actions/apply` still supports simulation. Direct writes are blocked even with `confirmed=true`. The extension sends the proposal to `POST /api/v1/actions/review` with the private `X-Action-Key` header (minimum 32 characters). The backend holds the exact request in memory. `POST /api/v1/actions/decision` accepts only the single-use token, confirmation phrase and boolean decision. Restarting the backend discards pending reviews.

Keep the backend, extension and action key private. The dialog requires human interaction in the extension. Anyone who controls the backend or has the action key can automate the API. To turn off execution, set `ROUTEROS_ALLOW_WRITE=false` and recreate the backend.

## Safety defaults

- Invalid `[Cn]` citations are stripped, and questions with retrieval scores below `RAG_MIN_SCORE` return a refusal instead of guessing.
- `ROUTEROS_ALLOW_WRITE=false` by default, so action proposals stay in dry-run mode.
- Dangerous REST paths (`reset-configuration`, `shutdown`, `reboot`, `file/remove`, `system/package`) are blocked by the validator.
- **To terminal** only pastes a single line and never presses Enter automatically.

## Dev commands

```bash
make backend-test     # pytest
make backend-lint     # ruff check + format check
make extension-build  # tsc + vite build
make contracts-gen    # export OpenAPI JSON + regenerate TS types
```

## License

[MIT](LICENSE)

## Live Router Context

The extension always routes questions automatically. Ask "How do I configure
WireGuard?" for documentation or "Do I have WireGuard configured?" for a
fresh read. For a follow-up like "How many peers?", the classifier gets the
previous live topic or topics on the same backend and router. It receives no earlier
snapshot or answer. A new question can switch topics.

Documentation and change proposals use the regular chat pipeline. To read
router settings, expand **Pair router for read-only access**, check the backend,
enter the action key once and click **Pair**. Without pairing, a question
classified as live stays in the input for resubmission after pairing. Invalid
classifier output or a failed read stops the request. Classification can be
wrong. Check the displayed source and data before acting on an answer.

Pairing via POST /api/v1/chat/live/pair with X-Action-Key returns a read-only
bearer token bound to the configured router origin. The panel stores the token
in local extension storage for that backend, separate from the action key.
Protect the browser profile. **Forget** removes the saved token locally.
Rotate the backend action key to revoke issued tokens. Write approvals are
unchanged and still require the action key.

Expand **Router data**
to verify the answer. The source is the backend's configured router, independent
of the current WebFig tab. VLAN interfaces do not describe bridge VLAN membership.

Use the same verified HTTPS origin, credentials and 32+ character action key as
for change reviews. Writes can stay disabled. Use a local model installed in
Ollama with cloud features disabled. The selected fields can contain internal
names and addresses. Only use trusted local backend and model endpoints.

POST /api/v1/chat/live defaults to auto. Classification works without a token.
Reading any router resource requires X-Live-Token or X-Action-Key.
The extension always sends `{"scope":"auto","question":"How much memory is free?"}`
with an optional `previous_scope` hint. Explicit scopes remain available to API clients.
Scopes are auto, system, interfaces, addresses, vlan, dhcp, dns, wireguard, bridge, bridge_ports, bridge_vlans, leases, pools, dhcp_clients, dns_settings, routes, ipv6, clock, ntp, identity, packages, lists.
WireGuard reads interfaces and peers separately, excluding key material.
A configured interface does not demonstrate tunnel connectivity. An unsupported
live classification returns HTTP 422 without a router read. Each live read
uses a fresh GET. Auto returns {"route":"documentation"} to request normal chat. The backend projects fields and sends at most 30 rows per source to
Ollama. The router may return more rows over the wire. The response includes
the read time, source, truncation flag and projected records. Live mode skips
documentation retrieval, action generation, evaluation and chat history reuse.

### Combined router questions

Ask "Which VLANs do I have, what IP addresses are assigned to them, and does
each have a DHCP server?" Auto can request up to five approved scopes in one
plan. The backend validates the entire plan, removes duplicates and runs the
GETs concurrently. WireGuard adds a peer read. A failed read stops the combined
answer. The separate requests do not constitute an atomic configuration snapshot.

When the plan includes VLAN interfaces and IPv4 addresses or DHCP servers,
the panel displays a table assembled by the backend. It matches the exact
VLAN interface name against each record's interface field, independent of VLAN
ID and parent bridge. The table covers all returned VLAN interfaces. Disabled
or invalid entries count as configured and are labeled. No matching local
DHCP server does not rule out an external DHCP server. The table does not
test connectivity or whether leases are being issued.

The API returns the selected `scopes` and keeps `scope` as the first selection
for older clients. The optional `previous_scope` accepts a single topic or a
list of up to five. For VLAN comparisons, `vlan_report` contains the full table
for the panel. Ollama sees the sampled records, totals, missing counts across
all VLAN interfaces and match counts for up to 30 interfaces. The raw preview
in **Router data** remains limited to 30 rows per source.
