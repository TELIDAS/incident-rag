from incident_rag.tracebacks import Frame, parse_traceback, project_frames

CPYTHON = """Steps to reproduce:
```
Traceback (most recent call last):
  File "/home/u/app/run.py", line 3, in <module>
    main()
  File "/venv/lib/python3.11/site-packages/django/db/models/query.py", line 10, in get
    raise self.model.DoesNotExist(msg)
myapp.models.Thing.DoesNotExist: Thing matching query does not exist.
```
"""

CHAINED = """Traceback (most recent call last):
  File "a.py", line 1, in f
    x[1]
KeyError: 'k'

During handling of the above exception, another exception occurred:

Traceback (most recent call last):
  File "b.py", line 2, in g
    f()
ValueError: bad value
"""


def test_parse_traceback_reads_cpython_exception_and_frames():
    # Given a report with a CPython traceback inside a code block
    # When it is parsed
    result = parse_traceback(CPYTHON)

    # Then the dotted exception type, message and both frames are found
    assert result.exception_type == "myapp.models.Thing.DoesNotExist"
    assert result.exception_message == "Thing matching query does not exist."
    assert result.exception_from == "traceback"
    assert [f.function for f in result.frames] == ["<module>", "get"]


def test_parse_traceback_takes_last_exception_of_a_chain():
    # Given a chained traceback
    # When it is parsed
    result = parse_traceback(CHAINED)

    # Then the final exception, the one the user saw, is used
    assert result.exception_type == "ValueError"
    assert result.frames == [Frame("b.py", "g", 2)]


def test_parse_traceback_understands_ipython_and_pytest_frames():
    # Given an IPython 8 frame and a pytest frame
    ipython = "File ~/x/core/frame.py:12, in DataFrame.__getitem__(self, key)\nKeyError: 'a'"
    pytest_style = "src/pkg/mod.py:7: in run\n    go()\nE   TypeError: nope"

    # When each is parsed
    a = parse_traceback(ipython)
    b = parse_traceback(pytest_style)

    # Then both give the frame and the exception
    assert (a.exception_type, a.frames[0].function) == ("KeyError", "DataFrame.__getitem__")
    assert (b.exception_type, b.exception_message, b.frames[0].file) == (
        "TypeError",
        "nope",
        "src/pkg/mod.py",
    )


def test_parse_traceback_falls_back_to_a_mentioned_exception():
    # Given a report without a traceback that names an exception
    # When it is parsed
    result = parse_traceback("Calling foo() raises a TypeError: unsupported operand")

    # Then the exception comes from the mention and there are no frames
    assert result.exception_type == "TypeError"
    assert result.exception_from == "mention"
    assert not result.has_traceback


def test_parse_traceback_ignores_prose_with_a_colon():
    # Given prose lines after a frame that look like "Word: text"
    text = '  File "a.py", line 1, in f\n    g()\nNote: this is prose\n'

    # When it is parsed
    result = parse_traceback(text)

    # Then no exception is invented
    assert result.exception_type is None


def test_project_frames_keeps_innermost_project_frames_cut_at_the_package():
    # Given frames from user code, a library and the project, installed under site-packages
    frames = [
        Frame("/home/u/app/run.py", "<module>"),
        Frame("/venv/site-packages/numpy/core/x.py", "f"),
        Frame("/home/u/django/django/db/models/query.py", "get"),
        Frame("/venv/site-packages/django/db/backends/utils.py", "execute"),
    ]

    # When project frames are selected with a limit of one
    result = project_frames(frames, {"django"}, limit=1)

    # Then only the innermost project frame is kept, with a machine-independent path
    assert result == [Frame("django/db/backends/utils.py", "execute")]


def test_project_frames_cut_at_the_first_package_directory():
    # Given a frame where a module inside the package shares a name with a package
    frames = [Frame("/usr/lib/site-packages/mesonbuild/interpreter.py", "f")]

    # When project frames are selected
    result = project_frames(frames, {"mesonbuild", "interpreter"})

    # Then the path starts at the outer package
    assert result == [Frame("mesonbuild/interpreter.py", "f")]
