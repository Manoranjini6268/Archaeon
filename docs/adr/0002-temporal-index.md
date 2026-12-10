# ADR 0002: Content-addressed temporal index

- Status: accepted
- Date: 2026-12-10

## Context

Archaeon answers questions at any indexed revision. Re-parsing every file at every
commit is too slow for a laptop budget (500 commits / 50k LOC in under five minutes),
and storing a full copy of every symbol per commit is too large.

## Decision

- **Parse once per blob.** Tree-sitter output (symbols, imports, references) is stored
  per blob SHA with `PARSER_VERSION`. A blob seen at a thousand commits is parsed once.
- **Snapshots keyed by root tree SHA.** Each commit points at a snapshot; snapshots that
  repeat (reverts, merges with identical trees) are shared.
- **Symbol versions** are keyed by `(repository, path, blob symbol)`. A symbol at a
  revision is the version whose path and blob are present in that revision's snapshot;
  the query is a join, not a replay.
- **Lineage edges** link versions per (commit, parent) with a kind (identical, modified,
  renamed, moved, moved_modified, file_renamed, split, merged), a score, a confidence and
  an ambiguity flag. Merge commits get edges for every parent.
- **Generation numbers** order the DAG; author timestamps are metadata only.
- **Incremental and resumable.** Commits are ingested parents-first in transactions of
  20 with a checkpoint; a changed `INGEST_VERSION`, `PARSER_VERSION` or `MATCHER_VERSION`
  triggers a rebuild rather than mixing outputs. History beyond `max_commits` (or a
  shallow clone) becomes explicit boundary commits and is reported as truncated.

## Consequences

- Time travel is cheap; indexing cost scales with distinct blobs, not commits × files.
- Questions about history before a boundary are answered as "truncated", never guessed.
- Deleting a repository's index is a cascade on its id; the Git repository is untouched.
