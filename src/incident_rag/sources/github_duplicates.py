"""Duplicate issue pairs from GitHub ("Duplicate of #N" comments, duplicate labels).

Read-only. The token comes from the GITHUB_TOKEN environment variable and is
never printed. Every response is cached on disk, so a re-run costs no API calls.

Rate limits handled here:
- Search API: 30 requests per minute (we keep at least 2.1 s between calls);
- REST and GraphQL: 5000 per hour each (we read X-RateLimit-* headers and
  sleep until reset when the remaining budget runs out);
- secondary limits (403/429 with Retry-After): sleep and retry with backoff.
"""

import hashlib
import json
import os
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from incident_rag.sources.base import DuplicatePair

API_URL = "https://api.github.com"
SEARCH_MIN_INTERVAL_S = 2.1
SEARCH_RESULT_CAP = 1000
MAX_RETRIES = 6

# "Duplicate of #123", "dup of #123", "duplicate of owner/repo#123",
# "duplicate of https://github.com/owner/repo/issues/123".
_DUPLICATE_REF = re.compile(
    r"\bdup(?:licate)?(?:\s+of)?\s*:?\s+"
    r"(?:(?P<url>https://github\.com/(?P<url_repo>[\w.-]+/[\w.-]+)/(?:issues|pull)/(?P<url_num>\d+))"
    r"|(?P<ref_repo>[\w.-]+/[\w.-]+)?#(?P<ref_num>\d+))",
    re.IGNORECASE,
)


def extract_duplicate_refs(text: str, repo: str) -> list[int]:
    """Issue numbers that `text` calls the original, only within `repo`.

    References to other repositories are ignored: we only keep same-repo pairs.
    """
    numbers: list[int] = []
    for match in _DUPLICATE_REF.finditer(text or ""):
        target_repo = match.group("url_repo") or match.group("ref_repo") or repo
        number = match.group("url_num") or match.group("ref_num")
        if target_repo.lower() == repo.lower() and number:
            numbers.append(int(number))
    return numbers


def parse_github_datetime(raw: str | None) -> datetime | None:
    if not raw:
        return None
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


class GitHubClient:
    """Small cached GitHub client for REST, Search and GraphQL reads."""

    def __init__(self, cache_dir: Path, token: str | None = None) -> None:
        token = token if token is not None else os.environ.get("GITHUB_TOKEN")
        if not token:
            raise RuntimeError("GITHUB_TOKEN is not set")
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._http = httpx.Client(
            base_url=API_URL,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "incident-rag-exploration",
            },
            timeout=60.0,
            follow_redirects=True,
        )
        self._last_search_at = 0.0
        self.calls = {"rest": 0, "search": 0, "graphql": 0, "cache_hits": 0}

    def close(self) -> None:
        self._http.close()

    def _cache_path(self, kind: str, key: str) -> Path:
        digest = hashlib.sha256(key.encode()).hexdigest()[:32]
        return self.cache_dir / kind / f"{digest}.json"

    def _request(self, method: str, url: str, kind: str, **kwargs: Any) -> Any:
        key = json.dumps([method, url, kwargs.get("params"), kwargs.get("json")], sort_keys=True)
        path = self._cache_path(kind, key)
        if path.exists():
            self.calls["cache_hits"] += 1
            return json.loads(path.read_text())

        for attempt in range(MAX_RETRIES):
            if kind == "search":
                wait = SEARCH_MIN_INTERVAL_S - (time.monotonic() - self._last_search_at)
                if wait > 0:
                    time.sleep(wait)
                self._last_search_at = time.monotonic()
            try:
                response = self._http.request(method, url, **kwargs)
            except httpx.TransportError:
                time.sleep(2**attempt)
                continue
            self.calls[kind] += 1

            if response.status_code in (403, 429) and self._is_rate_limited(response):
                time.sleep(self._rate_limit_sleep(response, attempt))
                continue
            if response.status_code >= 500:
                time.sleep(2**attempt)
                continue
            if response.status_code == 404:
                return None
            if kind == "search" and response.status_code == 422:
                # Unsupported qualifier (e.g. reason:duplicate) or a repo search cannot see.
                return None
            response.raise_for_status()
            data = response.json()
            if kind == "graphql" and data.get("errors") and not data.get("data"):
                if any(e.get("type") == "RATE_LIMITED" for e in data["errors"]):
                    time.sleep(self._rate_limit_sleep(response, attempt))
                    continue
                raise RuntimeError(f"GraphQL error: {data['errors'][:2]}")
            self._respect_remaining(response)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data))
            return data
        raise RuntimeError(f"giving up after {MAX_RETRIES} attempts: {method} {url}")

    @staticmethod
    def _is_rate_limited(response: httpx.Response) -> bool:
        if response.headers.get("Retry-After"):
            return True
        if response.headers.get("X-RateLimit-Remaining") == "0":
            return True
        return "rate limit" in response.text.lower()

    @staticmethod
    def _rate_limit_sleep(response: httpx.Response, attempt: int) -> float:
        retry_after = response.headers.get("Retry-After")
        if retry_after:
            return float(retry_after) + 1
        reset = response.headers.get("X-RateLimit-Reset")
        if response.headers.get("X-RateLimit-Remaining") == "0" and reset:
            return max(float(reset) - time.time(), 0) + 2
        return 60.0 * (attempt + 1)

    @staticmethod
    def _respect_remaining(response: httpx.Response) -> None:
        remaining = response.headers.get("X-RateLimit-Remaining")
        reset = response.headers.get("X-RateLimit-Reset")
        if remaining is not None and reset and int(remaining) <= 1:
            time.sleep(max(float(reset) - time.time(), 0) + 2)

    def rest(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return self._request("GET", path, "rest", params=params)

    def rest_paginated(self, path: str, params: dict[str, Any] | None = None) -> Iterator[Any]:
        page = 1
        while True:
            batch = self.rest(path, {**(params or {}), "per_page": 100, "page": page})
            if not batch:
                return
            yield from batch
            if len(batch) < 100:
                return
            page += 1

    def search_issues(self, query: str) -> tuple[int, list[dict]]:
        """All results of an issue search (up to the 1000-result API cap)."""
        items: list[dict] = []
        total = 0
        for page in range(1, SEARCH_RESULT_CAP // 100 + 1):
            params = {"q": query, "per_page": 100, "page": page}
            data = self._request("GET", "/search/issues", "search", params=params)
            if data is None:
                break
            total = data["total_count"]
            items.extend(data["items"])
            if len(data["items"]) < 100 or len(items) >= min(total, SEARCH_RESULT_CAP):
                break
        return total, items

    def graphql(self, query: str, variables: dict[str, Any] | None = None) -> Any:
        return self._request(
            "POST", "/graphql", "graphql", json={"query": query, "variables": variables or {}}
        )


def search_issues_split_by_date(
    client: GitHubClient, base_query: str, start: date, end: date
) -> list[dict]:
    """Run a search, halving the created: date range while a slice exceeds 1000 hits."""
    query = f"{base_query} created:{start.isoformat()}..{end.isoformat()}"
    total, items = client.search_issues(query)
    if total <= SEARCH_RESULT_CAP or start >= end:
        return items
    middle = start + (end - start) // 2
    return search_issues_split_by_date(
        client, base_query, start, middle
    ) + search_issues_split_by_date(client, base_query, middle + timedelta(days=1), end)


_ISSUE_FIELDS = """
  number createdAt closedAt stateReason title
  labels(first: 20) { nodes { name } }
  timelineItems(first: 10, itemTypes: [MARKED_AS_DUPLICATE_EVENT]) {
    nodes { ... on MarkedAsDuplicateEvent {
      duplicate {
        ... on Issue { __typename number createdAt repository { nameWithOwner } }
        ... on PullRequest { __typename number }
      }
      canonical {
        ... on Issue { number createdAt repository { nameWithOwner } }
        ... on PullRequest { number createdAt repository { nameWithOwner } }
      }
    } }
  }
  comments(first: 100) { nodes { body } }
"""


def fetch_issue_details(
    client: GitHubClient, repo: str, numbers: list[int], batch_size: int = 25
) -> dict[int, dict]:
    """Fetch issue/PR details (created date, duplicate events, comments) via GraphQL."""
    owner, name = repo.split("/", 1)
    details: dict[int, dict] = {}
    for i in range(0, len(numbers), batch_size):
        chunk = numbers[i : i + batch_size]
        aliases = "\n".join(
            f"n{n}: issueOrPullRequest(number: {n}) {{ __typename "
            f"... on Issue {{ {_ISSUE_FIELDS} }} "
            f"... on PullRequest {{ number createdAt }} }}"
            for n in chunk
        )
        query = (
            "query($owner: String!, $name: String!) {"
            f" repository(owner: $owner, name: $name) {{ {aliases} }} }}"
        )
        data = client.graphql(query, {"owner": owner, "name": name})
        repository = ((data or {}).get("data") or {}).get("repository") or {}
        for n in chunk:
            node = repository.get(f"n{n}")
            if node:
                details[n] = node
    return details


@dataclass
class RepoDuplicateReport:
    repo: str
    duplicate_labels: list[str]
    candidates: int
    pairs: list[DuplicatePair]
    by_method: dict[str, int]


def find_original(issue: dict, repo: str) -> tuple[int | None, str, datetime | None]:
    """Pick the original for a duplicate issue: the duplicate event first, then comments."""
    for event in issue.get("timelineItems", {}).get("nodes", []):
        event = event or {}
        canonical = event.get("canonical") or {}
        duplicate = event.get("duplicate") or {}
        canonical_repo = (canonical.get("repository") or {}).get("nameWithOwner", "")
        # The event shows on both timelines; keep it only where this issue is the duplicate.
        if (
            canonical.get("number")
            and canonical["number"] != issue["number"]
            and duplicate.get("number") == issue["number"]
            and canonical_repo.lower() == repo.lower()
        ):
            return canonical["number"], "event", parse_github_datetime(canonical.get("createdAt"))
    for comment in issue.get("comments", {}).get("nodes", []):
        refs = extract_duplicate_refs(comment.get("body", ""), repo)
        refs = [n for n in refs if n != issue["number"]]
        if refs:
            return refs[0], "comment", None
    return None, "", None


def reverse_event_pairs(issue: dict, repo: str) -> list[tuple[int, datetime | None]]:
    """Duplicates that point at `issue`, seen as events on the original's timeline."""
    found = []
    for event in issue.get("timelineItems", {}).get("nodes", []):
        event = event or {}
        canonical = event.get("canonical") or {}
        duplicate = event.get("duplicate") or {}
        duplicate_repo = (duplicate.get("repository") or {}).get("nameWithOwner", "")
        if (
            canonical.get("number") == issue["number"]
            and duplicate.get("__typename") == "Issue"
            and duplicate.get("number") not in (None, issue["number"])
            and duplicate_repo.lower() == repo.lower()
        ):
            found.append((duplicate["number"], parse_github_datetime(duplicate.get("createdAt"))))
    return found


_METHOD_PRIORITY = {"event": 0, "event_on_original": 1, "comment": 2}


def collect_repo_duplicates(
    client: GitHubClient, repo: str, since: date, until: date
) -> RepoDuplicateReport:
    """Find duplicate → original issue pairs in one repository.

    Candidates come from three searches: "duplicate of" in comments, duplicate-like
    labels, and reason:duplicate. For each candidate the original is taken from the
    MarkedAsDuplicateEvent, else from a "Duplicate of #N" comment. Events seen on an
    original's timeline add pairs whose duplicate the searches missed.
    One original per duplicate; event beats comment.
    """
    labels = [
        label["name"]
        for label in client.rest_paginated(f"/repos/{repo}/labels")
        if "dup" in label["name"].lower()
    ]
    queries = [f'repo:{repo} is:issue is:closed in:comments "duplicate of"']
    queries += [f'repo:{repo} is:issue is:closed label:"{label}"' for label in labels]
    queries.append(f"repo:{repo} is:issue is:closed reason:duplicate")

    candidates: set[int] = set()
    for query in queries:
        for item in search_issues_split_by_date(client, query, since, until):
            candidates.add(item["number"])

    details = fetch_issue_details(client, repo, sorted(candidates))
    # duplicate number -> (original, method, duplicate_created, original_created)
    chosen: dict[int, tuple[int, str, datetime | None, datetime | None]] = {}

    def offer(dup: int, orig: int, method: str, dup_at, orig_at) -> None:
        current = chosen.get(dup)
        if current is None or _METHOD_PRIORITY[method] < _METHOD_PRIORITY[current[1]]:
            chosen[dup] = (orig, method, dup_at, orig_at)

    unresolved = 0
    for number in sorted(details):
        issue = details[number]
        if issue.get("__typename") != "Issue":
            continue
        issue_created = parse_github_datetime(issue["createdAt"])
        for dup, dup_created in reverse_event_pairs(issue, repo):
            offer(dup, number, "event_on_original", dup_created, issue_created)
        original, method, original_created = find_original(issue, repo)
        if original is None:
            if number not in chosen:
                unresolved += 1
            continue
        offer(number, original, method, issue_created, original_created)

    missing = sorted({o for o, _, _, o_at in chosen.values() if o_at is None})
    originals = fetch_issue_details(client, repo, missing)
    pairs = []
    by_method = {"event": 0, "event_on_original": 0, "comment": 0, "unresolved": unresolved}
    for dup, (orig, method, dup_at, orig_at) in sorted(chosen.items()):
        if orig_at is None:
            orig_at = parse_github_datetime((originals.get(orig) or {}).get("createdAt"))
        by_method[method] += 1
        node = details.get(dup) or {}
        labelled = any(
            "dup" in (label or {}).get("name", "").lower()
            for label in node.get("labels", {}).get("nodes", [])
        )
        confirmed = method != "comment" or node.get("stateReason") == "DUPLICATE" or labelled
        pairs.append(
            DuplicatePair(
                repo=repo,
                duplicate_id=str(dup),
                original_id=str(orig),
                duplicate_created_at=dup_at,
                original_created_at=orig_at,
                evidence=method,
                confirmed=confirmed,
            )
        )
    return RepoDuplicateReport(repo, labels, len(candidates), pairs, by_method)
