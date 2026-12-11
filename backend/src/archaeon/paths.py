"""Path classification: safety checks, ignore rules and language detection.

Archaeon never writes repository paths to disk, but paths are displayed, exported and
used as identifiers, so hostile names (traversal, control characters, ``.git``
components, Windows device names) are flagged and excluded from indexing.
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Iterable

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_WINDOWS_DEVICE_RE = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$", re.IGNORECASE)

# Credentials and secrets are ignored by default (PRD §10).
DEFAULT_IGNORES: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "id_rsa*",
    "id_ed25519*",
    "*.keystore",
    "credentials*.json",
    "secrets.*",
    ".npmrc",
    ".pypirc",
    "node_modules/*",
    "*/node_modules/*",
    "vendor/*",
    "*.min.js",
)

LANGUAGE_BY_EXTENSION: dict[str, str] = {
    ".py": "python",
    ".pyi": "python",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".mts": "typescript",
    ".cts": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
}

SYMLINK_MODE = "120000"
GITLINK_MODE = "160000"


def unsafe_reason(path: str) -> str | None:
    """Return why ``path`` is unsafe, or ``None`` if it is acceptable."""
    if not path:
        return "empty path"
    if "�" in path:
        return "not valid UTF-8"
    if _CONTROL_RE.search(path):
        return "control character in path"
    if "\\" in path:
        return "backslash in path"
    if path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        return "absolute path"
    for part in path.split("/"):
        if part in ("", ".", ".."):
            return "empty or relative path component"
        if part.lower() == ".git" or part.lower().startswith(".git~"):
            return ".git path component"
        if _WINDOWS_DEVICE_RE.match(part):
            return "reserved device name"
        if part.endswith((" ", ".")):
            return "trailing space or dot in component"
    return None


def is_ignored(path: str, patterns: Iterable[str] = DEFAULT_IGNORES) -> bool:
    name = path.rsplit("/", 1)[-1]
    for pattern in patterns:
        if fnmatch.fnmatchcase(path, pattern) or fnmatch.fnmatchcase(name, pattern):
            return True
    return False


def detect_language(path: str) -> str | None:
    dot = path.rfind(".")
    if dot <= path.rfind("/"):
        return None
    return LANGUAGE_BY_EXTENSION.get(path[dot:].lower())


def looks_binary(data: bytes) -> bool:
    return b"\x00" in data[:8000]
