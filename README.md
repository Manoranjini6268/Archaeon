# Archaeon

A local-first software archaeology workbench. Archaeon reconstructs how a repository
evolved: symbol lineage across revisions, dependency changes, and evidence-backed
answers about why code changed — always pinned to immutable commit SHAs.

> Status: early development (project scaffolding).

## Principles

- **Read-only.** Archaeon reads the Git object store through the Git CLI with argument
  arrays. It never checks out, never runs hooks, never executes repository code.
- **SHA is identity, the DAG is chronology.** Author timestamps are metadata, not order.
- **Uncertainty is data.** Ambiguous lineage, unresolved imports and undocumented
  motivations are surfaced, not hidden.
- **Local by default.** Binds to `127.0.0.1`. Optional model providers are BYOK and
  never receive source without explicit approval.

## Layout

```
backend/   Python package `archaeon` (indexer, SQLite index, FastAPI, CLI)
web/       React + TypeScript + Vite workbench
fixtures/  Synthetic Git history generator with labeled ground truth
docs/adr/  Architecture decision records
```

## Getting started

Requires Python 3.11+, Git 2.30+, [uv](https://docs.astral.sh/uv/) and Node 20+.

```bash
cd backend
uv sync
uv run archaeon index /path/to/repo --max-commits 500
uv run archaeon commits /path/to/repo --limit 20
uv run archaeon serve            # API on http://127.0.0.1:8765
uv run pytest
```

Web workbench (development):

```bash
cd web
npm install
npm run dev                      # proxies /api to the local server
```

Generate the synthetic fixture repository:

```bash
cd backend
uv run python -m archaeon.fixtures.synth ../fixtures/out/synthetic
```
