"""Find the Python traceback in a bug report and pull out exception and frames.

Frame formats understood:
- CPython:     File "path/x.py", line 12, in func
- IPython 8+:  File ~/path/x.py:12, in func(...)
- old IPython: path/x.py in func(args)
- pytest:      path/x.py:12: in func

When a report holds several tracebacks, the first one is used, and for chained
exceptions ("During handling of the above exception ...") its last part, which
is the exception the user actually saw.
"""

import re
from dataclasses import dataclass, field

_FRAME_PATTERNS = [
    re.compile(
        r'^(?P<indent>\s*)File "(?P<file>[^"]+)", line (?P<line>\d+)(?:, in (?P<func>\S+))?'
    ),
    re.compile(
        r"^(?P<indent>\s*)File (?P<file>[^\s\"]+\.pyx?):(?P<line>\d+), in (?P<func>[\w.<>]+)"
    ),
    re.compile(r"^(?P<indent>\s*)(?P<file>[^\s\"]+\.pyx?) in (?P<func>[\w.<>]+)\("),
    re.compile(r"^(?P<indent>\s*)(?P<file>[^\s\"]+\.pyx?):(?P<line>\d+): in (?P<func>[\w.<>]+)"),
]
_HEADER = re.compile(r"Traceback \((?:most recent call last|innermost last)\)")
_CHAIN = re.compile(
    r"During handling of the above exception|The above exception was the direct cause"
)
# "ValueError: msg", "django.core.exceptions.FieldError: msg", "E   KeyError: 'x'", "StopIteration"
_EXCEPTION_LINE = re.compile(
    r"^(?P<indent>\s*)(?:E\s+)?(?P<type>(?:[A-Za-z_]\w*\.)*[A-Z]\w*)(?::\s?(?P<msg>.*))?\s*$"
)
_EXCEPTION_SUFFIX = re.compile(
    r"(Error|Exception|Warning|Exit|Interrupt|Iteration|Failure|Fault|DoesNotExist|"
    r"MultipleObjectsReturned|ImproperlyConfigured|Invalid\w*)$"
)
_MENTION = re.compile(
    r"\b(?P<type>(?:[a-z_]\w*\.)*[A-Z]\w*(?:Error|Exception|Warning))\b(?::[ \t]*(?P<msg>[^\n]+))?"
)


@dataclass(frozen=True)
class Frame:
    file: str
    function: str
    line: int | None = None


@dataclass
class ParsedTraceback:
    exception_type: str | None = None
    exception_message: str = ""
    frames: list[Frame] = field(default_factory=list)
    # "traceback" when found after frames, "mention" when only named in the text.
    exception_from: str | None = None

    @property
    def has_traceback(self) -> bool:
        return bool(self.frames)


def _match_frame(line: str) -> tuple[Frame, int] | None:
    for pattern in _FRAME_PATTERNS:
        m = pattern.match(line)
        if m:
            raw_line = m.groupdict().get("line")
            frame = Frame(
                file=m["file"].replace("\\", "/"),
                function=m["func"] or "<module>",
                line=int(raw_line) if raw_line else None,
            )
            return frame, len(m["indent"].expandtabs())
    return None


def _match_exception(line: str, frame_indent: int) -> tuple[str, str] | None:
    m = _EXCEPTION_LINE.match(line)
    if not m or len(m["indent"].expandtabs()) > frame_indent:
        return None
    name = m["type"]
    if m["msg"] is None and not _EXCEPTION_SUFFIX.search(name):
        return None
    if m["msg"] is not None and "." not in name and not _EXCEPTION_SUFFIX.search(name):
        # "Note: ..." or "Output: ..." are prose, not exceptions.
        return None
    return name, (m["msg"] or "").strip()


@dataclass
class _Block:
    frames: list[Frame]
    exception: tuple[str, str] | None
    start: int
    end: int


def _blocks(lines: list[str]) -> list[_Block]:
    blocks: list[_Block] = []
    frames: list[Frame] = []
    indent = 0
    start = 0
    for i, line in enumerate(lines):
        if _HEADER.search(line):
            if frames:
                blocks.append(_Block(frames, None, start, i))
            frames, start = [], i
            continue
        found = _match_frame(line)
        if found:
            if not frames:
                start = i
            frames.append(found[0])
            indent = found[1]
            continue
        if frames:
            exception = _match_exception(line, indent)
            if exception:
                blocks.append(_Block(frames, exception, start, i))
                frames = []
    if frames:
        blocks.append(_Block(frames, None, start, len(lines)))
    return blocks


def parse_traceback(text: str) -> ParsedTraceback:
    """Exception type, raw message and frames (outermost first) from a bug report."""
    lines = (text or "").splitlines()
    blocks = _blocks(lines)
    if blocks:
        chosen = blocks[0]
        for nxt in blocks[1:]:
            between = "\n".join(lines[chosen.end : nxt.start + 1])
            if not _CHAIN.search(between):
                break
            chosen = nxt
        result = ParsedTraceback(frames=chosen.frames)
        if chosen.exception:
            result.exception_type, result.exception_message = chosen.exception
            result.exception_from = "traceback"
            return result
    else:
        result = ParsedTraceback()
    m = _MENTION.search(text or "")
    if m:
        result.exception_type = m["type"]
        result.exception_message = (m["msg"] or "").strip()
        result.exception_from = "mention"
    return result


def project_frames(frames: list[Frame], packages: set[str], limit: int = 5) -> list[Frame]:
    """The innermost `limit` frames that belong to the project itself.

    A frame is project code when its path has a directory (or module file) named
    after one of the project's top-level packages, e.g. ".../django/db/models/query.py".
    That holds even inside site-packages, where an installed project lives.
    The path is cut at the first such directory, so frames from different machines match.
    """
    selected: list[Frame] = []
    for frame in frames:
        parts = frame.file.split("/")
        start = None
        for i, part in enumerate(parts):
            is_file = i == len(parts) - 1
            if (part in packages and not is_file) or (
                is_file and part.endswith(".py") and part[:-3] in packages
            ):
                start = i
                break
        if start is not None:
            # A checkout of the repo: ".../django/django/db/x.py" -> "django/db/x.py".
            while start + 2 < len(parts) and parts[start + 1] == parts[start]:
                start += 1
            selected.append(Frame("/".join(parts[start:]), frame.function, frame.line))
    return selected[-limit:]
