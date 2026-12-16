"""Exact names used for matching: exceptions, functions and files.

Three groups, from strongest evidence to weakest:
- trace: exception type and the project frames (function names and file paths);
- fix:   functions and files the fix changed (known for indexed bugs only);
- code:  code-like names mentioned in the text (snake_case, dotted, CamelCase, calls).
All values are lowercased so "QuerySet.get" in a report matches "queryset.get" in a frame.
"""

import re

# Frame functions too generic to say anything about the bug.
_GENERIC_FUNCTIONS = {
    "<module>", "<genexpr>", "<lambda>", "<listcomp>", "<dictcomp>", "<setcomp>",
    "wrapper", "wrapped", "inner", "inner_f", "__call__", "_wrapped_view", "decorator",
    "main", "run", "call", "execute", "handle", "get_response", "_inner", "func",
}  # fmt: skip

_CODE_NAME = re.compile(
    r"\b(?:[A-Za-z_]\w*\.)+[A-Za-z_]\w*\b"  # dotted: np.where, QuerySet.get
    r"|\b[a-z]\w*_\w+\b"  # snake_case with an underscore: get_db_prep_value
    r"|\b_\w+\b"  # private names: _check_list_display_item
    r"|\b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]*)+\b"  # CamelCase: DataFrame, HPacker
    r"|\b[a-z]\w{2,}(?=\()"  # calls: reshape(
)
_NOT_CODE = {"e.g", "i.e", "etc", "vs", "www", "http", "https", "github.com"}
_FILE_LIKE = re.compile(r"\.(py|pyx|txt|md|rst|cfg|toml|ini|json|yml|yaml|html|js|c|h)$")
MAX_CODE_NAMES = 80


def last_part(name: str) -> str:
    return name.rsplit(".", 1)[-1]


def trace_identifiers(exception_type: str | None, frames: list[dict]) -> list[str]:
    names: dict[str, None] = {}
    if exception_type:
        names[last_part(exception_type).lower()] = None
    for frame in frames:
        function = frame["function"].lower()
        if function not in _GENERIC_FUNCTIONS:
            names[last_part(function)] = None
        names[frame["file"].lower()] = None
    return list(names)


def fix_identifiers(fix_files: list[str], fix_functions: list[str]) -> list[str]:
    names: dict[str, None] = {}
    for path in fix_files:
        names[path.lower()] = None
    for item in fix_functions:
        function = item.split("::", 1)[1].lower()
        if function not in _GENERIC_FUNCTIONS:
            names[function] = None
    return list(names)


def code_identifiers(text: str, limit: int = MAX_CODE_NAMES) -> list[str]:
    names: dict[str, None] = {}
    for match in _CODE_NAME.finditer(text or ""):
        name = match.group(0).lower().strip(".")
        if name in _NOT_CODE or _FILE_LIKE.search(name) or name.replace(".", "").isdigit():
            continue
        names[name] = None
        if "." in name:
            names[last_part(name)] = None
        if len(names) >= limit:
            break
    return list(names)


def file_matches(path_a: str, path_b: str) -> bool:
    """Same file even when one path has a lib/ or src/ prefix: suffix match on whole parts."""
    a, b = path_a.lower().split("/"), path_b.lower().split("/")
    n = min(len(a), len(b))
    return n > 0 and a[-n:] == b[-n:] and (n > 1 or len(a) == len(b))
