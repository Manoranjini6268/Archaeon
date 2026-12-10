# ADR 0003: Symbol lineage matching

- Status: accepted
- Date: 2026-12-10

## Context

Qualified names are not identity: functions are renamed, moved between files, split and
merged. A name-only tracker loses history at every such change (on the labeled fixture
it recovers about 37% of true links). False confident links are worse than gaps,
because downstream answers would cite the wrong history.

## Decision

The matcher runs per changed file pair between a commit and each parent, in stages:

1. **Same local name** in the same file (or a Git-detected rename) with a unique pair.
2. **Exact normalized shape hash** (body tokens with identifiers and literals kept,
   whitespace and comments dropped) across all changed files: moves and renames.
3. **Scored similarity** for the remainder:
   `0.55·body + 0.15·signature + 0.15·name + 0.15·path`, where body similarity is
   RapidFuzz Indel ratio over token streams. A unique same-name pair with a highly
   similar body is treated as a confident move.
4. **Split / merge detection** when one old symbol's best matches are several new
   symbols (or vice versa); these are never high confidence.
5. **Ambiguity**: ties within a small margin are flagged and never high confidence.

Confidence is `high` at ≥ 0.90 without ambiguity, split or merge; `medium` at ≥ 0.75;
`low` otherwise. The UI and answers show the kind, score and confidence of every step.

## Consequences

On the labeled synthetic fixture (39 commits, 48 labels): high-confidence precision
1.0, recall 0.98 at any confidence, abstention on 87% of cases where a one-to-one link
would be wrong. Changes to scoring bump `MATCHER_VERSION`, which forces a rebuild.
