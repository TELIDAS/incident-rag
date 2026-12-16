"""What a fix changed: files, functions and line counts from a unified git diff."""

import re
from collections import Counter
from dataclasses import dataclass, field

_DIFF_HEADER = re.compile(r"^diff --git a/(\S+) b/(\S+)$")
_HUNK = re.compile(r"^@@ [^@]+ @@ ?(.*)$")
_DEF = re.compile(r"^\s*(?:async\s+)?def\s+(\w+)|^\s*class\s+(\w+)")

# Top-level directories that hold tests, docs or tooling, never the package itself.
_NOT_PACKAGES = {
    "test", "tests", "testing", "doc", "docs", "examples", "example", "benchmarks",
    "asv_bench", "ci", "scripts", "tools", "build_tools", "extern", "setup.py",
    "conftest.py", "release", "changelog", "changes", "galleries", "tutorials",
    "setup", "conftest", "bin", "plugins", "utils", "dev", "devtools", "build", "dist",
    "packaging", "modules", "lib", "src",
}  # fmt: skip


@dataclass
class PatchSummary:
    files: list[str] = field(default_factory=list)
    functions: list[str] = field(default_factory=list)  # "path::name"
    added: int = 0
    removed: int = 0


def summarize_patch(patch: str) -> PatchSummary:
    """Files, changed functions (Python files only) and +/- line counts.

    A changed line belongs to the nearest def/class above it inside the hunk,
    or to the one git printed in the hunk header.
    """
    summary = PatchSummary()
    functions: dict[str, None] = {}
    current_file = ""
    current_def = ""
    for line in (patch or "").splitlines():
        header = _DIFF_HEADER.match(line)
        if header:
            current_file = header.group(2)
            if current_file not in summary.files:
                summary.files.append(current_file)
            current_def = ""
            continue
        if line.startswith(("---", "+++")):
            continue
        hunk = _HUNK.match(line)
        if hunk:
            m = _DEF.match(hunk.group(1))
            current_def = (m.group(1) or m.group(2)) if m else ""
            continue
        if not line or line[0] not in " +-":
            continue
        m = _DEF.match(line[1:])
        if m:
            current_def = m.group(1) or m.group(2)
        if line[0] == " ":
            continue
        if line[0] == "+":
            summary.added += 1
        else:
            summary.removed += 1
        if current_file.endswith(".py") and current_def:
            functions[f"{current_file}::{current_def}"] = None
    summary.functions = list(functions)
    return summary


def package_names(patch_files: list[str], min_count: int = 2) -> set[str]:
    """Top-level package names of a project, from the files its fixes touch.

    "lib/matplotlib/axes/_base.py" and "src/_pytest/main.py" count as
    "matplotlib" and "_pytest"; tests, docs and tooling folders are skipped.
    """
    counts: Counter[str] = Counter()
    for path in patch_files:
        if not path.endswith((".py", ".pyx")):
            continue
        parts = path.split("/")
        if parts[0] in {"lib", "src"} and len(parts) > 1:
            parts = parts[1:]
        top = parts[0]
        if len(parts) == 1:
            top = top.rsplit(".", 1)[0]  # top-level module file like "six.py"
        if top in _NOT_PACKAGES or top.rsplit(".", 1)[0] in _NOT_PACKAGES:
            continue
        if top.startswith("test_") or top.endswith("_test"):
            continue
        counts[top] += 1
    return {name for name, n in counts.items() if n >= min_count}


def fix_summary(
    files: list[str],
    functions: list[str],
    added: int,
    removed: int,
    test_files: list[str],
    pr: str = "",
) -> str:
    """Two to three plain sentences about what the fix changed (no LLM)."""
    if not files:
        return ""
    shown = ", ".join(files[:5]) + (f" and {len(files) - 5} more" if len(files) > 5 else "")
    lead = f"The fix (PR #{pr})" if pr else "The fix"
    sentences = [f"{lead} changes {len(files)} file(s): {shown}."]
    if functions:
        names = [f.split("::", 1)[1] for f in functions]
        unique = list(dict.fromkeys(names))
        more = f" and {len(unique) - 8} more" if len(unique) > 8 else ""
        sentences.append(f"Changed functions: {', '.join(unique[:8])}{more}.")
    if added or removed:
        sentences.append(f"{added} line(s) added, {removed} removed.")
    if test_files:
        sentences.append(f"Regression test in {', '.join(test_files[:3])}.")
    return " ".join(sentences)
