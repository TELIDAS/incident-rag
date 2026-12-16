from datetime import UTC, datetime

import pytest

from incident_rag.sources.base import Source
from incident_rag.sources.swebench import (
    SweBenchSource,
    files_in_patch,
    has_traceback,
    parse_created_at,
    parse_test_list,
    row_to_incident,
)

PATCH = (
    "diff --git a/src/pkg/mod.py b/src/pkg/mod.py\n"
    "--- a/src/pkg/mod.py\n+++ b/src/pkg/mod.py\n@@ -1 +1 @@\n-a\n+b\n"
    "diff --git a/old.py b/new.py\nsimilarity index 90%\n"
)


def test_parse_test_list_decodes_json_string():
    # Given FAIL_TO_PASS stored as a JSON string, as in SWE-bench
    raw = '["tests/a.py::test_x", "tests/b.py::test_y"]'

    # When it is parsed
    result = parse_test_list(raw)

    # Then we get a real list of test ids
    assert result == ["tests/a.py::test_x", "tests/b.py::test_y"]


def test_parse_test_list_handles_empty_values():
    # Given the empty forms seen in the train split
    # When they are parsed
    # Then each becomes an empty list
    assert parse_test_list("[]") == []
    assert parse_test_list("") == []
    assert parse_test_list(None) == []


def test_parse_test_list_rejects_non_list_json():
    # Given JSON that is not a list
    # When it is parsed
    # Then a ValueError is raised
    with pytest.raises(ValueError):
        parse_test_list('{"a": 1}')


def test_parse_created_at_returns_aware_utc():
    # Given a created_at value in SWE-bench format
    # When it is parsed
    result = parse_created_at("2023-04-16T14:24:42Z")

    # Then it is a timezone-aware UTC datetime
    assert result == datetime(2023, 4, 16, 14, 24, 42, tzinfo=UTC)


def test_files_in_patch_collects_both_sides_of_every_diff():
    # Given a patch that edits one file and renames another
    # When files are extracted
    files = files_in_patch(PATCH)

    # Then every path from both a/ and b/ sides is returned once
    assert files == {"src/pkg/mod.py", "old.py", "new.py"}


def test_has_traceback_strict_matches_header_only():
    # Given texts with a full header, an old-style header, and a bare frame line
    full = 'Traceback (most recent call last):\n  File "x.py", line 1, in f'
    old = "Traceback (innermost last):"
    frame_only = '  File "x.py", line 3, in main\nValueError: boom'

    # When checked in strict mode
    # Then only texts with a header match
    assert has_traceback(full)
    assert has_traceback(old)
    assert not has_traceback(frame_only)


def test_has_traceback_loose_accepts_frame_lines():
    # Given a traceback whose header was cut off
    text = 'Some log\n  File "/app/x.py", line 3, in main\nValueError: boom'

    # When checked in loose mode
    # Then it matches, while plain prose does not
    assert has_traceback(text, strict=False)
    assert not has_traceback("no errors here", strict=False)


def test_row_to_incident_maps_fields():
    # Given a SWE-bench row
    row = {
        "repo": "owner/proj",
        "instance_id": "owner__proj-1",
        "base_commit": "abc",
        "patch": PATCH,
        "problem_statement": "Crash on start\nDetails here",
        "created_at": "2022-01-02T03:04:05Z",
        "version": "1.0",
    }

    # When it is converted
    incident = row_to_incident(row)

    # Then title, body, date and files come from the right columns
    assert incident.title == "Crash on start"
    assert incident.body == "Details here"
    assert incident.created_at.year == 2022
    assert incident.files == ("new.py", "old.py", "src/pkg/mod.py")


def test_swebench_source_follows_protocol():
    # Given the SWE-bench adapter
    # When it is checked against the Source protocol
    # Then it conforms
    assert isinstance(SweBenchSource(), Source)
