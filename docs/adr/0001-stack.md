# ADR 0001: Technology stack

- Status: accepted
- Date: 2026-12-10

## Context

Archaeon must read arbitrary (possibly hostile) Git repositories without executing
anything, run entirely on a laptop, and stay installable as a single package.

## Decision

- **Python 3.11+** packaged with **uv** and **hatchling**; one installable `archaeon`
  distribution exposes the CLI, the API and the built web assets.
- **Git CLI via argument arrays**, not GitPython or pygit2. Blobs are streamed through
  one long-lived `git cat-file --batch` process. All path-bearing output uses `-z`.
  Commands run with hooks, fsmonitor, pagers and prompts disabled.
- **SQLite (WAL, FTS5)** with plain SQL and numbered migration files. No ORM. Graph
  queries use bounded recursive CTEs; a graph database is only considered if
  measurements require it.
- **Tree-sitter** via `py-tree-sitter` with per-language grammar wheels.
- **FastAPI + Pydantic v2** bound to `127.0.0.1`; **Typer** for the CLI.
- **React + TypeScript + Vite** workbench with **CodeMirror 6** (read-only views and
  merge diffs) and **Cytoscape.js** for dependency neighbourhoods. The commit DAG uses a
  dedicated lane renderer, since generic graph layouts render Git history poorly.

## Consequences

- pygit2 would be faster for some operations; we accept the CLI overhead for safety,
  portability (Windows) and alignment with Git's own rename detection. Revisit with
  profiling data.
- Plain SQL means schema changes are explicit migrations, which also makes parser and
  matcher version invalidation auditable.
