from incident_rag.patches import fix_summary, package_names, summarize_patch

PATCH = """diff --git a/pkg/mod.py b/pkg/mod.py
--- a/pkg/mod.py
+++ b/pkg/mod.py
@@ -10,6 +10,7 @@ class Model:
     def save(self):
-        x = 1
+        x = 2
+        y = 3
@@ -40,3 +41,3 @@ def helper(a):
-    return a
+    return a + 1
diff --git a/README.md b/README.md
--- a/README.md
+++ b/README.md
@@ -1 +1 @@
-old
+new
"""


def test_summarize_patch_finds_files_functions_and_counts():
    # Given a diff touching two functions in a Python file and a README
    # When it is summarised
    result = summarize_patch(PATCH)

    # Then files, functions (Python only) and line counts are right
    assert result.files == ["pkg/mod.py", "README.md"]
    assert result.functions == ["pkg/mod.py::save", "pkg/mod.py::helper"]
    assert (result.added, result.removed) == (4, 3)


def test_package_names_skips_tests_docs_and_lib_prefix():
    # Given fix files from a repo with a lib/ layout
    files = [
        "lib/matplotlib/axes.py",
        "lib/matplotlib/image.py",
        "lib/matplotlib/tests/test_image.py",
        "doc/conf.py",
        "doc/api.py",
        "setup.py",
        "setup.py",
    ]

    # When package names are derived
    # Then only the real package is left
    assert package_names(files) == {"matplotlib"}


def test_fix_summary_is_plain_text_about_the_change():
    # Given what a fix changed
    # When the summary is built
    text = fix_summary(["a.py"], ["a.py::f"], 2, 1, ["tests/test_a.py"], pr="7")

    # Then it names the PR, file, function, counts and test
    assert text == (
        "The fix (PR #7) changes 1 file(s): a.py. Changed functions: f. "
        "2 line(s) added, 1 removed. Regression test in tests/test_a.py."
    )


def test_fix_summary_is_empty_without_a_fix():
    # Given no known fix
    # When the summary is built
    # Then it is empty
    assert fix_summary([], [], 0, 0, []) == ""
