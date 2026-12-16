"""Django Trac adapter (code.djangoproject.com): tickets by id via the CSV export.

Read-only. Pauses between live requests and caches every response on disk,
so a re-run makes no requests. Reporter and owner columns are not requested.
"""

import csv
import hashlib
import io
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import httpx

from incident_rag.sources.base import Incident

BASE_URL = "https://code.djangoproject.com"
REPO = "django/django"
HEADERS = {"User-Agent": "incident-rag-exploration (read-only, paced)"}
_COLUMNS = ("id", "summary", "description", "time", "component", "type", "status", "resolution")


def parse_trac_time(raw: str) -> datetime:
    """CSV dates look like 'Jul 13, 2005, 2:08:10 PM' (server time, treated as UTC)."""
    return datetime.strptime(raw, "%b %d, %Y, %I:%M:%S %p").replace(tzinfo=UTC)


def fetch_cached(client: httpx.Client, path: str, cache: Path, pause: float) -> str:
    """GET with a disk cache, a pause after each live request and retries on 429/503."""
    if cache.exists():
        return cache.read_text()
    for attempt in range(5):
        try:
            response = client.get(path)
        except httpx.TransportError:
            time.sleep(5 * (attempt + 1))
            continue
        if response.status_code in (429, 503):
            time.sleep(float(response.headers.get("Retry-After", 30 * (attempt + 1))))
            continue
        response.raise_for_status()
        if not response.text.strip():
            raise RuntimeError(f"empty response for {path}")
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(response.text)
        time.sleep(pause)
        return response.text
    raise RuntimeError(f"giving up on {path}")


def row_to_incident(row: dict) -> Incident:
    ticket = row["id"]
    return Incident(
        source="trac",
        incident_id=ticket,
        repo=REPO,
        title=row["Summary"],
        body=row["Description"],
        created_at=parse_trac_time(row["Created"]),
        url=f"{BASE_URL}/ticket/{ticket}",
        extra={
            "component": row["Component"],
            "type": row["Type"],
            "status": row["Status"],
            "resolution": row["Resolution"],
        },
    )


class DjangoTracSource:
    """Trac tickets by id, fetched 100 at a time through the CSV query export."""

    name = "trac"

    def __init__(
        self, ticket_ids: list[int], cache_dir: Path, pause: float = 1.0, chunk: int = 100
    ) -> None:
        self.ticket_ids = sorted(set(ticket_ids))
        self.cache_dir = cache_dir
        self.pause = pause
        self.chunk = chunk
        self.missing: list[int] = []

    def iter_incidents(self) -> Iterator[Incident]:
        cols = "".join(f"&col={c}" for c in _COLUMNS)
        with httpx.Client(base_url=BASE_URL, headers=HEADERS, timeout=60.0) as client:
            for start in range(0, len(self.ticket_ids), self.chunk):
                chunk = self.ticket_ids[start : start + self.chunk]
                ids = ",".join(str(n) for n in chunk)
                key = hashlib.sha256(ids.encode()).hexdigest()[:16]
                text = fetch_cached(
                    client,
                    f"/query?id={ids}&format=csv{cols}&max=0",
                    self.cache_dir / f"{key}.csv",
                    self.pause,
                )
                seen = set()
                for row in csv.DictReader(io.StringIO(text.lstrip("﻿"))):
                    seen.add(int(row["id"]))
                    yield row_to_incident(row)
                self.missing.extend(n for n in chunk if n not in seen)
