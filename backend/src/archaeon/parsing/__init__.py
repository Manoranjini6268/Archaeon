"""Parser registry. Bump ``PARSER_VERSION`` when extraction output changes."""

from __future__ import annotations

from archaeon.parsing.base import ImportDef, ParseResult, RefDef, SymbolDef

PARSER_VERSION = 5
SUPPORTED_LANGUAGES = ("python", "typescript", "tsx", "javascript")


def parse(language: str, source: bytes) -> ParseResult | None:
    if language == "python":
        from archaeon.parsing.python import parse_python

        return parse_python(source)
    if language in ("typescript", "tsx"):
        from archaeon.parsing.typescript import parse_typescript

        return parse_typescript(source, tsx=language == "tsx")
    if language == "javascript":
        from archaeon.parsing.typescript import parse_javascript

        return parse_javascript(source)
    return None


__all__ = [
    "PARSER_VERSION",
    "SUPPORTED_LANGUAGES",
    "ImportDef",
    "ParseResult",
    "RefDef",
    "SymbolDef",
    "parse",
]
