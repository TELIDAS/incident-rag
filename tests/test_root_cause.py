from incident_rag.root_cause import build_input, code_part_of_patch, parse_answer

PATCH = (
    "diff --git a/pkg/core.py b/pkg/core.py\n+fix\n"
    "diff --git a/tests/test_core.py b/tests/test_core.py\n+test\n"
)


def test_code_part_of_patch_drops_test_files():
    # Given a patch touching code and a test file
    # When the code part is taken
    result = code_part_of_patch(PATCH)

    # Then only the code file is left
    assert "pkg/core.py" in result
    assert "test_core" not in result


def test_build_input_scrubs_the_report_and_asks_for_the_format():
    # Given a report with an e-mail in it
    # When the model input is built
    text = build_input("o/p", "Crash", "write to bob@example.com", PATCH)

    # Then personal data is gone and the answer format is requested
    assert "bob@example.com" not in text
    assert text.endswith("Root cause: <one or two sentences>\nFix: <one sentence>")


def test_parse_answer_reads_both_parts():
    # Given a well-formed model answer split over lines
    answer = "Root cause: The cache key\nignored the locale.\n\nFix: Add the locale to the key."

    # When it is parsed
    # Then root cause and fix come back as single lines
    assert parse_answer(answer) == (
        "The cache key ignored the locale.",
        "Add the locale to the key.",
    )


def test_parse_answer_rejects_a_broken_format():
    # Given an answer without the "Fix:" part
    # When it is parsed
    # Then it is rejected
    assert parse_answer("Root cause: something") is None
