"""Remove personal data from bug text and normalise exception messages.

scrub_pii keeps the text readable and only swaps out what identifies a person or
grants access: e-mails, @mentions, user names in home paths, sign-off lines,
tokens and secrets. Free-form personal names inside prose cannot be found
reliably with patterns and are not removed.

normalize_message is stricter and is meant for exception messages only: it also
replaces ids, numbers, paths and addresses, so the same error from two machines
gives the same string.
"""

import re

_TOKENS = [
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{40,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}(?![0-9A-Z])"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}"),
    re.compile(r"\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,}"),
]
_BEARER = re.compile(r"(?i)\b(bearer|token)\s+[A-Za-z0-9._~+/-]{20,}=*")
_SECRET_ASSIGN = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|api[_-]?key|access[_-]?key|auth[_-]?token)"
    r"(\s*[:=]\s*)(['\"]?)[^\s'\"]{4,}\3"
)
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
_HOME = re.compile(r"(/Users/|/home/|[A-Za-z]:\\Users\\|[A-Za-z]:/Users/)([^/\\\s\"':]+)")
_SIGN_OFF = re.compile(
    r"(?im)^(\s*(?:signed-off-by|co-authored-by|reported-by|reviewed-by|author|cc)\s*:).*$"
)
_MENTION = re.compile(r"(?<![\w@./`)\]-])@([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))(?![\w(-]|\.\w)")


def _replace_mention(match: re.Match) -> str:
    line_start = match.string.rfind("\n", 0, match.start()) + 1
    if not match.string[line_start : match.start()].strip():
        return match.group(0)  # a decorator at the start of a line, not a person
    return "@<user>"


def scrub_pii(text: str) -> str:
    """Replace e-mails, @mentions, home-dir user names, sign-offs and secrets."""
    if not text:
        return ""
    for pattern in _TOKENS:
        text = pattern.sub("<token>", text)
    text = _BEARER.sub(r"\1 <token>", text)
    text = _SECRET_ASSIGN.sub(r"\1\2<secret>", text)
    text = _SIGN_OFF.sub(r"\1 <user>", text)
    text = _EMAIL.sub("<email>", text)
    text = _HOME.sub(r"\1<user>", text)
    return _MENTION.sub(_replace_mention, text)


_URL = re.compile(r"\b(?:https?|ftp|file)://\S+")
_PATH = re.compile(
    r"(?:[A-Za-z]:[\\/]|~[\\/]|(?<![\w>])\.{0,2}/)[^\s'\"(),:;]+"  # absolute or ./relative
    r"|\b[\w.-]+(?:[\\/][\w.<>-]+)+\.\w{1,5}\b"  # relative path ending in a file name
)
_IP = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")
_UUID = re.compile(r"\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b")
_ADDR = re.compile(r"\b0x[0-9a-fA-F]+\b")
_HEX_ID = re.compile(r"\b(?=[0-9a-fA-F]*\d)(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{8,}\b")
_NUMBER = re.compile(r"(?<![\w<.])[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?(?![\w>])")
_SPACES = re.compile(r"\s+")

MESSAGE_MAX_CHARS = 300


def normalize_message(message: str) -> str:
    """Exception message without URLs, paths, IPs, ids, addresses and numbers."""
    text = scrub_pii(message or "")
    text = _URL.sub("<url>", text)
    text = _PATH.sub("<path>", text)
    text = _IP.sub("<ip>", text)
    text = _UUID.sub("<id>", text)
    text = _ADDR.sub("<addr>", text)
    text = _HEX_ID.sub("<id>", text)
    text = _NUMBER.sub("<num>", text)
    text = _SPACES.sub(" ", text).strip()
    return text[:MESSAGE_MAX_CHARS]
