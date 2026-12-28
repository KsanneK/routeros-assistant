.PHONY: help setup backend-test backend-lint extension-build contracts-gen docker-up docker-up-gpu ingest ingest-local benchmark

help:
	@echo "Available targets:"
	@echo "  setup           Install backend & extension dependencies"
	@echo "  backend-test    Run pytest suite"
	@echo "  backend-lint    Run ruff linter & formatter check"
	@echo "  extension-build Build Chrome extension (MV3)"
	@echo "  contracts-gen   Export OpenAPI schema and generate TypeScript types"
	@echo "  docker-up       Start Qdrant + Backend (Ollama on host)"
	@echo "  docker-up-gpu   Start Qdrant + Ollama (Docker GPU profile) + Backend"
	@echo "  ingest          Download and index manual.mikrotik.com/llms-full.txt (inside backend container)"
	@echo "  ingest-local    Download and index using local Python environment"
	@echo "  benchmark       Run local RouterOS questions or inspect results via ARGS"

setup:
	cd apps/backend && pip install -e ".[dev]"
	cd apps/extension && npm install

backend-test:
	cd apps/backend && pytest -v

backend-lint:
	cd apps/backend && ruff check . && ruff format --check .

extension-build:
	cd apps/extension && npm run typecheck && npm run build

contracts-gen:
	cd apps/backend && python -m app.export_openapi ../../packages/contracts/openapi.json
	cd packages/contracts && npm run generate

docker-up:
	docker compose -f docker/docker-compose.yml up -d --build

docker-up-gpu:
	docker compose -f docker/docker-compose.yml --profile gpu up -d --build

ingest:
	docker compose -f docker/docker-compose.yml exec backend python -m app.rag.ingest

ingest-local:
	cd apps/backend && python -m app.rag.ingest

benchmark:
	@docker compose -f docker/docker-compose.yml exec -T backend python -m app.benchmark $(ARGS)
