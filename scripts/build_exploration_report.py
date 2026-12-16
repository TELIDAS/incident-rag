"""Stage 1: merge exploration outputs into data/exploration.md and propose a split date X.

Inputs: data/swebench_stats.json, data/github_duplicates.json, data/django_trac_duplicates.json.
Run: uv run python scripts/build_exploration_report.py

Split rule. The index holds bugs created before X. A query is a duplicate created on or
after X whose original was created before X, so the right answer is in the index.
"""

import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from datasets import load_dataset

from incident_rag.sources.swebench import DATASET_NAME, parse_created_at

DATA = Path("data")
RECOMMENDED_X = "2021-01-01"
CANDIDATE_X = ["2020-01-01", "2021-01-01", "2021-07-01", "2022-01-01", "2022-07-01", "2023-01-01"]


def dt(raw: str | None) -> datetime | None:
    return datetime.fromisoformat(raw) if raw else None


def load_pairs() -> tuple[list[dict], dict, dict]:
    github = json.loads((DATA / "github_duplicates.json").read_text())
    django = json.loads((DATA / "django_trac_duplicates.json").read_text())
    pairs = []
    for repo, info in github["repos"].items():
        for p in info.get("pairs", []):
            pairs.append(
                {
                    "repo": repo,
                    "orig_id": str(p["original"]),
                    "dup_at": dt(p["duplicate_created_at"]),
                    "orig_at": dt(p["original_created_at"]),
                    "confirmed": p["confirmed"],
                }
            )
    for p in django["pairs"]:
        pairs.append(
            {
                "repo": "django/django",
                "orig_id": str(p["original_id"]),
                "dup_at": dt(p["duplicate_created_at"]),
                "orig_at": dt(p.get("original_created_at")),
                "confirmed": p["method"] == "phrase",
            }
        )
    return pairs, github, django


def split_table(swebench_dates: list[datetime], pairs: list[dict], swe_max: datetime) -> list:
    rows = []
    for raw in CANDIDATE_X:
        x = datetime.fromisoformat(raw).replace(tzinfo=UTC)
        indexed = sum(d < x for d in swebench_dates)
        valid = [
            p for p in pairs if p["dup_at"] and p["orig_at"] and p["orig_at"] < x <= p["dup_at"]
        ]
        in_window = [p for p in valid if p["dup_at"] <= swe_max]
        rows.append(
            {
                "x": raw,
                "swebench_before_x": indexed,
                "swebench_after_x": len(swebench_dates) - indexed,
                "originals_before_x": len({(p["repo"], p["orig_id"]) for p in valid}),
                "queries_after_x": len(valid),
                "queries_after_x_until_swe_max": len(in_window),
            }
        )
    return rows


def asof_table(pairs: list[dict], swe_max: datetime) -> list:
    """As-of split: each query searches only bugs created before the query itself.

    X then only separates tuning queries (before X) from test queries (on/after X).
    """
    valid = [p for p in pairs if p["dup_at"] and p["orig_at"] and p["orig_at"] < p["dup_at"]]
    rows = []
    for raw in CANDIDATE_X:
        x = datetime.fromisoformat(raw).replace(tzinfo=UTC)
        test = [p for p in valid if p["dup_at"] >= x]
        rows.append(
            {
                "x": raw,
                "tune_before_x": len(valid) - len(test),
                "test_after_x": len(test),
                "test_confirmed": sum(p["confirmed"] for p in test),
                "test_until_swe_max": sum(p["dup_at"] <= swe_max for p in test),
            }
        )
    return rows


def main() -> None:
    swe = json.loads((DATA / "swebench_stats.json").read_text())
    dataset = load_dataset(DATASET_NAME)
    swebench_dates = [
        parse_created_at(v) for split in dataset.values() for v in split["created_at"]
    ]
    swe_max = max(swebench_dates)
    pairs, github, django = load_pairs()
    table = split_table(swebench_dates, pairs, swe_max)
    asof = asof_table(pairs, swe_max)
    (DATA / "split_candidates.json").write_text(
        json.dumps({"strict": table, "asof": asof}, indent=1)
    )

    lines = ["# Stage 1: data exploration", ""]
    lines += [f"Generated {datetime.now(UTC).date().isoformat()}.", "", "## SWE-bench", ""]
    lines += [
        "| split | rows | repos | created_at range | traceback strict / loose "
        "| unique files patch / test_patch / union |",
        "|---|---|---|---|---|---|",
    ]
    for split, s in swe["splits"].items():
        lines.append(
            f"| {split} | {s['rows']} | {len(s['rows_per_repo'])} "
            f"| {s['created_at_min'][:10]} … {s['created_at_max'][:10]} "
            f"| {s['traceback_strict']} / {s['traceback_loose']} "
            f"| {s['unique_files_patch']} / {s['unique_files_test_patch']} "
            f"/ {s['unique_files_union']} |"
        )
    total = swe["unique_files_total"]
    first = next(iter(swe["splits"].values()))
    lines += [
        "",
        f"Unique files across all splits: patch {total['patch']}, "
        f"test_patch {total['test_patch']}, union {total['union']}.",
        "",
        "Schema (identical in every split; all columns are `string`):",
        "",
        "| field | HF type | Python type |",
        "|---|---|---|",
    ]
    for name, t in first["schema"].items():
        lines.append(f"| {name} | {t['hf_type']} | {t['python_type']} |")
    lines += [
        "",
        "Format notes:",
        "",
        "- `FAIL_TO_PASS` / `PASS_TO_PASS` are JSON lists encoded as strings, "
        "e.g. `" + swe["splits"]["test"]["fail_to_pass_example"][:80] + "…`.",
        "- `created_at` is ISO 8601 UTC with `Z`, e.g. "
        f"`{swe['splits']['test']['created_at_example']}`; it is the PR creation time.",
        "- train: `test_patch`, `FAIL_TO_PASS` and `version` are empty in all rows.",
        "- Traceback strict = `Traceback (most recent call last)` or "
        "`Traceback (innermost last)`; loose also counts a bare "
        '`File "…", line N, in …` frame.',
        "",
        "### Rows per repo",
        "",
        "| repo | split | rows | created_at window |",
        "|---|---|---|---|",
    ]
    repo_split = {}
    for split, s in swe["splits"].items():
        for repo in s["rows_per_repo"]:
            repo_split.setdefault(repo, split)
    for repo, w in sorted(swe["repo_windows"].items(), key=lambda kv: -kv[1]["rows"]):
        lines.append(
            f"| {repo} | {repo_split[repo]} | {w['rows']} | {w['min'][:10]} … {w['max'][:10]} |"
        )

    lines += [
        "",
        "## GitHub duplicate pairs (all SWE-bench repos except django)",
        "",
        'Method: candidates from three searches per repo (`in:comments "duplicate of"`, '
        "duplicate-like labels, `reason:duplicate`), then GraphQL for comments and "
        "MarkedAsDuplicateEvent. Same-repo pairs only, one original per duplicate. "
        "Window = SWE-bench created_at range of that repo. Confirmed = closed as duplicate, "
        "duplicate label, or a marked-as-duplicate event (not only a comment).",
        "",
        "| repo | candidates | pairs | confirmed | dup in window | both in window "
        "| event / event_on_original / comment | unresolved |",
        "|---|---|---|---|---|---|---|---|",
    ]
    totals = Counter()
    for repo, r in sorted(github["repos"].items(), key=lambda kv: -kv[1].get("pairs_total", 0)):
        if "error" in r:
            lines.append(f"| {repo} | error: {r['error']} | | | | | | |")
            continue
        m = r["by_method"]
        lines.append(
            f"| {repo} | {r['candidates']} | {r['pairs_total']} | {r['pairs_confirmed']} "
            f"| {r['pairs_duplicate_in_window']} | {r['pairs_both_in_window']} "
            f"| {m.get('event', 0)} / {m.get('event_on_original', 0)} / {m.get('comment', 0)} "
            f"| {m.get('unresolved', 0)} |"
        )
        for key in ("candidates", "pairs_total", "pairs_confirmed", "pairs_duplicate_in_window"):
            totals[key] += r[key]
        totals["both"] += r["pairs_both_in_window"]
    lines.append(
        f"| **total** | {totals['candidates']} | {totals['pairs_total']} "
        f"| {totals['pairs_confirmed']} "
        f"| {totals['pairs_duplicate_in_window']} | {totals['both']} | | |"
    )

    dj_window = swe["repo_windows"]["django/django"]
    w_start, w_end = dt(dj_window["min"]), dt(dj_window["max"])
    dj_pairs = django["pairs"]
    dj_in = [p for p in dj_pairs if w_start <= dt(p["duplicate_created_at"]) <= w_end]
    dj_both = [
        p for p in dj_in if p.get("original_created_at") and dt(p["original_created_at"]) >= w_start
    ]
    methods = Counter(p["method"] for p in dj_pairs)
    types = Counter(p["type"] for p in dj_pairs)
    lines += [
        "",
        "## Django (Trac, code.djangoproject.com)",
        "",
        "Feasible: the CSV query export lists tickets with `resolution=duplicate`; each "
        "ticket's RSS feed carries the closing comment with the original ticket number.",
        "",
        f"- Tickets closed as duplicate: {django['duplicate_tickets']}",
        f"- Pairs with an original found: {len(dj_pairs)} (unresolved {len(django['unresolved'])})",
        f"- How found: {dict(methods)} (phrase = closing comment says 'duplicate of #N'; "
        "ref = closing comment names exactly one other ticket; other_comment = an earlier "
        "comment says 'duplicate of #N')",
        f"- Original ticket is newer than the duplicate: "
        f"{sum(p['original_id'] > p['duplicate_id'] for p in dj_pairs)} "
        "(Trac often keeps the ticket with the better patch open)",
        f"- Duplicate inside SWE-bench django window ({dj_window['min'][:10]} … "
        f"{dj_window['max'][:10]}): {len(dj_in)}; original also in window: {len(dj_both)}",
        f"- Ticket types: {dict(types.most_common(6))}",
        "",
        "## Proposed time split",
        "",
        "### Variant A: one fixed index",
        "",
        "Index = bugs created before X. Query = duplicate created on/after X whose original "
        "is before X (GitHub + Django pairs). Last column limits queries to the SWE-bench "
        f"time range (≤ {swe_max.date()}).",
        "",
        "| X | SWE-bench before X | SWE-bench after X | originals before X | queries after X "
        "| queries after X, ≤ SWE-bench max |",
        "|---|---|---|---|---|---|",
    ]
    for row in table:
        lines.append(
            f"| {row['x']} | {row['swebench_before_x']} | {row['swebench_after_x']} "
            f"| {row['originals_before_x']} | {row['queries_after_x']} "
            f"| {row['queries_after_x_until_swe_max']} |"
        )
    valid_total = asof[0]["tune_before_x"] + asof[0]["test_after_x"]
    lines += [
        "",
        "Few queries: a duplicate usually follows its original within weeks, so few pairs "
        "straddle a single date.",
        "",
        "### Variant B: as-of index (recommended)",
        "",
        "Each query searches only bugs created before that query (`WHERE created_at < "
        "query.created_at`). Every pair whose original predates the duplicate is usable "
        f"({valid_total} pairs). X splits them: before X for tuning, on/after X for the "
        "final test. Confirmed = tracker marks it a duplicate (GitHub) or the closing comment "
        "says 'duplicate of #N' (Django).",
        "",
        "| X | tuning queries (before X) | test queries (after X) | of them confirmed "
        "| test, ≤ SWE-bench max |",
        "|---|---|---|---|---|",
    ]
    for row in asof:
        lines.append(
            f"| {row['x']} | {row['tune_before_x']} | {row['test_after_x']} "
            f"| {row['test_confirmed']} | {row['test_until_swe_max']} |"
        )
    rec = next(r for r in asof if r["x"] == RECOMMENDED_X)
    strict = next(r for r in table if r["x"] == RECOMMENDED_X)
    lines += [
        "",
        f"**Proposal: X = {RECOMMENDED_X}, variant B.** SWE-bench before X: "
        f"{strict['swebench_before_x']} of {len(swebench_dates)}. Test queries: "
        f"{rec['test_after_x']} ({rec['test_confirmed']} confirmed); tuning queries: "
        f"{rec['tune_before_x']}. Later X shrinks the confirmed test set below ~1500; "
        "earlier X leaves too little history to tune on.",
        "",
        "## Caveats for the next stages",
        "",
        "- Originals are GitHub issues / Trac tickets, mostly not SWE-bench rows. Their "
        "texts must be fetched and indexed next to SWE-bench, or the answer is missing.",
        "- SWE-bench `created_at` is the PR date, not the issue date.",
        "- GitHub pairs found only by a comment are unconfirmed; use `confirmed` for the "
        "headline metric and report the rest separately.",
        "- ytdl-org/youtube-dl alone gives ~16% of GitHub pairs; report metrics per repo too.",
    ]
    (DATA / "exploration.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines[-len(asof) - 14 :]))
    print(
        f"github pairs={totals['pairs_total']} in_window={totals['pairs_duplicate_in_window']}; "
        f"django pairs={len(dj_pairs)} in_window={len(dj_in)}"
    )


if __name__ == "__main__":
    main()
