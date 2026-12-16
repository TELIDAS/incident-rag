"""Stage 4: compare text, vector, hybrid and hybrid+rerank search.

Metric 1, duplicates hit@k: the query is a bug later closed as a duplicate; a hit
means the original bug (or its copy in another source) is in the top k.
Metric 2, file overlap@5: the query is a SWE-bench task; a hit means at least one of
the top 5 bugs was fixed in a file that the query's own fix changes.

No look-ahead: queries are bugs created after X = 2021-01-01, and
- as-of:  each query sees only bugs created before it (how the tool is really used);
- strict: every query sees only bugs created before X (a frozen index).
The query itself, its copies in other sources and, for metric 2, other tasks with the
same title (several PRs for one issue) are never returned.

Run: uv run python scripts/evaluate.py [--part tune] [--limit N]
"""

import argparse
import json
import math
import random
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

from incident_rag.db import connect
from incident_rag.identifiers import file_matches
from incident_rag.models import EMBED_MODEL, RERANK_MODEL
from incident_rag.search import MODES, Searcher

DATA = Path("data")
SPLIT_X = "2021-01-01"
SEED = 7
LABELS = {
    "random": "random bugs, same repo",
    "text": "text only",
    "vector": "vector only",
    "hybrid": "hybrid (RRF)",
    "hybrid_rerank": "hybrid + rerank",
}


def title_key(title: str) -> str:
    return "".join(c for c in title.lower() if c.isalnum())


def load_documents() -> dict[str, dict]:
    with (DATA / "documents.jsonl").open() as f:
        return {d["doc_id"]: d for d in map(json.loads, f)}


def duplicate_queries(part: str) -> list[dict]:
    with (DATA / "eval_pairs.jsonl").open() as f:
        pairs = [p for p in map(json.loads, f) if p["part"] == part]
    return [
        {
            "id": p["query_id"],
            "relevant": {p["target_id"], *p["target_aliases"]},
            "target_created_at": p["target_created_at"],
            "groups": [p["source"], "confirmed" if p["confirmed"] else "unconfirmed"],
        }
        for p in pairs
    ]


def file_queries(docs: dict[str, dict], part: str) -> list[dict]:
    """One SWE-bench task per distinct issue title."""
    same_title = defaultdict(set)
    for d in docs.values():
        same_title[(d["repo"], title_key(d["title"]))].add(d["doc_id"])
    queries, seen = [], set()
    for d in docs.values():
        key = (d["repo"], title_key(d["title"]))
        in_part = (d["created_at"] >= SPLIT_X) == (part == "test")
        if d["source"] == "swebench" and d["fix_files"] and in_part and key not in seen:
            seen.add(key)
            queries.append({"id": d["doc_id"], "exclude": same_title[key], "groups": []})
    return queries


def sample(items: list[dict], limit: int | None) -> list[dict]:
    if not limit or limit >= len(items):
        return items
    return random.Random(SEED).sample(items, limit)


def rank_all_modes(searcher: Searcher, doc: dict, before: str, exclude: set[str], k: int) -> dict:
    """Top-k rows per mode; both retrievers run once and are shared by the modes."""
    text_ids, vector_ids = searcher.candidates(doc, doc["repo"], before, exclude)
    found = {}
    for mode in MODES:
        found[mode] = [r for _, r in searcher.rank(doc, text_ids, vector_ids, k, mode)]
    return found


def random_rows(searcher: Searcher, doc: dict, before: str, exclude: set[str], k: int) -> list:
    rows = searcher.conn.execute(
        "SELECT doc_id FROM incidents WHERE repo = %s AND created_at < %s "
        "AND NOT (doc_id = ANY(%s)) ORDER BY md5(doc_id || %s) LIMIT %s",
        (doc["repo"], before, list(exclude), doc["doc_id"], k),
    ).fetchall()
    details = list(searcher._details([r[0] for r in rows]).values())
    searcher._borrow_fixes(details)
    return details


def shares_file(a: list[str], b: list[str]) -> bool:
    return any(file_matches(x, y) for x in a for y in b)


def run(searcher, docs, queries, kind: str, before_fixed: str | None, label: str) -> list[dict]:
    rows = []
    started = time.monotonic()
    for i, q in enumerate(queries, 1):
        doc = docs[q["id"]]
        before = before_fixed or doc["created_at"]
        exclude = {q["id"], *doc["same_as"], *q.get("exclude", ())}
        found = rank_all_modes(searcher, doc, before, exclude, 10)
        found["random"] = random_rows(searcher, doc, before, exclude, 10)
        row = {"id": q["id"], "repo": doc["repo"], "groups": q["groups"], "modes": {}}
        for mode, results in found.items():
            if kind == "duplicates":
                hits = [bool({r["doc_id"], *r["same_as"]} & q["relevant"]) for r in results]
            else:
                hits = [shares_file(r["fix_files"], doc["fix_files"]) for r in results]
            rank = hits.index(True) + 1 if True in hits else None
            row["modes"][mode] = {"first_hit": rank, "ids": [r["doc_id"] for r in results[:5]]}
        rows.append(row)
        if i % 200 == 0 or i == len(queries):
            rate = i / (time.monotonic() - started)
            print(f"{label}: {i}/{len(queries)} ({rate:.1f} queries/s)", flush=True)
    return rows


def hit_rate(rows: list[dict], mode: str, k: int) -> float:
    ranks = [r["modes"][mode]["first_hit"] for r in rows]
    return sum(1 for rank in ranks if rank and rank <= k) / len(ranks)


def margin(p: float, n: int) -> float:
    return 1.96 * math.sqrt(p * (1 - p) / n)


def table(rows: list[dict], metric: str) -> str:
    lines = [f"| search | {metric}@1 | {metric}@5 | {metric}@10 |", "|---|---|---|---|"]
    for mode, name in LABELS.items():
        p1, p5, p10 = (hit_rate(rows, mode, k) for k in (1, 5, 10))
        lines.append(
            f"| {name} | {p1:.1%} | **{p5:.1%}** ±{margin(p5, len(rows)):.1%} | {p10:.1%} |"
        )
    return "\n".join(lines)


def group_table(rows: list[dict]) -> str:
    groups = ["confirmed", "unconfirmed", "github", "trac"]
    lines = ["| group | queries | " + " | ".join(LABELS[m] for m in MODES) + " |"]
    lines.append("|---|---|" + "---|" * len(MODES))
    for group in groups:
        part = [r for r in rows if group in r["groups"]]
        if part:
            cells = " | ".join(f"{hit_rate(part, m, 5):.1%}" for m in MODES)
            lines.append(f"| {group} | {len(part)} | {cells} |")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--part", choices=["tune", "test"], default="test")
    parser.add_argument("--limit", type=int, help="random sample of queries per run")
    parser.add_argument("--file-queries", type=int, default=1000, help="sample for metric 2")
    args = parser.parse_args()

    docs = load_documents()
    searcher = Searcher(connect())
    dup = sample(duplicate_queries(args.part), args.limit)
    files = sample(file_queries(docs, args.part), args.limit or args.file_queries)

    runs = {
        "duplicates, as-of": run(searcher, docs, dup, "duplicates", None, "dup as-of"),
        "files, as-of": run(searcher, docs, files, "files", None, "files as-of"),
    }
    if args.part == "test":
        old = [q for q in dup if q["target_created_at"] < SPLIT_X]
        runs["duplicates, strict"] = run(searcher, docs, old, "duplicates", SPLIT_X, "dup strict")
        runs["files, strict"] = run(searcher, docs, files, "files", SPLIT_X, "files strict")

    report = [
        f"# Evaluation ({args.part} part)",
        "",
        f"Generated {datetime.now(UTC):%Y-%m-%d} by `scripts/evaluate.py`. "
        f"Split date X = {SPLIT_X}. Index: {len(docs)} bugs. "
        f"Embeddings: {EMBED_MODEL}; reranker: {RERANK_MODEL}. ± is a 95% interval.",
    ]
    for name, rows in runs.items():
        metric = "hit" if name.startswith("duplicates") else "overlap"
        report += ["", f"## {name} ({len(rows)} queries)", "", table(rows, metric)]
        if name == "duplicates, as-of":
            report += ["", "hit@5 by group:", "", group_table(rows)]
    suffix = "" if args.part == "test" and not args.limit else f"_{args.part}_{args.limit or 'all'}"
    (DATA / f"evaluation{suffix}.md").write_text("\n".join(report) + "\n")
    (DATA / f"evaluation{suffix}.json").write_text(json.dumps(runs))
    print("\n".join(report))


if __name__ == "__main__":
    main()
