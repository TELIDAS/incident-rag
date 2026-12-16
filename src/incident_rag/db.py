"""Postgres schema and loading for the incident index.

One row per document. Search columns:
- search_tsv: weighted full-text vector (A title + exact names, B exception and
  frames, C summary, D start of the description);
- trace_idents / fix_idents / code_idents and their union all_idents: exact names;
- embedding: vector from the embedding model, cosine distance, HNSW index.
"""

import json
import os
from collections.abc import Iterable

import psycopg
from pgvector.psycopg import register_vector

from incident_rag.identifiers import code_identifiers, fix_identifiers, trace_identifiers
from incident_rag.scrub import scrub_pii

DEFAULT_URL = "postgresql://incident_rag:incident_rag@localhost:55432/incident_rag"
DESCRIPTION_IN_TSV_CHARS = 4000


def connect(url: str | None = None) -> psycopg.Connection:
    conn = psycopg.connect(url or os.environ.get("DATABASE_URL") or DEFAULT_URL, autocommit=True)
    conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
    register_vector(conn)
    return conn


def schema_sql(dim: int) -> str:
    return f"""
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS incidents (
    doc_id text PRIMARY KEY,
    source text NOT NULL,
    repo text NOT NULL,
    created_at timestamptz NOT NULL,
    url text,
    title text,
    summary text,
    description text,
    exception_type text,
    exception_message text,
    frames jsonb NOT NULL DEFAULT '[]',
    fix_files text[] NOT NULL DEFAULT '{{}}',
    fix_functions text[] NOT NULL DEFAULT '{{}}',
    test_files text[] NOT NULL DEFAULT '{{}}',
    fix_summary text,
    root_cause text,
    fix_explanation text,
    llm_model text,
    same_as text[] NOT NULL DEFAULT '{{}}',
    extra jsonb NOT NULL DEFAULT '{{}}',
    trace_idents text[] NOT NULL DEFAULT '{{}}',
    fix_idents text[] NOT NULL DEFAULT '{{}}',
    code_idents text[] NOT NULL DEFAULT '{{}}',
    all_idents text[] NOT NULL DEFAULT '{{}}',
    search_tsv tsvector,
    embed_text text,
    embedding vector({dim}),
    embed_model text
);
CREATE INDEX IF NOT EXISTS incidents_tsv_idx ON incidents USING gin (search_tsv);
CREATE INDEX IF NOT EXISTS incidents_idents_idx ON incidents USING gin (all_idents);
CREATE INDEX IF NOT EXISTS incidents_repo_created_idx ON incidents (repo, created_at);
CREATE TABLE IF NOT EXISTS repo_packages (repo text PRIMARY KEY, packages text[] NOT NULL);
CREATE TABLE IF NOT EXISTS search_log (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    called_at timestamptz NOT NULL DEFAULT now(),
    query text NOT NULL,
    repo text,
    top_k int NOT NULL,
    found_ids text[] NOT NULL,
    scores real[] NOT NULL,
    duration_ms int NOT NULL,
    error text
);
"""


# In how many documents each word occurs; text search weighs rare words higher.
LEXEME_DF_SQL = """
DROP TABLE IF EXISTS lexeme_df;
CREATE TABLE lexeme_df AS
    SELECT word AS lexeme, ndoc AS df FROM ts_stat('SELECT search_tsv FROM incidents');
ALTER TABLE lexeme_df ADD PRIMARY KEY (lexeme);
ANALYZE lexeme_df;
"""

HNSW_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS incidents_embedding_idx ON incidents "
    "USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)"
)

_UPSERT = """
INSERT INTO incidents (
    doc_id, source, repo, created_at, url, title, summary, description,
    exception_type, exception_message, frames, fix_files, fix_functions, test_files,
    fix_summary, root_cause, fix_explanation, llm_model, same_as, extra,
    trace_idents, fix_idents, code_idents, all_idents, embed_text, search_tsv
) VALUES (
    %(doc_id)s, %(source)s, %(repo)s, %(created_at)s, %(url)s, %(title)s, %(summary)s,
    %(description)s, %(exception_type)s, %(exception_message)s, %(frames)s, %(fix_files)s,
    %(fix_functions)s, %(test_files)s, %(fix_summary)s, %(root_cause)s, %(fix_explanation)s,
    %(llm_model)s, %(same_as)s, %(extra)s, %(trace_idents)s, %(fix_idents)s, %(code_idents)s,
    %(all_idents)s, %(embed_text)s,
    setweight(to_tsvector('english', coalesce(%(title)s, '')), 'A')
    || setweight(to_tsvector('simple', %(idents_text)s), 'A')
    || setweight(to_tsvector('english', %(trace_text)s), 'B')
    || setweight(to_tsvector('english', coalesce(%(summary)s, '')), 'C')
    || setweight(to_tsvector('english', %(description_head)s), 'D')
)
ON CONFLICT (doc_id) DO UPDATE SET
    source = EXCLUDED.source, repo = EXCLUDED.repo, created_at = EXCLUDED.created_at,
    url = EXCLUDED.url, title = EXCLUDED.title, summary = EXCLUDED.summary,
    description = EXCLUDED.description, exception_type = EXCLUDED.exception_type,
    exception_message = EXCLUDED.exception_message, frames = EXCLUDED.frames,
    fix_files = EXCLUDED.fix_files, fix_functions = EXCLUDED.fix_functions,
    test_files = EXCLUDED.test_files, fix_summary = EXCLUDED.fix_summary,
    root_cause = EXCLUDED.root_cause, fix_explanation = EXCLUDED.fix_explanation,
    llm_model = EXCLUDED.llm_model, same_as = EXCLUDED.same_as, extra = EXCLUDED.extra,
    trace_idents = EXCLUDED.trace_idents, fix_idents = EXCLUDED.fix_idents,
    code_idents = EXCLUDED.code_idents, all_idents = EXCLUDED.all_idents,
    search_tsv = EXCLUDED.search_tsv,
    -- keep the vector only while the text it was made from is unchanged
    embedding = CASE WHEN incidents.embed_text = EXCLUDED.embed_text
                     THEN incidents.embedding END,
    embed_model = CASE WHEN incidents.embed_text = EXCLUDED.embed_text
                       THEN incidents.embed_model END,
    embed_text = EXCLUDED.embed_text
"""


def frames_text(frames: list[dict]) -> str:
    return " ".join(f"{f['function']} {f['file']}" for f in frames)


def embed_text(doc: dict) -> str:
    """Problem-side text used for vectors and reranking; the same shape for queries."""
    lines = [doc.get("title") or ""]
    if doc.get("exception_type"):
        lines.append(f"{doc['exception_type']}: {doc.get('exception_message') or ''}".strip())
    if doc.get("frames"):
        lines.append("at " + ", ".join(f"{f['function']} ({f['file']})" for f in doc["frames"]))
    if doc.get("summary"):
        lines.append(doc["summary"])
    return "\n".join(line for line in lines if line)


def strip_nul(value):
    """Postgres text and jsonb cannot hold NUL characters; some bug reports contain them."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, list):
        return [strip_nul(v) for v in value]
    if isinstance(value, dict):
        return {k: strip_nul(v) for k, v in value.items()}
    return value


def doc_row(doc: dict) -> dict:
    doc = strip_nul(doc)
    trace = trace_identifiers(doc.get("exception_type"), doc.get("frames") or [])
    fix = fix_identifiers(doc.get("fix_files") or [], doc.get("fix_functions") or [])
    code = code_identifiers(f"{doc.get('title') or ''}\n{doc.get('description') or ''}")
    all_idents = list(dict.fromkeys(trace + fix + code))
    return {
        **{k: doc.get(k) for k in ("doc_id", "source", "repo", "created_at", "url", "title")},
        **{k: doc.get(k) for k in ("summary", "description", "exception_type")},
        "exception_message": doc.get("exception_message"),
        "frames": json.dumps(doc.get("frames") or []),
        "fix_files": doc.get("fix_files") or [],
        "fix_functions": doc.get("fix_functions") or [],
        "test_files": doc.get("test_files") or [],
        "fix_summary": doc.get("fix_summary"),
        "root_cause": doc.get("root_cause"),
        "fix_explanation": doc.get("fix_explanation"),
        "llm_model": doc.get("llm_model"),
        "same_as": doc.get("same_as") or [],
        "extra": json.dumps(doc.get("extra") or {}),
        "trace_idents": trace,
        "fix_idents": fix,
        "code_idents": code,
        "all_idents": all_idents,
        "idents_text": " ".join(trace + fix),
        "trace_text": " ".join(
            filter(None, [doc.get("exception_type"), doc.get("exception_message")])
        )
        + " "
        + frames_text(doc.get("frames") or []),
        "description_head": (doc.get("description") or "")[:DESCRIPTION_IN_TSV_CHARS],
        "embed_text": embed_text(doc),
    }


def upsert_documents(conn: psycopg.Connection, docs: Iterable[dict], batch: int = 500) -> int:
    count = 0
    rows: list[dict] = []
    with conn.cursor() as cur:
        for doc in docs:
            rows.append(doc_row(doc))
            if len(rows) >= batch:
                cur.executemany(_UPSERT, rows)
                count += len(rows)
                rows = []
        if rows:
            cur.executemany(_UPSERT, rows)
            count += len(rows)
    return count


def log_search(
    conn: psycopg.Connection,
    *,
    query: str,
    repo: str | None,
    top_k: int,
    results: list[dict],
    duration_ms: int,
    error: str | None = None,
) -> None:
    """One row per tool call. The query is scrubbed: users paste real tracebacks."""
    conn.execute(
        "INSERT INTO search_log (query, repo, top_k, found_ids, scores, duration_ms, error) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (
            strip_nul(scrub_pii(query)),
            repo,
            top_k,
            [r["doc_id"] for r in results],
            [r["score"] for r in results],
            duration_ms,
            error,
        ),
    )
