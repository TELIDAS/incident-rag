"""GitHub issues adapter: title, body and the fixing PR for chosen issue numbers.

Read-only, via GraphQL in batches through the cached GitHubClient. The issue
author is never requested, so no user names come in with the data.
The fixing PR is the merged PR that closed the issue (closing reference or
the closer of the ClosedEvent); its changed files become Incident.files.
"""

from collections.abc import Iterator

from incident_rag.sources.base import Incident
from incident_rag.sources.github_duplicates import GitHubClient, parse_github_datetime

_PR_FIELDS = "number merged files(first: 100) { nodes { path } }"
_FIELDS = f"""
  __typename
  ... on Issue {{
    number title body createdAt url
    closedByPullRequestsReferences(first: 3, includeClosedPrs: false) {{
      nodes {{ {_PR_FIELDS} }}
    }}
    timelineItems(last: 3, itemTypes: [CLOSED_EVENT]) {{
      nodes {{ ... on ClosedEvent {{
        closer {{ __typename ... on PullRequest {{ {_PR_FIELDS} }} }}
      }} }}
    }}
  }}
  ... on PullRequest {{
    number title body createdAt url merged files(first: 100) {{ nodes {{ path }} }}
  }}
"""


def fixing_pr(node: dict) -> dict | None:
    """The merged PR that closed an issue, if GitHub knows one."""
    if node.get("__typename") == "PullRequest":
        return node if node.get("merged") else None
    candidates = [
        *((node.get("closedByPullRequestsReferences") or {}).get("nodes") or []),
        *(
            (item or {}).get("closer")
            for item in reversed((node.get("timelineItems") or {}).get("nodes") or [])
        ),
    ]
    for pr in candidates:
        if pr and pr.get("merged") and pr.get("number"):
            return pr
    return None


def node_to_incident(node: dict, repo: str) -> Incident:
    pr = fixing_pr(node)
    files = tuple((f or {}).get("path") for f in ((pr or {}).get("files") or {}).get("nodes", []))
    extra = {"kind": node["__typename"]}
    if pr:
        extra["fix_pr"] = str(pr["number"])
    return Incident(
        source="github",
        incident_id=str(node["number"]),
        repo=repo,
        title=node.get("title") or "",
        body=node.get("body") or "",
        created_at=parse_github_datetime(node["createdAt"]),
        files=tuple(f for f in files if f),
        url=node.get("url") or "",
        extra=extra,
    )


class GitHubIssuesSource:
    """Issues (or PRs) by number for several repos.

    `wanted` maps our repo name (as in SWE-bench) to (GitHub full name, numbers);
    the two differ when a repo was renamed or moved.
    """

    name = "github"

    def __init__(
        self,
        client: GitHubClient,
        wanted: dict[str, tuple[str, list[int]]],
        batch_size: int = 25,
    ) -> None:
        self.client = client
        self.wanted = wanted
        self.batch_size = batch_size
        self.missing: list[str] = []

    def iter_incidents(self) -> Iterator[Incident]:
        for repo, (full_name, numbers) in self.wanted.items():
            owner, name = full_name.split("/", 1)
            numbers = sorted(set(numbers))
            for i in range(0, len(numbers), self.batch_size):
                chunk = numbers[i : i + self.batch_size]
                aliases = "\n".join(
                    f"n{n}: issueOrPullRequest(number: {n}) {{ {_FIELDS} }}" for n in chunk
                )
                query = (
                    "query($owner: String!, $name: String!) {"
                    f" repository(owner: $owner, name: $name) {{ {aliases} }} }}"
                )
                data = self.client.graphql(query, {"owner": owner, "name": name})
                found = ((data or {}).get("data") or {}).get("repository") or {}
                for n in chunk:
                    node = found.get(f"n{n}")
                    if node and node.get("createdAt"):
                        yield node_to_incident(node, repo)
                    else:
                        self.missing.append(f"{repo}#{n}")
