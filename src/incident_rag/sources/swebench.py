"""SWE-bench adapter (princeton-nlp/SWE-bench on Hugging Face).

Facts checked in stage 1 (see data/exploration.md):
- splits: dev, test, train; all columns are strings;
- FAIL_TO_PASS / PASS_TO_PASS are JSON-encoded lists inside a string
  (in train they are always "[]");
- created_at is ISO 8601 UTC like "2023-04-16T14:24:42Z" and is the PR creation time.
"""

import json
import re
from collections.abc import Iterator
from datetime import datetime

from incident_rag.sources.base import Incident

DATASET_NAME = "princeton-nlp/SWE-bench"

_DIFF_HEADER = re.compile(r"^diff --git a/(\S+) b/(\S+)$", re.MULTILINE)

# Strict CPython header plus the old Python 1.x/2.x form.
_TRACEBACK_STRICT = re.compile(r"Traceback \((most recent call last|innermost last)\)")
# Looser: a frame line as CPython prints it, even when the header was cut off.
_TRACEBACK_FRAME = re.compile(r'^\s*File "[^"]+", line \d+, in \S+', re.MULTILINE)


def parse_test_list(raw: str | list[str] | None) -> list[str]:
    """Decode FAIL_TO_PASS / PASS_TO_PASS, which arrive as a JSON string."""
    if raw is None or raw == "":
        return []
    if isinstance(raw, list):
        return raw
    value = json.loads(raw)
    if not isinstance(value, list):
        raise ValueError(f"expected a JSON list, got {type(value).__name__}")
    return [str(item) for item in value]


def parse_created_at(raw: str) -> datetime:
    """Parse SWE-bench created_at ("2023-04-16T14:24:42Z") as an aware datetime."""
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


def files_in_patch(patch: str) -> set[str]:
    """Return every path a unified git diff touches (both a/ and b/ sides)."""
    files: set[str] = set()
    for old, new in _DIFF_HEADER.findall(patch or ""):
        files.add(old)
        files.add(new)
    return files


def has_traceback(text: str, *, strict: bool = True) -> bool:
    """True if the text contains a Python traceback.

    strict=True looks for the "Traceback (...)" header only. strict=False also
    accepts a bare frame line ('File "x.py", line 3, in f').
    """
    if _TRACEBACK_STRICT.search(text or ""):
        return True
    return not strict and bool(_TRACEBACK_FRAME.search(text or ""))


def pr_number(instance_id: str) -> int:
    """SWE-bench instance ids end with the PR number: "django__django-11099" -> 11099."""
    return int(instance_id.rsplit("-", 1)[1])


def row_to_incident(row: dict, split: str = "") -> Incident:
    """Map one SWE-bench row to an Incident. The first line of the issue is the title."""
    statement = row["problem_statement"] or ""
    title, _, body = statement.partition("\n")
    test_files = sorted(files_in_patch(row.get("test_patch") or ""))
    return Incident(
        source="swebench",
        incident_id=row["instance_id"],
        repo=row["repo"],
        title=title.strip(),
        body=body.strip(),
        created_at=parse_created_at(row["created_at"]),
        files=tuple(sorted(files_in_patch(row["patch"]))),
        patch=row["patch"] or "",
        url=f"https://github.com/{row['repo']}/pull/{pr_number(row['instance_id'])}",
        extra={
            "split": split,
            "base_commit": row["base_commit"],
            "version": row["version"] or "",
            "fail_to_pass": json.dumps(parse_test_list(row.get("FAIL_TO_PASS"))),
            "test_files": json.dumps(test_files),
        },
    )


class SweBenchSource:
    """Yields SWE-bench instances from the chosen splits."""

    name = "swebench"

    def __init__(self, splits: tuple[str, ...] = ("dev", "test", "train")) -> None:
        self.splits = splits

    def iter_incidents(self) -> Iterator[Incident]:
        from datasets import load_dataset

        dataset = load_dataset(DATASET_NAME)
        for split in self.splits:
            for row in dataset[split]:
                yield row_to_incident(row, split)
