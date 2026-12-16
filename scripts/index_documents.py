"""Stage 3: load data/documents.jsonl into Postgres and embed every document.

Resumable: rows are upserted by doc_id, and only rows without a vector (or whose
embedded text changed) are embedded again. The HNSW index is built at the end.

Run: make db-up && uv run python scripts/index_documents.py
"""

import argparse
import json
import time
from pathlib import Path

from incident_rag.db import HNSW_INDEX_SQL, LEXEME_DF_SQL, connect, schema_sql, upsert_documents
from incident_rag.models import EMBED_DIM, EMBED_MODEL, Embedder

DOCS = Path("data/documents.jsonl")
STATS = Path("data/documents_stats.json")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch", type=int, default=128)
    args = parser.parse_args()

    conn = connect()
    conn.execute(schema_sql(EMBED_DIM))

    packages = json.loads(STATS.read_text())["packages"]
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO repo_packages VALUES (%s, %s) "
            "ON CONFLICT (repo) DO UPDATE SET packages = EXCLUDED.packages",
            list(packages.items()),
        )

    started = time.monotonic()
    with DOCS.open() as f:
        n = upsert_documents(conn, (json.loads(line) for line in f))
    print(f"upserted {n} documents in {time.monotonic() - started:.0f}s", flush=True)

    todo = conn.execute(
        "SELECT doc_id, embed_text FROM incidents WHERE embedding IS NULL ORDER BY doc_id"
    ).fetchall()
    print(f"to embed: {len(todo)} with {EMBED_MODEL}", flush=True)
    embedder = Embedder()
    started = time.monotonic()
    for i in range(0, len(todo), args.batch):
        chunk = todo[i : i + args.batch]
        vectors = embedder.encode([text for _, text in chunk])
        with conn.cursor() as cur:
            cur.executemany(
                "UPDATE incidents SET embedding = %s, embed_model = %s WHERE doc_id = %s",
                [(v, EMBED_MODEL, doc_id) for (doc_id, _), v in zip(chunk, vectors, strict=True)],
            )
        done = i + len(chunk)
        if done % (args.batch * 20) == 0 or done == len(todo):
            rate = done / (time.monotonic() - started)
            print(f"embedded {done}/{len(todo)} ({rate:.0f} docs/s)", flush=True)

    started = time.monotonic()
    conn.execute(HNSW_INDEX_SQL)
    conn.execute(LEXEME_DF_SQL)
    conn.execute("ANALYZE incidents")
    print(f"HNSW index and word statistics ready in {time.monotonic() - started:.0f}s", flush=True)
    row = conn.execute(
        "SELECT count(*), count(embedding), pg_size_pretty(pg_total_relation_size('incidents')) "
        "FROM incidents"
    ).fetchone()
    print(f"rows={row[0]} with_vectors={row[1]} table_size={row[2]}")


if __name__ == "__main__":
    main()
