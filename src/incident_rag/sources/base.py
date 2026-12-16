"""Common record types and the protocol every source adapter follows."""

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class Incident:
    """One bug report in a normalised shape, regardless of where it came from."""

    source: str
    incident_id: str
    repo: str
    title: str
    body: str
    created_at: datetime
    # Files the fix changed, when a fix is known (SWE-bench patch, closing PR).
    files: tuple[str, ...] = ()
    # Unified diff of the fix, when the source has one (SWE-bench only for now).
    patch: str = ""
    url: str = ""
    extra: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class DuplicatePair:
    """A bug report closed as a duplicate, plus the report it duplicates."""

    repo: str
    duplicate_id: str
    original_id: str
    duplicate_created_at: datetime | None = None
    original_created_at: datetime | None = None
    evidence: str = ""
    # True when the tracker itself says "duplicate" (closed-as-duplicate state,
    # duplicate label or resolution, or a marked-as-duplicate event), not just a comment.
    confirmed: bool = False


@runtime_checkable
class Source(Protocol):
    """A source of incidents. Adapters must not print or log secrets."""

    name: str

    def iter_incidents(self) -> Iterator[Incident]: ...
