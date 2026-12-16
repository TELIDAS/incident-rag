"""One searchable document per bug, built from any source's Incident.

The document keeps what helps find the same bug again:
- exception type and a normalised message (no ids, numbers, paths, addresses);
- up to 5 innermost traceback frames from the project's own code;
- repo, date, title and a short prose summary;
- what the fix changed: files, functions and a short template text;
- root cause and fix in plain words from a local LLM, when generated.

All free text goes through scrub_pii first. fix_summary comes from a plain
template (fix_summary_source="template"). root_cause / fix_explanation come from
the LLM (llm_model says which); its input stays in data/root_causes.jsonl.
"""

import json
import re
from dataclasses import asdict, dataclass, field

from incident_rag.patches import fix_summary, summarize_patch
from incident_rag.scrub import normalize_message, scrub_pii
from incident_rag.sources.base import Incident
from incident_rag.tracebacks import parse_traceback, project_frames

DESCRIPTION_MAX_CHARS = 8000
SUMMARY_MAX_CHARS = 400

_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_FENCED = re.compile(r"```.*?(?:```|\Z)|\{\{\{.*?(?:\}\}\}|\Z)", re.DOTALL)
_NOISE_LINE = re.compile(
    r'^\s*(?:#|>|\$ |>>>|\.\.\.|File "|Traceback|\||-{3,}|={3,}|\* \[[ x]\])|^(?: {4}|\t)'
)
_SPACES = re.compile(r"\s+")
# SWE-bench copies Trac tickets with a leading "Description" heading (sometimes twice).
_LEADING_HEADING = re.compile(r"^(?:Description\s+)+")


def doc_id(source: str, repo: str, incident_id: str) -> str:
    """Stable id: swebench:<instance_id>, github:<repo>#<n>, trac:<repo>#<n>."""
    if source == "swebench":
        return f"swebench:{incident_id}"
    return f"{source}:{repo}#{incident_id}"


def short_summary(text: str, limit: int = SUMMARY_MAX_CHARS) -> str:
    """The prose part of a report: no code, tracebacks, quotes or template headers."""
    text = _FENCED.sub(" ", _HTML_COMMENT.sub(" ", text or ""))
    prose = " ".join(line for line in text.splitlines() if not _NOISE_LINE.match(line))
    prose = _LEADING_HEADING.sub("", _SPACES.sub(" ", prose).strip())
    if len(prose) <= limit:
        return prose
    cut = prose[:limit]
    end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    return cut[: end + 1] if end > limit // 3 else cut.rstrip() + "…"


@dataclass
class IncidentDocument:
    doc_id: str
    source: str
    repo: str
    created_at: str
    url: str
    title: str
    summary: str
    description: str
    has_traceback: bool
    exception_type: str | None
    exception_message: str
    exception_from: str | None
    frames: list[dict]
    fix_files: list[str]
    fix_functions: list[str]
    test_files: list[str]
    fix_summary: str
    fix_summary_source: str | None
    same_as: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)
    # Written by a local LLM from the report and the patch (see root_cause.py);
    # the exact model input is kept in data/root_causes.jsonl.
    root_cause: str | None = None
    fix_explanation: str | None = None
    llm_model: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def build_document(incident: Incident, packages: set[str]) -> IncidentDocument:
    """Turn an Incident into a document. `packages` are the repo's own top-level packages."""
    title = scrub_pii(incident.title).strip()
    body = scrub_pii(incident.body)
    parsed = parse_traceback(f"{title}\n{body}")
    frames = project_frames(parsed.frames, packages)

    extra = dict(incident.extra)
    test_files = json.loads(extra.pop("test_files", "[]"))
    if "fail_to_pass" in extra:
        extra["fail_to_pass"] = json.loads(extra["fail_to_pass"])

    files = list(incident.files)
    functions: list[str] = []
    added = removed = 0
    if incident.patch:
        patch = summarize_patch(incident.patch)
        files, functions, added, removed = patch.files, patch.functions, patch.added, patch.removed
    text = fix_summary(files, functions, added, removed, test_files, extra.get("fix_pr", ""))

    return IncidentDocument(
        doc_id=doc_id(incident.source, incident.repo, incident.incident_id),
        source=incident.source,
        repo=incident.repo,
        created_at=incident.created_at.isoformat(),
        url=incident.url,
        title=title,
        summary=short_summary(body),
        description=body[:DESCRIPTION_MAX_CHARS],
        has_traceback=parsed.has_traceback,
        exception_type=parsed.exception_type,
        exception_message=normalize_message(parsed.exception_message),
        exception_from=parsed.exception_from,
        frames=[{"file": f.file, "function": f.function} for f in frames],
        fix_files=files,
        fix_functions=functions,
        test_files=test_files,
        fix_summary=text,
        fix_summary_source="template" if text else None,
        extra=extra,
    )
