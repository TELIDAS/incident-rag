"""Stage 1: real schema and basic numbers for princeton-nlp/SWE-bench.

Run: uv run python scripts/explore_swebench.py
Writes data/swebench_stats.json.
"""

import json
from collections import Counter, defaultdict
from pathlib import Path

from datasets import load_dataset

from incident_rag.sources.swebench import (
    DATASET_NAME,
    files_in_patch,
    has_traceback,
    parse_created_at,
    parse_test_list,
)


def main() -> None:
    dataset = load_dataset(DATASET_NAME)
    stats: dict = {"dataset": DATASET_NAME, "splits": {}, "repo_windows": {}}
    all_patch_files: set[str] = set()
    all_test_files: set[str] = set()
    repo_dates: dict[str, list] = defaultdict(list)

    for split, data in dataset.items():
        first = data[0]
        schema = {
            name: {
                "hf_type": str(feature),
                "python_type": type(first[name]).__name__,
            }
            for name, feature in data.features.items()
        }
        f2p_raw_types = Counter(type(v).__name__ for v in data["FAIL_TO_PASS"])
        f2p_lists = [parse_test_list(v) for v in data["FAIL_TO_PASS"]]
        dates = [parse_created_at(v) for v in data["created_at"]]

        patch_files: set[str] = set()
        test_files: set[str] = set()
        for patch, test_patch in zip(data["patch"], data["test_patch"], strict=True):
            patch_files |= files_in_patch(patch)
            test_files |= files_in_patch(test_patch)
        all_patch_files |= patch_files
        all_test_files |= test_files

        statements = data["problem_statement"]
        for repo, created in zip(data["repo"], dates, strict=True):
            repo_dates[repo].append(created)

        stats["splits"][split] = {
            "rows": len(data),
            "schema": schema,
            "fail_to_pass_raw_type": dict(f2p_raw_types),
            "fail_to_pass_example": first["FAIL_TO_PASS"][:200],
            "fail_to_pass_empty": sum(1 for v in f2p_lists if not v),
            "created_at_example": first["created_at"],
            "created_at_min": min(dates).isoformat(),
            "created_at_max": max(dates).isoformat(),
            "rows_per_repo": dict(Counter(data["repo"]).most_common()),
            "traceback_strict": sum(has_traceback(s) for s in statements),
            "traceback_loose": sum(has_traceback(s, strict=False) for s in statements),
            "unique_files_patch": len(patch_files),
            "unique_files_test_patch": len(test_files),
            "unique_files_union": len(patch_files | test_files),
        }

    for repo, dates in sorted(repo_dates.items()):
        stats["repo_windows"][repo] = {
            "rows": len(dates),
            "min": min(dates).isoformat(),
            "max": max(dates).isoformat(),
        }
    stats["unique_files_total"] = {
        "patch": len(all_patch_files),
        "test_patch": len(all_test_files),
        "union": len(all_patch_files | all_test_files),
    }

    out = Path("data/swebench_stats.json")
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(stats, indent=1))
    for split, s in stats["splits"].items():
        print(
            f"{split}: rows={s['rows']} repos={len(s['rows_per_repo'])} "
            f"dates={s['created_at_min'][:10]}..{s['created_at_max'][:10]} "
            f"tb_strict={s['traceback_strict']} tb_loose={s['traceback_loose']} "
            f"files patch/test/union={s['unique_files_patch']}/"
            f"{s['unique_files_test_patch']}/{s['unique_files_union']}"
        )
    print("total unique files:", stats["unique_files_total"], "->", out)


if __name__ == "__main__":
    main()
