"""Hybrid search for similar incidents: text + vector + cross-encoder reranker, fused by RRF.

Modes (compared in stage 4): "text", "vector", "hybrid", "hybrid_rerank".

Every result says why it was found: same exception, matching frames, a crash
inside a function the earlier fix changed, shared code names, and the rank each
retriever gave it.
"""

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

import psycopg
from psycopg.rows import dict_row

from incident_rag.db import embed_text
from incident_rag.documents import build_document
from incident_rag.identifiers import (
    code_identifiers,
    file_matches,
    last_part,
    trace_identifiers,
)
from incident_rag.models import Embedder, Reranker
from incident_rag.sources.base import Incident

MODES = ("text", "vector", "hybrid", "hybrid_rerank")
CANDIDATES = 50  # per retriever
RERANK_TOP = 30
RRF_K = 5  # chosen on tuning pairs; small k trusts the first places more
MAX_QUERY_TERMS = 60
_FIX_FIELDS = ("fix_files", "fix_functions", "fix_summary", "root_cause", "fix_explanation")
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]{2,}")

# BM25-like: each query word scores by its own rank times its rarity (idf), because
# ts_rank alone lets common words ("error", "file") outweigh the ones that matter.
# {0.3,0.5,0.6,1.0} are the weights of D, C, B, A; the 1 damps long documents.
# The numbers were chosen on pairs from before the evaluation split date.
_TEXT_SQL = """
WITH terms AS (
    SELECT quote_literal(lexeme)::tsquery AS term,
           ln(1 + (SELECT count(*) FROM incidents)::float / df) AS idf
    FROM lexeme_df
    WHERE lexeme = ANY(tsvector_to_array(to_tsvector('english', %(words)s)))
), hits AS (
    SELECT i.doc_id, sum(t.idf * ts_rank('{0.3, 0.5, 0.6, 1.0}', i.search_tsv, t.term, 1)) AS score
    FROM terms t JOIN incidents i ON i.search_tsv @@ t.term
    WHERE (%(repo)s::text IS NULL OR i.repo = %(repo)s)
      AND (%(before)s::timestamptz IS NULL OR i.created_at < %(before)s)
      AND NOT (i.doc_id = ANY(%(exclude)s))
    GROUP BY i.doc_id
)
SELECT doc_id,
       score
       + 0.3 * (SELECT count(*) FROM unnest(trace_idents || fix_idents) n
                WHERE n = ANY(%(trace)s))
       + 0.05 * (SELECT count(*) FROM unnest(all_idents) n WHERE n = ANY(%(code)s)) AS score
FROM hits JOIN incidents USING (doc_id)
ORDER BY score DESC, doc_id
LIMIT %(n)s
"""

_VECTOR_SQL = """
SELECT doc_id, embedding <=> %(vec)s AS distance
FROM incidents
WHERE embedding IS NOT NULL
  AND (%(repo)s::text IS NULL OR repo = %(repo)s)
  AND (%(before)s::timestamptz IS NULL OR created_at < %(before)s)
  AND NOT (doc_id = ANY(%(exclude)s))
ORDER BY embedding <=> %(vec)s
LIMIT %(n)s
"""

_DETAILS_SQL = """
SELECT doc_id, source, repo, created_at, url, title, exception_type, frames,
       fix_files, fix_functions, fix_summary, root_cause, fix_explanation,
       code_idents, trace_idents, fix_idents, embed_text, same_as
FROM incidents WHERE doc_id = ANY(%(ids)s)
"""


@dataclass
class SearchResult:
    doc_id: str
    source: str
    repo: str
    created_at: str
    url: str
    title: str
    score: float
    root_cause: str | None
    fix_explanation: str | None
    fix_summary: str | None
    fix_files: list[str]
    same_as: list[str]
    reasons: dict = field(default_factory=dict)


def query_document(text: str, repo: str | None, packages: set[str]) -> dict:
    """Parse free text (traceback + description) the same way bugs were parsed."""
    title, _, body = (text or "").strip().partition("\n")
    if title.startswith("Traceback ("):  # a bare traceback: its last line says the most
        title, body = text.strip().rsplit("\n", 1)[-1].strip(), text
    incident = Incident(
        source="query",
        incident_id="query",
        repo=repo or "",
        title=title,
        body=body,
        created_at=datetime.now(UTC),
    )
    return build_document(incident, packages).to_dict()


def query_words(doc: dict) -> str:
    """Distinct words of the query, title and exception first."""
    parts = [
        doc.get("title") or "",
        doc.get("exception_type") or "",
        doc.get("exception_message") or "",
        " ".join(f"{f['function']} {f['file']}" for f in doc.get("frames") or []),
        doc.get("summary") or "",
        (doc.get("description") or "")[:1500],
    ]
    words: dict[str, None] = {}
    for part in parts:
        for word in _WORD.findall(part.replace("_", " ")):
            words[word.lower()] = None
            if len(words) >= MAX_QUERY_TERMS:
                return " ".join(words)
    return " ".join(words)


def rrf(rankings: list[list[str]], k: int = RRF_K) -> list[tuple[str, float]]:
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, doc_id in enumerate(ranking, 1):
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda item: -item[1])


def collapse_same_bug(ranked: list[tuple[float, dict]]) -> list[tuple[float, dict]]:
    """Keep only the best-ranked copy of a bug known from several sources (same_as)."""
    kept: list[tuple[float, dict]] = []
    seen: set[str] = set()
    for score, row in ranked:
        if row["doc_id"] not in seen:
            kept.append((score, row))
            seen.update([row["doc_id"], *row["same_as"]])
    return kept


def explain(query: dict, row: dict) -> dict:
    """Why this incident matches: shared exception, frames, fixed functions, names."""
    reasons: dict = {}
    q_exc, d_exc = query.get("exception_type"), row.get("exception_type")
    if q_exc and d_exc and last_part(q_exc) == last_part(d_exc):
        reasons["same_exception"] = last_part(d_exc)
    q_frames = query.get("frames") or []
    d_frames = row.get("frames") or []
    matched = [
        f"{q['file']}:{q['function']}"
        for q in q_frames
        if any(
            q["function"] == d["function"] and file_matches(q["file"], d["file"]) for d in d_frames
        )
    ]
    if matched:
        reasons["matching_frames"] = matched
    fixed = {f.split("::", 1)[1] for f in row.get("fix_functions") or []}
    in_fixed = [
        f"{q['file']}:{q['function']}"
        for q in q_frames
        if last_part(q["function"]) in fixed
        and any(file_matches(q["file"], path) for path in row.get("fix_files") or [])
    ]
    if in_fixed:
        reasons["crash_in_code_this_fix_changed"] = in_fixed
    q_names = set(code_identifiers(f"{query.get('title')}\n{query.get('description')}"))
    q_names |= set(trace_identifiers(q_exc, q_frames))
    d_names = set(row.get("code_idents") or []) | set(row.get("trace_idents") or [])
    d_names |= set(row.get("fix_idents") or [])
    shared = sorted(q_names & d_names, key=lambda n: (-len(n), n))[:8]
    if shared:
        reasons["shared_names"] = shared
    return reasons


class Searcher:
    def __init__(
        self,
        conn: psycopg.Connection,
        embedder: Embedder | None = None,
        reranker: Reranker | None = None,
    ) -> None:
        self.conn = conn
        self.embedder = embedder or Embedder()
        self.reranker = reranker or Reranker()
        conn.execute("SET hnsw.iterative_scan = relaxed_order")
        conn.execute("SET hnsw.ef_search = 100")
        rows = conn.execute("SELECT repo, packages FROM repo_packages").fetchall()
        self.packages = {repo: set(p) for repo, p in rows}

    def packages_for(self, repo: str | None) -> set[str]:
        if repo:
            return self.packages.get(repo, set())
        return set().union(*self.packages.values()) if self.packages else set()

    def search_text(self, text: str, repo: str | None = None, **kwargs) -> list[SearchResult]:
        doc = query_document(text, repo, self.packages_for(repo))
        return self.search(doc, repo=repo, **kwargs)

    def text_ranking(self, doc: dict, filters: dict, n: int = CANDIDATES) -> list[str]:
        trace = trace_identifiers(doc.get("exception_type"), doc.get("frames") or [])
        code = code_identifiers(f"{doc.get('title') or ''}\n{doc.get('description') or ''}")
        params = {
            **filters,
            "words": query_words(doc),
            "trace": trace,
            "code": code,
            "n": n,
        }
        return [r[0] for r in self.conn.execute(_TEXT_SQL, params).fetchall()]

    def vector_ranking(self, doc: dict, filters: dict, n: int = CANDIDATES) -> list[str]:
        vec = self.embedder.encode([embed_text(doc)])[0]
        rows = self.conn.execute(_VECTOR_SQL, {**filters, "vec": vec, "n": n}).fetchall()
        return [r[0] for r in sorted(rows, key=lambda r: r[1])]

    def candidates(
        self,
        doc: dict,
        repo: str | None = None,
        before: datetime | str | None = None,
        exclude: set[str] | None = None,
        mode: str = "hybrid",
    ) -> tuple[list[str], list[str]]:
        """Text and vector rankings (empty when the mode does not use one)."""
        filters = {"repo": repo, "before": before, "exclude": list(exclude or [])}
        text_ids = self.text_ranking(doc, filters) if mode != "vector" else []
        vector_ids = self.vector_ranking(doc, filters) if mode != "text" else []
        return text_ids, vector_ids

    def rank(
        self, doc: dict, text_ids: list[str], vector_ids: list[str], top_k: int, mode: str
    ) -> list[tuple[float, dict]]:
        """Fuse, optionally rerank, and keep one entry per bug: [(score, row), ...]."""
        # One ranking fused alone keeps its own order, so every mode goes through RRF.
        rankings = {"text": [text_ids], "vector": [vector_ids]}.get(mode, [text_ids, vector_ids])
        pool = rrf(rankings)[:RERANK_TOP]
        rows = self._details([d for d, _ in pool])
        if mode == "hybrid_rerank" and pool:
            ids = [d for d, _ in pool]
            scores = self.reranker.score(embed_text(doc), [rows[d]["embed_text"] for d in ids])
            by_score = sorted(zip(scores, ids, strict=True), key=lambda x: -x[0])
            for place, (score, d) in enumerate(by_score, 1):
                rows[d]["rerank_rank"], rows[d]["rerank_score"] = place, score
            # The reranker votes as a third ranking: better than letting it decide alone.
            fused = rrf([text_ids, vector_ids, [d for _, d in by_score]])
            pool = [(d, score) for d, score in fused if d in rows]
        kept = collapse_same_bug([(score, rows[d]) for d, score in pool])[:top_k]
        self._borrow_fixes([row for _, row in kept])
        return kept

    def search(
        self,
        doc: dict,
        repo: str | None = None,
        before: datetime | str | None = None,
        exclude: set[str] | None = None,
        top_k: int = 5,
        mode: str = "hybrid_rerank",
    ) -> list[SearchResult]:
        """Top-k incidents for a parsed query document.

        before: only incidents created earlier (time-split evaluation).
        exclude: ids never to return (the query itself and its twins).
        """
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        text_ids, vector_ids = self.candidates(doc, repo, before, exclude, mode)
        results = []
        for score, row in self.rank(doc, text_ids, vector_ids, top_k, mode):
            reasons = explain(doc, row)
            reasons["found_by"] = {
                name: ids.index(row["doc_id"]) + 1
                for name, ids in (("text", text_ids), ("vector", vector_ids))
                if row["doc_id"] in ids
            }
            if "rerank_rank" in row:
                reasons["found_by"]["rerank"] = row["rerank_rank"]
                reasons["rerank_score"] = round(row["rerank_score"], 3)
            results.append(
                SearchResult(
                    doc_id=row["doc_id"],
                    source=row["source"],
                    repo=row["repo"],
                    created_at=row["created_at"].isoformat(),
                    url=row["url"],
                    title=row["title"],
                    score=round(score, 4),
                    root_cause=row["root_cause"],
                    fix_explanation=row["fix_explanation"],
                    fix_summary=row["fix_summary"],
                    fix_files=row["fix_files"],
                    same_as=row["same_as"],
                    reasons=reasons,
                )
            )
        return results

    def _borrow_fixes(self, rows: list[dict]) -> None:
        """An issue without a known fix takes it from the same bug in another source."""
        twins = self._details([t for r in rows if not r["fix_files"] for t in r["same_as"]])
        for row in rows:
            twin = next((twins[t] for t in row["same_as"] if t in twins), None)
            if not row["fix_files"] and twin:
                for key in _FIX_FIELDS:
                    row[key] = twin[key]

    def _details(self, ids: list[str]) -> dict[str, dict]:
        if not ids:
            return {}
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(_DETAILS_SQL, {"ids": ids})
            return {r["doc_id"]: r for r in cur.fetchall()}
