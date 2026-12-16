from incident_rag.db import doc_row, embed_text
from incident_rag.identifiers import code_identifiers, file_matches, trace_identifiers
from incident_rag.search import collapse_same_bug, explain, query_document, query_words, rrf

TRACEBACK_QUERY = """QuerySet.get crashes on empty filter
Calling `Thing.objects.filter().get()` fails:

Traceback (most recent call last):
  File "/venv/site-packages/django/db/models/query.py", line 10, in get
    raise self.model.DoesNotExist()
  File "/venv/site-packages/django/db/models/sql/query.py", line 20, in get_compiler
    raise ValueError(msg)
ValueError: bad lookup 42
"""


def test_rrf_rewards_items_found_by_both_retrievers():
    # Given two rankings that agree on "b" only
    # When they are fused
    fused = rrf([["a", "b"], ["b", "c"]])

    # Then "b" comes first and every item is kept
    assert fused[0][0] == "b"
    assert {d for d, _ in fused} == {"a", "b", "c"}


def test_query_document_parses_traceback_like_indexed_bugs():
    # Given a free-text query with a traceback
    # When it is parsed with Django's package name
    doc = query_document(TRACEBACK_QUERY, "django/django", {"django"})

    # Then exception and project frames are found
    assert doc["exception_type"] == "ValueError"
    assert doc["exception_message"] == "bad lookup <num>"
    assert [f["function"] for f in doc["frames"]] == ["get", "get_compiler"]


def test_query_words_are_plain_words_title_first():
    # Given a parsed query
    doc = query_document(TRACEBACK_QUERY, "django/django", {"django"})

    # When its words are taken
    terms = query_words(doc)

    # Then title words come first and identifiers are split on underscores
    assert terms.startswith("queryset get crashes")
    assert "compiler" in terms.split()
    assert all(t.isalnum() for t in terms.split())


def test_identifiers_are_lowercase_and_skip_generic_frames():
    # Given an exception and frames including a generic wrapper
    frames = [
        {"file": "pkg/a.py", "function": "wrapper"},
        {"file": "pkg/b.py", "function": "Model.save"},
    ]

    # When trace identifiers are taken
    names = trace_identifiers("django.core.exceptions.FieldError", frames)

    # Then the generic wrapper name is dropped
    assert names == ["fielderror", "pkg/a.py", "save", "pkg/b.py"]


def test_code_identifiers_find_code_names_in_prose():
    # Given prose that mentions code
    text = "Calling np.where(x) in get_db_prep_value breaks DataFrame, see e.g. docs."

    # When code names are extracted
    names = code_identifiers(text)

    # Then code-like names are found and prose is not
    assert {"np.where", "where", "get_db_prep_value", "dataframe"} <= set(names)
    assert "e.g" not in names
    assert "calling" not in names


def test_file_matches_ignores_lib_or_src_prefix():
    # Given the same file with and without a lib/ prefix, and a different file
    # When they are compared
    # Then only the real match counts
    assert file_matches("matplotlib/image.py", "lib/matplotlib/image.py")
    assert not file_matches("matplotlib/image.py", "lib/matplotlib/colors.py")
    assert not file_matches("image.py", "lib/matplotlib/image.py")


def test_explain_names_shared_exception_frames_and_fixed_function():
    # Given a query and an indexed bug whose fix changed the crashing function
    query = query_document(TRACEBACK_QUERY, "django/django", {"django"})
    row = {
        "exception_type": "ValueError",
        "frames": [{"file": "django/db/models/sql/query.py", "function": "get_compiler"}],
        "fix_functions": ["django/db/models/sql/query.py::get_compiler"],
        "fix_files": ["django/db/models/sql/query.py"],
        "code_idents": ["queryset.get"],
        "trace_idents": [],
        "fix_idents": [],
    }

    # When the match is explained
    reasons = explain(query, row)

    # Then each kind of evidence is listed
    assert reasons["same_exception"] == "ValueError"
    assert reasons["matching_frames"] == ["django/db/models/sql/query.py:get_compiler"]
    assert reasons["crash_in_code_this_fix_changed"] == [
        "django/db/models/sql/query.py:get_compiler"
    ]
    assert "queryset.get" in reasons["shared_names"]


def test_doc_row_keeps_fix_out_of_the_embedded_text():
    # Given an indexed bug with a known fix
    doc = {
        "doc_id": "swebench:x",
        "title": "Crash",
        "exception_type": "KeyError",
        "exception_message": "'a'",
        "frames": [{"file": "pkg/m.py", "function": "load"}],
        "summary": "It crashes.",
        "fix_files": ["pkg/m.py"],
        "fix_functions": ["pkg/m.py::load"],
        "fix_summary": "The fix changes 1 file(s): pkg/m.py.",
    }

    # When the database row is built
    row = doc_row(doc)

    # Then the vector text describes only the problem, the same way queries do,
    # and the fix is searchable through exact names
    assert row["embed_text"] == embed_text(doc)
    assert "fix" not in row["embed_text"].lower()
    assert "load" in row["fix_idents"]
    assert row["all_idents"][0] == "keyerror"


def test_doc_row_drops_nul_characters():
    # Given a bug report with NUL characters in text and nested values
    doc = {"doc_id": "x", "title": "bad\x00title", "extra": {"k": ["a\x00b"]}}

    # When the database row is built
    row = doc_row(doc)

    # Then no value contains them, because Postgres would reject the row
    assert row["title"] == "badtitle"
    assert "\\u0000" not in row["extra"]


def test_bare_traceback_uses_the_exception_line_as_title():
    # Given a query that is only a traceback
    text = TRACEBACK_QUERY.split("\n\n", 1)[1]

    # When it is parsed
    doc = query_document(text, "django/django", {"django"})

    # Then the title is the exception, not "Traceback (most recent call last)"
    assert doc["title"] == "ValueError: bad lookup 42"
    assert doc["exception_type"] == "ValueError"


def test_same_bug_from_two_sources_is_listed_once():
    # Given a ranking where an issue and its SWE-bench task are the same bug
    ranked = [
        (0.9, {"doc_id": "github:a#1", "same_as": ["swebench:a-2"]}),
        (0.8, {"doc_id": "swebench:a-2", "same_as": ["github:a#1"]}),
        (0.7, {"doc_id": "github:a#3", "same_as": []}),
    ]

    # When copies are collapsed
    kept = collapse_same_bug(ranked)

    # Then the best-ranked copy stays and the next bug moves up
    assert [row["doc_id"] for _, row in kept] == ["github:a#1", "github:a#3"]
