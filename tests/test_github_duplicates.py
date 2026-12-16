from incident_rag.sources.github_duplicates import (
    extract_duplicate_refs,
    find_original,
    reverse_event_pairs,
)

REPO = "psf/requests"


def test_extract_refs_from_short_reference():
    # Given a typical maintainer comment
    # When references are extracted
    # Then the issue number is found
    assert extract_duplicate_refs("Duplicate of #1234", REPO) == [1234]


def test_extract_refs_accepts_variants():
    # Given lowercase, "dup", colon and full-URL variants
    texts = [
        "duplicate of #12",
        "Dup of #13",
        "Duplicate: #14",
        "duplicate of https://github.com/psf/requests/issues/15",
        "Duplicate of psf/requests#16",
    ]

    # When references are extracted from each
    results = [extract_duplicate_refs(t, REPO) for t in texts]

    # Then every variant yields its number
    assert results == [[12], [13], [14], [15], [16]]


def test_extract_refs_ignores_other_repos_and_plain_mentions():
    # Given a cross-repo duplicate and a mention without the word duplicate
    texts = ["Duplicate of other/repo#99", "See #100 for context"]

    # When references are extracted
    # Then nothing is returned
    assert [extract_duplicate_refs(t, REPO) for t in texts] == [[], []]


def test_find_original_prefers_duplicate_event():
    # Given an issue with both a duplicate event and a comment
    issue = {
        "number": 5,
        "timelineItems": {
            "nodes": [
                {
                    "duplicate": {"number": 5},
                    "canonical": {
                        "number": 2,
                        "createdAt": "2020-01-01T00:00:00Z",
                        "repository": {"nameWithOwner": REPO},
                    },
                }
            ]
        },
        "comments": {"nodes": [{"body": "Duplicate of #3"}]},
    }

    # When the original is resolved
    number, method, created = find_original(issue, REPO)

    # Then the event wins
    assert (number, method, created.year) == (2, "event", 2020)


def test_find_original_falls_back_to_comment_and_skips_self():
    # Given an issue whose only signal is a comment, plus a self-reference
    issue = {
        "number": 5,
        "timelineItems": {"nodes": []},
        "comments": {"nodes": [{"body": "duplicate of #5"}, {"body": "Duplicate of #3"}]},
    }

    # When the original is resolved
    number, method, created = find_original(issue, REPO)

    # Then the comment reference to another issue is used
    assert (number, method, created) == (3, "comment", None)


def test_find_original_ignores_event_seen_on_the_original():
    # Given issue 2's timeline, which shows "issue 7 marked as duplicate of 2"
    issue = {
        "number": 2,
        "timelineItems": {
            "nodes": [
                {
                    "duplicate": {
                        "__typename": "Issue",
                        "number": 7,
                        "createdAt": "2021-01-01T00:00:00Z",
                        "repository": {"nameWithOwner": REPO},
                    },
                    "canonical": {
                        "number": 2,
                        "createdAt": "2020-01-01T00:00:00Z",
                        "repository": {"nameWithOwner": REPO},
                    },
                }
            ]
        },
        "comments": {"nodes": []},
    }

    # When the original is resolved
    # Then issue 2 is not reported as a duplicate of itself
    assert find_original(issue, REPO) == (None, "", None)


def test_reverse_event_pairs_reads_duplicates_from_original_timeline():
    # Given issue 2's timeline showing "issue 7 marked as duplicate of 2"
    issue = {
        "number": 2,
        "timelineItems": {
            "nodes": [
                {
                    "duplicate": {
                        "__typename": "Issue",
                        "number": 7,
                        "createdAt": "2021-01-01T00:00:00Z",
                        "repository": {"nameWithOwner": REPO},
                    },
                    "canonical": {"number": 2, "repository": {"nameWithOwner": REPO}},
                },
                {
                    "duplicate": {"__typename": "PullRequest", "number": 8},
                    "canonical": {"number": 2, "repository": {"nameWithOwner": REPO}},
                },
            ]
        },
    }

    # When reverse pairs are read
    pairs = reverse_event_pairs(issue, REPO)

    # Then issue 7 is returned with its date, and the pull request is skipped
    assert [(n, d.year) for n, d in pairs] == [(7, 2021)]
