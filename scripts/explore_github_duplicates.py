"""Stage 1: GitHub duplicate → original issue pairs for every SWE-bench repo except django.

Needs GITHUB_TOKEN (read from .env or the environment; never printed).
Run: uv run python scripts/explore_github_duplicates.py [--repos a/b,c/d]
Writes data/github_duplicates.json; API responses are cached in data/cache/github/.
"""

import argparse
import json
from datetime import UTC, date, datetime
from pathlib import Path

from dotenv import load_dotenv

from incident_rag.sources.github_duplicates import GitHubClient, collect_repo_duplicates

STATS = Path("data/swebench_stats.json")
OUT = Path("data/github_duplicates.json")
SKIP = {"django/django"}


def in_window(value: datetime | None, start: datetime, end: datetime) -> bool:
    return value is not None and start <= value <= end


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repos", default="", help="comma-separated subset (default: all)")
    args = parser.parse_args()

    load_dotenv()
    stats = json.loads(STATS.read_text())
    windows = stats["repo_windows"]
    split_rank = {"test": 0, "dev": 1, "train": 2}
    repo_split = {}
    for split, s in stats["splits"].items():
        for repo in s["rows_per_repo"]:
            repo_split.setdefault(repo, split)
    repos = sorted(
        (r for r in windows if r not in SKIP), key=lambda r: (split_rank[repo_split[r]], r)
    )
    if args.repos:
        repos = [r for r in repos if r in set(args.repos.split(","))]

    results = json.loads(OUT.read_text()) if OUT.exists() else {"repos": {}}
    client = GitHubClient(Path("data/cache/github"))
    try:
        for repo in repos:
            info = client.rest(f"/repos/{repo}")
            if info is None:
                results["repos"][repo] = {"error": "repository not found"}
                continue
            full_name = info["full_name"]
            report = collect_repo_duplicates(
                client, full_name, date(2008, 1, 1), datetime.now(UTC).date()
            )
            start = datetime.fromisoformat(windows[repo]["min"])
            end = datetime.fromisoformat(windows[repo]["max"])
            pairs = [
                {
                    "duplicate": p.duplicate_id,
                    "original": p.original_id,
                    "duplicate_created_at": p.duplicate_created_at.isoformat()
                    if p.duplicate_created_at
                    else None,
                    "original_created_at": p.original_created_at.isoformat()
                    if p.original_created_at
                    else None,
                    "evidence": p.evidence,
                    "confirmed": p.confirmed,
                }
                for p in report.pairs
            ]
            results["repos"][repo] = {
                "full_name": full_name,
                "split": repo_split[repo],
                "swebench_window": [windows[repo]["min"], windows[repo]["max"]],
                "duplicate_labels": report.duplicate_labels,
                "candidates": report.candidates,
                "by_method": report.by_method,
                "pairs_total": len(report.pairs),
                "pairs_confirmed": sum(p.confirmed for p in report.pairs),
                "pairs_duplicate_in_window": sum(
                    in_window(p.duplicate_created_at, start, end) for p in report.pairs
                ),
                "pairs_both_in_window": sum(
                    in_window(p.duplicate_created_at, start, end)
                    and in_window(p.original_created_at, start, end)
                    for p in report.pairs
                ),
                "pairs": pairs,
            }
            OUT.write_text(json.dumps(results, indent=1))
            r = results["repos"][repo]
            print(
                f"{repo}: candidates={r['candidates']} pairs={r['pairs_total']} "
                f"dup_in_window={r['pairs_duplicate_in_window']} "
                f"both_in_window={r['pairs_both_in_window']} calls={client.calls}",
                flush=True,
            )
    finally:
        client.close()


if __name__ == "__main__":
    main()
