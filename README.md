# incident-rag

Give it a traceback and a short description, and it finds similar past bugs: what
broke, why, and what the fix changed. It runs locally on open models and works as an
MCP tool, so Claude can use earlier bugs as context when it investigates a new one.

The index holds 43,521 public bugs from 50+ Python projects: SWE-bench tasks, GitHub
issues and Django Trac tickets. Issues that maintainers closed as duplicates are the
ground truth for measuring search quality.

## Results

Queries are 3,737 bugs reported after 2021-01-01 and later closed as duplicates. Each
query sees only bugs created before it. **hit@5** is how often the original bug is in
the top 5. **File overlap@5** is how often one of the top 5 was fixed in a file that
the query's own fix also changes (1,000 SWE-bench tasks).

| Search | hit@1 | hit@5 | File overlap@5 |
|---|---|---|---|
| random bugs from the same repo | 0.5% | 1.7% | 8.9% |
| text only | 39.5% | 61.1% | **51.7%** |
| vector only | 50.1% | 72.2% | 42.3% |
| hybrid (RRF) | 49.6% | 74.7% | 51.1% |
| **hybrid + rerank** | **55.1%** | **78.5%** | 50.9% |

- Hybrid + rerank beats vector-only hit@5 by 6.3 points (95% interval 5.4 to 7.3).
- The reranker helps find duplicates but not shared files: there, text, hybrid and
  hybrid + rerank are within the margin of error (±3 points).
- With a frozen index (only bugs from before 2021), hybrid + rerank gets 73.9% hit@5
  and 35.2% file overlap@5.

Full tables are in [docs/evaluation.md](docs/evaluation.md). Search settings and the
reranker were chosen only on pairs from before 2021.

## How it works

```mermaid
flowchart LR
  S[SWE-bench, GitHub, Trac] --> D[One document per bug:<br/>exception, frames, summary, fix]
  D --> P[(Postgres + pgvector)]
  Q[Traceback + description] --> T[Text search:<br/>rare words, exact names]
  Q --> V[Vector search]
  P --- T
  P --- V
  T --> F[RRF, top 30]
  V --> F
  F --> R[Cross-encoder reranker]
  R --> A[Top 5 with cause, fix<br/>and why each matched]
```

1. **Documents.** Each source is an adapter that yields the same `Incident` type
   (`src/incident_rag/sources/`), so another bug tracker needs only a new adapter.
   A bug is reduced to its exception type and normalised message, up to 5 project
   frames, a short summary, and the files and functions its fix changed.
2. **Text search.** Postgres full-text search with each word weighted by how rare it
   is, plus a bonus for shared exceptions, functions and files.
3. **Vector search.** `BAAI/bge-base-en-v1.5` (MIT) embeddings in an HNSW index.
   Only the problem is embedded, never the fix.
4. **Reranking.** `Alibaba-NLP/gte-reranker-modernbert-base` (Apache 2.0) scores the
   top 30. Its order is fused with the other two, which worked better than letting it
   decide alone. It also beat `bge-reranker-base` and `ms-marco-MiniLM-L6-v2`.
5. **Root causes.** A local LLM (`Qwen3-4B-Instruct-2507`, Apache 2.0) reads the report
   and the patch and writes the cause and the fix. 4,067 bugs have one so far; other
   bugs with a known fix get a template summary of the changed files. The exact model
   input is stored next to each answer.

## Setup

You need Python 3.12, [uv](https://docs.astral.sh/uv/), Docker, and the GitHub CLI
signed in. GitHub is only read. The data is not in this repository, so you build it:

```bash
uv sync
make db-up        # Postgres + pgvector on localhost:55432
make explore      # find duplicate pairs (slow: waits for GitHub and Trac rate limits)
make documents    # build data/documents.jsonl
make index        # load, embed and index (about 20 minutes on an Apple M1)
make evaluate     # optional: rebuild the tables above (about 2 hours on an Apple M1)
make root-causes  # optional, Apple Silicon only: about 5 s per bug, resumable
```

After `make root-causes`, run `make documents index` again to load the new texts.
Vectors are reused. `make help` lists every command.

## Use it from Claude Code

```bash
claude mcp add incident-rag -- uv run --directory /path/to/incident-rag incident-rag-mcp
```

The server has one tool, `find_similar_incidents(text, repo?, top_k=5)`. The first
call loads the models and takes about 15 seconds; later calls take 1 to 3.
One result, shortened:

```json
{
  "doc_id": "swebench:django__django-13530",
  "title": "Using KeyTransform for JSONField produces invalid SQL in various places.",
  "root_cause": "When using KeyTransform in the ordering of ArrayAgg, the SQL generation ...",
  "fix_explanation": "The patch replaces direct calls to as_sql ... with compiler.compile() ...",
  "fix_files": ["django/db/models/expressions.py", "django/db/models/fields/json.py", "..."],
  "reasons": {
    "crash_in_code_this_fix_changed": ["django/db/models/fields/json.py:process_rhs"],
    "shared_names": ["keytransform", "process_rhs"],
    "found_by": {"text": 6, "vector": 7, "rerank": 1}
  }
}
```

Every call is written to the `search_log` table: query, found ids, scores, duration
and error.

## Personal data

E-mails, @mentions, user names in paths, sign-offs, tokens and secrets are replaced
before a document is stored and before a query is logged. Personal names inside
ordinary prose are not detected.

## Limits

- Most GitHub issues and all Trac tickets have no known fix, so such results show a
  similar bug without its cause.
- LLM root causes were spot-checked, not measured. Treat them as hints.
- A result may have been unresolved when the query was reported: the time split uses
  creation dates, not fix dates.
- Half of the test pairs (1,866) rest only on a "duplicate of" comment, with no
  duplicate status or label on the issue. On confirmed pairs alone, hybrid + rerank gets 74.6% hit@5.
- In 128 test queries the report itself mentions the original's number. Without them
  hit@5 is 78.2%.

## Development

```bash
make test
make lint
```

## License

The code is under the [MIT License](LICENSE). The bug reports it downloads belong to
their authors and are not part of this repository.
