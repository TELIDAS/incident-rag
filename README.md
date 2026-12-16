# incident-rag

Retrieval of similar past incidents (RAG) built on open data: SWE-bench tasks,
GitHub issues closed as duplicates, and Django Trac tickets closed as duplicates.
Given a new bug report, the system should find earlier bugs that describe the
same problem. Duplicate pairs serve as ground truth for evaluating that search.

## Stage status

| Stage | What | Status |
|---|---|---|
| 0 | Project skeleton (uv, ruff, pytest) | done |
| 1 | Data exploration: SWE-bench, GitHub duplicates, Django Trac | in progress |
| 2+ | Ingestion, pgvector index, embeddings, evaluation, MCP server | not started |

## Layout

- `src/incident_rag/` — package code
- `src/incident_rag/sources/` — source adapters (`base` protocol, `swebench`, `github_duplicates`)
- `tests/` — pytest tests
- `scripts/` — one-off exploration scripts
- `data/` — raw dumps and caches (not in git)

## Commands

```bash
uv sync                      # install dependencies into .venv
uv run pytest                # run tests
uv run ruff check            # lint
uv run ruff format           # format
uv run python scripts/<name>.py
```

## Secrets

Copy `.env.example` to `.env` and fill in `GITHUB_TOKEN`, `HF_TOKEN`, `DATABASE_URL`.
Code reads them from the environment only and never prints them.
