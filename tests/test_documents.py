from datetime import UTC, datetime

from incident_rag.documents import build_document, doc_id, short_summary
from incident_rag.sources.base import Incident
from incident_rag.sources.django_trac import row_to_incident as trac_row
from incident_rag.sources.github_issues import fixing_pr, node_to_incident

BODY = """Saving fails for jane@example.com, see @bob.

```
Traceback (most recent call last):
  File "/home/jane/site-packages/pkg/models.py", line 5, in save
    self._do()
ValueError: id 42 is invalid at 0xdeadbeef
```
"""

PATCH = (
    "diff --git a/pkg/models.py b/pkg/models.py\n--- a/pkg/models.py\n+++ b/pkg/models.py\n"
    "@@ -1,2 +1,2 @@ def save(self):\n-    a\n+    b\n"
)


def test_build_document_has_clean_exception_frames_fix_and_no_pii():
    # Given an incident with a traceback, personal data and a fix patch
    incident = Incident(
        source="swebench",
        incident_id="o__p-1",
        repo="o/p",
        title="Save crashes",
        body=BODY,
        created_at=datetime(2022, 1, 1, tzinfo=UTC),
        files=("pkg/models.py",),
        patch=PATCH,
        extra={"fail_to_pass": '["t::x"]', "test_files": '["tests/t.py"]'},
    )

    # When the document is built
    doc = build_document(incident, {"pkg"})

    # Then the exception is normalised, frames are project-relative and the fix is described
    assert doc.doc_id == "swebench:o__p-1"
    assert doc.exception_type == "ValueError"
    assert doc.exception_message == "id <num> is invalid at <addr>"
    assert doc.frames == [{"file": "pkg/models.py", "function": "save"}]
    assert doc.fix_functions == ["pkg/models.py::save"]
    assert doc.fix_summary_source == "template"
    assert doc.test_files == ["tests/t.py"]
    assert doc.extra["fail_to_pass"] == ["t::x"]
    # And no personal data survives anywhere in the text
    text = doc.title + doc.summary + doc.description
    assert "jane" not in text
    assert "bob" not in text


def test_short_summary_drops_code_and_template_noise():
    # Given a report with an HTML comment, a heading, a code block and prose
    text = "<!-- fill this in -->\n### Bug\nIt breaks on save.\n```\ncode()\n```\nAlso on load."

    # When it is summarised
    # Then only the prose remains
    assert short_summary(text) == "It breaks on save. Also on load."


def test_doc_id_formats():
    # Given ids from three sources
    # When document ids are made
    # Then each source has its own stable form
    assert doc_id("swebench", "a/b", "a__b-1") == "swebench:a__b-1"
    assert doc_id("github", "a/b", "5") == "github:a/b#5"
    assert doc_id("trac", "django/django", "7") == "trac:django/django#7"


def test_github_issue_gets_files_of_the_merged_pr_that_closed_it():
    # Given an issue closed by an unmerged PR and then by a merged one
    node = {
        "__typename": "Issue",
        "number": 3,
        "title": "Bug",
        "body": "text",
        "createdAt": "2020-05-01T00:00:00Z",
        "url": "https://github.com/a/b/issues/3",
        "closedByPullRequestsReferences": {"nodes": [{"number": 8, "merged": False}]},
        "timelineItems": {
            "nodes": [
                {"closer": {"number": 9, "merged": True, "files": {"nodes": [{"path": "x.py"}]}}}
            ]
        },
    }

    # When it becomes an incident
    incident = node_to_incident(node, "a/b")

    # Then the merged PR is used as the fix
    assert fixing_pr(node)["number"] == 9
    assert incident.files == ("x.py",)
    assert incident.extra["fix_pr"] == "9"


def test_trac_row_maps_to_incident():
    # Given a row from the Trac CSV export
    row = {
        "id": "15",
        "Summary": "Admin breaks",
        "Description": "Details",
        "Created": "Jul 13, 2005, 2:08:10 PM",
        "Component": "Admin",
        "Type": "defect",
        "Status": "closed",
        "Resolution": "duplicate",
    }

    # When it is converted
    incident = trac_row(row)

    # Then the ticket fields land in the incident
    assert incident.incident_id == "15"
    assert incident.repo == "django/django"
    assert incident.created_at == datetime(2005, 7, 13, 14, 8, 10, tzinfo=UTC)
    assert incident.url == "https://code.djangoproject.com/ticket/15"
