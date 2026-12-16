"""Data source adapters: each one yields Incident records."""

from incident_rag.sources.base import DuplicatePair, Incident, Source

__all__ = ["DuplicatePair", "Incident", "Source"]
