"""Stage 1: Django Trac tickets closed as duplicate, and the ticket each one duplicates.

Read-only. Uses the public CSV query export for the ticket list and each ticket's
RSS feed for comments. Pauses between requests and caches every response in
data/raw/trac/, so a re-run only fetches what is missing.

Run: uv run python scripts/explore_django_trac.py [--limit N] [--pause 1.0]
"""

import argparse
import csv
import hashlib
import html
import io
import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

BASE = "https://code.djangoproject.com"
OUT_DIR = Path("data/raw/trac")
QUERY = (
    "/query?status=closed&resolution=duplicate&format=csv"
    "&col=id&col=summary&col=time&col=changetime&col=component&col=type&max=0&order=id"
)
HEADERS = {"User-Agent": "incident-rag-exploration (read-only, paced)"}

_ITEM = re.compile(r"<item>(.*?)</item>", re.DOTALL)
_ITEM_DESC = re.compile(r"<description>(.*?)</description>", re.DOTALL)
_ITEM_DATE = re.compile(r"<pubDate>(.*?)</pubDate>")
_TICKET_REF = re.compile(r"(?:/ticket/|#)(\d+)\b")
_DUP_PHRASE = re.compile(r"dup(?:e|licated?)?\s+(?:of\s+)?(?:ticket\s+)?#(\d+)", re.IGNORECASE)


def parse_trac_time(raw: str) -> datetime:
    """CSV dates look like 'Jul 13, 2005, 2:08:10 PM' (server time, treated as UTC)."""
    return datetime.strptime(raw, "%b %d, %Y, %I:%M:%S %p").replace(tzinfo=UTC)


def fetch(client: httpx.Client, path: str, cache: Path, pause: float) -> str:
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


_SET_DUPLICATE = re.compile(r"resolution\s+(?:\S+\s+)?→\s+duplicate\b")
_TAGS = re.compile(r"<[^>]+>")


def _item_text(item: str) -> str:
    desc = html.unescape("".join(_ITEM_DESC.findall(item)))
    return re.sub(r"\s+", " ", _TAGS.sub(" ", desc))


def find_original(rss: str, ticket_id: int) -> tuple[int | None, str]:
    """Return (original ticket id, how it was found) from a ticket RSS feed.

    Methods, most reliable first:
    - phrase: the change that set resolution=duplicate says "duplicate of #N";
    - ref: that change mentions exactly one other ticket number;
    - other_comment: some other comment says "duplicate of #N".
    The last change to resolution=duplicate wins (tickets get reopened and re-closed).
    """
    texts = [_item_text(item) for item in _ITEM.findall(rss)]
    closing = [t for t in texts if _SET_DUPLICATE.search(t)]
    if closing:
        text = closing[-1]
        refs = [int(n) for n in _DUP_PHRASE.findall(text) if int(n) != ticket_id]
        if refs:
            return refs[0], "phrase"
        refs = sorted({int(n) for n in _TICKET_REF.findall(text) if int(n) != ticket_id})
        if len(refs) == 1:
            return refs[0], "ref"
    for text in reversed(texts):
        refs = [int(n) for n in _DUP_PHRASE.findall(text) if int(n) != ticket_id]
        if refs:
            return refs[0], "other_comment"
    return None, ""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=0, help="only the first N tickets (0 = all)")
    parser.add_argument("--pause", type=float, default=1.0, help="seconds between live requests")
    args = parser.parse_args()

    with httpx.Client(base_url=BASE, headers=HEADERS, timeout=60.0) as client:
        raw_csv = fetch(client, QUERY, OUT_DIR / "dup_query.csv", args.pause)
        rows = list(csv.DictReader(io.StringIO(raw_csv.lstrip("﻿"))))
        if args.limit:
            rows = rows[: args.limit]

        pairs = []
        unresolved = []
        for i, row in enumerate(rows, 1):
            ticket_id = int(row["id"])
            cache = OUT_DIR / "rss" / f"{ticket_id}.xml"
            rss = fetch(client, f"/ticket/{ticket_id}?format=rss", cache, args.pause)
            original, method = find_original(rss, ticket_id)
            record = {
                "duplicate_id": ticket_id,
                "duplicate_created_at": parse_trac_time(row["Created"]).isoformat(),
                "type": row["Type"],
                "component": row["Component"],
                "summary": row["Summary"],
            }
            if original is None:
                unresolved.append(record)
            else:
                pairs.append({**record, "original_id": original, "method": method})
            if i % 200 == 0:
                print(f"{i}/{len(rows)} tickets, {len(pairs)} pairs", flush=True)

        # Original creation dates: the original is usually also in our RSS cache only if it
        # is itself a duplicate, so fetch created dates with one CSV query per chunk of ids.
        original_ids = sorted({p["original_id"] for p in pairs})
        created: dict[int, str] = {}
        for start in range(0, len(original_ids), 200):
            chunk = original_ids[start : start + 200]
            ids = ",".join(str(n) for n in chunk)
            path = f"/query?id={ids}&format=csv&col=id&col=time&col=status&col=resolution&max=0"
            key = hashlib.sha256(ids.encode()).hexdigest()[:16]
            text = fetch(client, path, OUT_DIR / "originals" / f"{key}.csv", args.pause)
            for row in csv.DictReader(io.StringIO(text.lstrip("﻿"))):
                created[int(row["id"])] = parse_trac_time(row["Created"]).isoformat()
        for pair in pairs:
            pair["original_created_at"] = created.get(pair["original_id"])

    result = {
        "fetched_at": datetime.now(UTC).isoformat(),
        "duplicate_tickets": len(rows),
        "pairs": pairs,
        "unresolved": unresolved,
    }
    out = Path("data/django_trac_duplicates.json")
    out.write_text(json.dumps(result, indent=1))
    print(f"tickets={len(rows)} pairs={len(pairs)} unresolved={len(unresolved)} -> {out}")


if __name__ == "__main__":
    main()
