"""Prompt and answer parsing for root-cause text written by a local LLM.

The model gets the (scrubbed) bug report and the code part of the fix patch and
answers in two labelled lines. Both the exact input and the answer are kept,
so every generated sentence can be checked against its source.
"""

import re

from incident_rag.scrub import scrub_pii

REPORT_MAX_CHARS = 2000
PATCH_MAX_CHARS = 3000

SYSTEM = (
    "You are a senior software engineer. You read a bug report and the patch that fixed it, "
    "and explain the bug for a colleague. Be specific: name the functions, conditions or "
    "values involved. Use only what the report and the patch show; do not guess. "
    "Plain English, no markdown, no lists."
)

_ANSWER_FORMAT = (
    "Answer in exactly this format:\nRoot cause: <one or two sentences>\nFix: <one sentence>"
)
_DIFF_FILE = re.compile(r"^diff --git a/\S+ b/(\S+)$", re.MULTILINE)
_TEST_PATH = re.compile(r"(^|/)(tests?|testing)/|(^|/)test_[^/]*$|_tests?\.py$")
_ROOT = re.compile(r"root cause\s*:\s*(.+?)(?=\n\s*fix\s*:|\Z)", re.IGNORECASE | re.DOTALL)
_FIX = re.compile(r"\bfix\s*:\s*(.+)", re.IGNORECASE | re.DOTALL)
_SPACES = re.compile(r"\s+")


def code_part_of_patch(patch: str, limit: int = PATCH_MAX_CHARS) -> str:
    """The patch without test files, cut to `limit` characters."""
    starts = [m.start() for m in _DIFF_FILE.finditer(patch or "")] + [len(patch or "")]
    parts = []
    for a, b in zip(starts, starts[1:], strict=False):
        chunk = patch[a:b]
        path = _DIFF_FILE.match(chunk).group(1)
        if not _TEST_PATH.search(path):
            parts.append(chunk)
    text = "".join(parts)
    return text if len(text) <= limit else text[:limit] + "\n[... patch truncated]"


def build_input(repo: str, title: str, body: str, patch: str) -> str:
    """The user message: repo, scrubbed report excerpt and the code part of the patch."""
    report = scrub_pii(f"{title}\n{body}").strip()
    if len(report) > REPORT_MAX_CHARS:
        report = report[:REPORT_MAX_CHARS] + "\n[... report truncated]"
    return (
        f"Repository: {repo}\n\nBug report:\n{report}\n\n"
        f"Patch that fixed it (tests omitted):\n{code_part_of_patch(patch)}\n\n{_ANSWER_FORMAT}"
    )


def parse_answer(text: str) -> tuple[str, str] | None:
    """(root cause, fix) from the model answer, or None when the format is broken."""
    root = _ROOT.search(text or "")
    fix = _FIX.search(text or "")
    if not root or not fix:
        return None
    clean = [_SPACES.sub(" ", m.group(1)).strip() for m in (root, fix)]
    if not all(clean):
        return None
    return scrub_pii(clean[0]), scrub_pii(clean[1])
