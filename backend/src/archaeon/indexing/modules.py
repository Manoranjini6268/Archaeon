"""Map file paths to module names used for qualified symbol names and import resolution."""

from __future__ import annotations

_PY_SOURCE_ROOTS = ("src/", "lib/")
_TS_EXTENSIONS = (".d.ts", ".tsx", ".ts", ".mts", ".cts", ".jsx", ".js", ".mjs", ".cjs")
_TS_LIKE = ("typescript", "tsx", "javascript")


def python_module(path: str) -> str:
    stem = path
    for ext in (".pyi", ".py"):
        if stem.endswith(ext):
            stem = stem[: -len(ext)]
            break
    for root in _PY_SOURCE_ROOTS:
        if stem.startswith(root):
            stem = stem[len(root) :]
            break
    parts = [p for p in stem.split("/") if p]
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def ts_module(path: str) -> str:
    stem = path
    for ext in _TS_EXTENSIONS:
        if stem.endswith(ext):
            stem = stem[: -len(ext)]
            break
    if stem.endswith("/index"):
        stem = stem[: -len("/index")]
    return stem


def module_name(path: str, language: str | None) -> str:
    if language == "python":
        return python_module(path)
    if language in _TS_LIKE:
        return ts_module(path)
    return path


def qualified_name(path: str, language: str | None, local_name: str) -> str:
    module = module_name(path, language)
    if language in _TS_LIKE:
        return f"{module}:{local_name}"
    return f"{module}.{local_name}" if module else local_name
