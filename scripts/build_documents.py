"""Stage 2: load every source and build one document per bug.

Inputs: SWE-bench from Hugging Face, plus the duplicate pairs found in stage 1
(data/github_duplicates.json, data/django_trac_duplicates.json). The issues and
tickets in those pairs are fetched read-only (GitHub GraphQL, Trac CSV) and cached.

Outputs (data/, not in git):
- documents.jsonl       one document per bug
- eval_pairs.jsonl      duplicate -> original pairs as document ids, for stage 4
- documents_stats.json  counts shown in the stage 2 report

Run: GITHUB_TOKEN=... uv run python scripts/build_documents.py
"""

import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from dotenv import load_dotenv

from incident_rag.documents import IncidentDocument, build_document, doc_id
from incident_rag.patches import package_names
from incident_rag.sources.django_trac import DjangoTracSource
from incident_rag.sources.github_duplicates import GitHubClient
from incident_rag.sources.github_issues import GitHubIssuesSource
from incident_rag.sources.swebench import SweBenchSource

DATA = Path("data")
SPLIT_X = "2021-01-01"
_TITLE_NOISE = re.compile(r"[^a-z0-9]+")


def title_key(title: str) -> str:
    return _TITLE_NOISE.sub(" ", title.lower()).strip()


def link_same_bug(docs: dict[str, IncidentDocument]) -> Counter:
    """Mark a GitHub issue or Trac ticket and the SWE-bench task for the same bug.

    GitHub: the issue was closed by the PR that is the SWE-bench task.
    GitHub and Trac: the title equals the task's first line (unique in the repo).
    """
    links: Counter = Counter()
    swebench_by_title: dict[tuple[str, str], list[str]] = defaultdict(list)
    for d in docs.values():
        if d.source == "swebench":
            swebench_by_title[(d.repo, title_key(d.title))].append(d.doc_id)

    def link(a: str, b: str, how: str) -> None:
        if b not in docs[a].same_as:
            docs[a].same_as.append(b)
            docs[b].same_as.append(a)
            links[how] += 1

    for d in list(docs.values()):
        if d.source == "github" and d.extra.get("fix_pr"):
            target = doc_id("swebench", d.repo, f"{d.repo.replace('/', '__')}-{d.extra['fix_pr']}")
            if target in docs:
                link(d.doc_id, target, "github_fixing_pr")
        if d.source in ("github", "trac") and len(title_key(d.title)) > 15:
            matches = swebench_by_title.get((d.repo, title_key(d.title)), [])
            if len(matches) == 1:
                link(d.doc_id, matches[0], f"{d.source}_title")
    return links


def main() -> None:
    load_dotenv()
    github_stage1 = json.loads((DATA / "github_duplicates.json").read_text())["repos"]
    trac_stage1 = json.loads((DATA / "django_trac_duplicates.json").read_text())

    print("SWE-bench: loading", flush=True)
    swebench = list(SweBenchSource().iter_incidents())
    patch_files: dict[str, list[str]] = defaultdict(list)
    for inc in swebench:
        patch_files[inc.repo].extend(inc.files)
    packages = {repo: package_names(files) for repo, files in patch_files.items()}

    docs: dict[str, IncidentDocument] = {}
    for inc in swebench:
        d = build_document(inc, packages[inc.repo])
        docs[d.doc_id] = d
    print(f"SWE-bench: {len(swebench)} documents", flush=True)

    wanted: dict[str, tuple[str, list[int]]] = {}
    for repo, info in github_stage1.items():
        numbers = [int(n) for p in info.get("pairs", []) for n in (p["duplicate"], p["original"])]
        if numbers:
            wanted[repo] = (info["full_name"], numbers)
    print(f"GitHub: fetching {sum(len(set(v[1])) for v in wanted.values())} issues", flush=True)
    client = GitHubClient(DATA / "cache" / "github")
    try:
        github = GitHubIssuesSource(client, wanted)
        for i, inc in enumerate(github.iter_incidents(), 1):
            d = build_document(inc, packages.get(inc.repo, set()))
            docs[d.doc_id] = d
            if i % 1000 == 0:
                print(f"GitHub: {i} issues, calls={client.calls}", flush=True)
    finally:
        client.close()
    print(f"GitHub: done, missing={len(github.missing)}, calls={client.calls}", flush=True)

    ticket_ids = [n for p in trac_stage1["pairs"] for n in (p["duplicate_id"], p["original_id"])]
    trac = DjangoTracSource(ticket_ids, DATA / "raw" / "trac" / "tickets")
    print(f"Trac: fetching {len(set(ticket_ids))} tickets", flush=True)
    for inc in trac.iter_incidents():
        d = build_document(inc, packages["django/django"])
        docs[d.doc_id] = d
    print(f"Trac: done, missing={len(trac.missing)}", flush=True)

    links = link_same_bug(docs)

    llm = 0
    root_causes = DATA / "root_causes.jsonl"
    if root_causes.exists():
        for line in root_causes.open():
            r = json.loads(line)
            d = docs.get(r["doc_id"])
            if d and r["root_cause"]:
                d.root_cause, d.fix_explanation, d.llm_model = r["root_cause"], r["fix"], r["model"]
                llm += 1
    print(f"LLM root causes merged: {llm}", flush=True)

    pairs = []
    for repo, info in github_stage1.items():
        for p in info.get("pairs", []):
            pairs.append(
                ("github", repo, p["duplicate"], p["original"], p["confirmed"], p["evidence"])
            )
    for p in trac_stage1["pairs"]:
        pairs.append(
            ("trac", "django/django", p["duplicate_id"], p["original_id"], True, p["method"])
        )
    eval_rows = []
    for source, repo, dup, orig, confirmed, evidence in pairs:
        q, t = doc_id(source, repo, str(dup)), doc_id(source, repo, str(orig))
        qd, td = docs.get(q), docs.get(t)
        usable = bool(qd and td and td.created_at < qd.created_at)
        eval_rows.append(
            {
                "source": source,
                "repo": repo,
                "query_id": q,
                "target_id": t,
                "target_aliases": td.same_as if td else [],
                "query_created_at": qd.created_at if qd else None,
                "target_created_at": td.created_at if td else None,
                "confirmed": confirmed,
                "evidence": evidence,
                "usable": usable,
                "part": None if not usable else ("test" if qd.created_at >= SPLIT_X else "tune"),
            }
        )

    with (DATA / "documents.jsonl").open("w") as f:
        for d in docs.values():
            f.write(json.dumps(d.to_dict(), ensure_ascii=False) + "\n")
    with (DATA / "eval_pairs.jsonl").open("w") as f:
        for row in eval_rows:
            f.write(json.dumps(row) + "\n")

    stats = collect_stats(docs, eval_rows, links, packages)
    stats["missing"] = {"github": github.missing[:50], "trac": trac.missing[:50]}
    stats["missing_counts"] = {"github": len(github.missing), "trac": len(trac.missing)}
    (DATA / "documents_stats.json").write_text(json.dumps(stats, indent=1))
    print(json.dumps({k: v for k, v in stats.items() if k != "missing"}, indent=1))


def collect_stats(
    docs: dict[str, IncidentDocument], eval_rows: list[dict], links: Counter, packages: dict
) -> dict:
    by_source: dict[str, Counter] = defaultdict(Counter)
    exception_types: Counter = Counter()
    pii: Counter = Counter()
    for d in docs.values():
        s = by_source[d.source]
        s["documents"] += 1
        s["with_traceback"] += d.has_traceback
        s["with_exception_type"] += d.exception_type is not None
        s["exception_from_traceback"] += d.exception_from == "traceback"
        s["with_project_frames"] += bool(d.frames)
        s["with_fix_files"] += bool(d.fix_files)
        s["with_fix_functions"] += bool(d.fix_functions)
        s["with_same_as"] += bool(d.same_as)
        s["with_llm_root_cause"] += d.root_cause is not None
        if d.exception_type:
            exception_types[d.exception_type.rsplit(".", 1)[-1]] += 1
        text = d.title + d.description
        for marker in ("<email>", "<user>", "<token>", "<secret>"):
            pii[marker] += text.count(marker)
    pair_stats: dict[str, Counter] = defaultdict(Counter)
    for row in eval_rows:
        s = pair_stats[row["source"]]
        s["pairs"] += 1
        s["both_documents"] += bool(row["query_created_at"] and row["target_created_at"])
        s["usable"] += row["usable"]
        s[f"usable_{row['part']}"] += row["usable"]
        s["usable_test_confirmed"] += row["part"] == "test" and row["confirmed"]
        s["target_has_swebench_twin"] += row["usable"] and any(
            a.startswith("swebench:") for a in row["target_aliases"]
        )
    return {
        "documents_by_source": {k: dict(v) for k, v in by_source.items()},
        "documents_total": len(docs),
        "pairs_by_source": {k: dict(v) for k, v in pair_stats.items()},
        "same_bug_links": dict(links),
        "top_exception_types": exception_types.most_common(15),
        "pii_replacements": dict(pii),
        "packages": {repo: sorted(p) for repo, p in sorted(packages.items())},
    }


if __name__ == "__main__":
    main()
