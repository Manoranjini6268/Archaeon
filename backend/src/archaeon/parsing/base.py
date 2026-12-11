"""Language-neutral parse output and shared helpers."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator
from dataclasses import dataclass, field

from tree_sitter import Node

MAX_TOKENS = 4000
_WS_RE = re.compile(r"\s+")


@dataclass(slots=True)
class SymbolDef:
    local_name: str  # e.g. "Class.method"
    name: str
    kind: str  # function | method | class
    parent_name: str | None
    start_line: int  # 1-based, inclusive
    end_line: int
    start_byte: int
    end_byte: int
    signature: str
    docstring: str | None
    body_hash: str
    shape_hash: str
    tokens: list[str]
    has_error: bool


@dataclass(slots=True)
class ImportDef:
    module: str
    level: int
    name: str | None
    alias: str | None
    line: int
    scope: str | None


@dataclass(slots=True)
class RefDef:
    scope: str | None
    target: str
    kind: str  # call | inherits | decorates | uses
    line: int
    start_col: int
    end_line: int
    end_col: int


@dataclass(slots=True)
class ParseResult:
    symbols: list[SymbolDef] = field(default_factory=list)
    imports: list[ImportDef] = field(default_factory=list)
    refs: list[RefDef] = field(default_factory=list)
    error_count: int = 0

    @property
    def status(self) -> str:
        return "partial" if self.error_count else "ok"


def sha1(data: bytes) -> str:
    return hashlib.sha1(data, usedforsecurity=False).hexdigest()


def text(node: Node | None, source: bytes) -> str:
    if node is None:
        return ""
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def squash(value: str, limit: int = 400) -> str:
    value = _WS_RE.sub(" ", value).strip()
    return value if len(value) <= limit else value[: limit - 1] + "…"


def walk(node: Node) -> Iterator[Node]:
    """Pre-order traversal without recursion."""
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.children))


def count_errors(root: Node) -> int:
    if not root.has_error:
        return 0
    return sum(1 for n in walk(root) if n.is_error or n.is_missing)


def leaf_tokens(node: Node, source: bytes, comment_types: frozenset[str]) -> list[str]:
    tokens: list[str] = []
    for n in walk(node):
        if n.type in comment_types:
            continue
        if n.child_count == 0:
            value = text(n, source).strip()
            if value:
                tokens.append(value)
                if len(tokens) >= MAX_TOKENS:
                    break
    return tokens


def shape_hash(tokens: list[str], own_name: str) -> str:
    normalized = ["<self>" if t == own_name else t for t in tokens]
    return sha1("\x1f".join(normalized).encode("utf-8"))
