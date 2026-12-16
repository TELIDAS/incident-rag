DATABASE_URL ?= postgresql://incident_rag:incident_rag@localhost:55432/incident_rag
export DATABASE_URL

.PHONY: help db-up db-down db-status db-logs db-psql test lint explore documents root-causes index evaluate mcp

help:  ## list targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

db-up:  ## start Postgres+pgvector on localhost:55432 and wait until it is ready
	docker compose up -d --wait
	docker compose exec -T postgres psql -U incident_rag -d incident_rag \
		-c "CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS pg_trgm;" \
		-c "SELECT extname, extversion FROM pg_extension WHERE extname IN ('vector','pg_trgm');"

db-down:  ## stop the container (data stays in the volume)
	docker compose stop

db-status:  ## container state
	docker compose ps

db-logs:  ## last Postgres log lines
	docker compose logs --tail 50 postgres

db-psql:  ## open psql inside the container
	docker compose exec postgres psql -U incident_rag -d incident_rag

test:  ## run tests
	uv run pytest -q

lint:  ## ruff check + format check
	uv run ruff check
	uv run ruff format --check

explore:  ## stage 1: find duplicate pairs (GitHub token from gh; slow, cached)
	uv run python scripts/explore_swebench.py
	GITHUB_TOKEN=$$(gh auth token) uv run python scripts/explore_github_duplicates.py
	uv run python scripts/explore_django_trac.py

documents:  ## stage 2: build data/documents.jsonl (GitHub token from gh)
	GITHUB_TOKEN=$$(gh auth token) uv run python scripts/build_documents.py

root-causes:  ## stage 2b: LLM root causes on this Mac (resumable)
	uv run --group llm python scripts/generate_root_causes.py

index:  ## stage 3: load documents into Postgres, embed and index them
	uv run python scripts/index_documents.py

evaluate:  ## stage 4: compare the four search modes on the test part
	uv run python scripts/evaluate.py

mcp:  ## stage 5: run the MCP server on stdio
	uv run incident-rag-mcp
