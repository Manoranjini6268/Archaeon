# ADR 0004: Evidence-grounded answers and optional models

- Status: accepted
- Date: 2026-12-10

## Context

"Why did this change?" is the question users care most about, and the one where a
fluent but unsupported answer does the most damage. Many changes have no recorded
reason at all.

## Decision

- **Retrieval is deterministic**: the subject's lineage commits, their diff hunks,
  FTS5 matches over commits, hunks and symbols constrained to the revision's ancestry,
  and optionally cached pull-request metadata. Every item gets a label, a content hash,
  a permalink and a "retrieved because" note.
- **Reasons are only taken from the subject's own lineage** (or, without a subject, from
  commits that matched the question), from sentences that state a cause. The answer
  focuses on the change the question is about, preferring the commit that made a
  change over a merge that brought it in.
- **Undocumented is an answer.** When no cited text states a reason, the status is
  `undocumented` and the answer says so instead of inferring one.
- **Models are optional and constrained.** An OpenAI model can rewrite the answer from
  the same evidence only. Sending evidence requires an explicit `allow_remote`; the key
  is read from the environment or a named `.env` file at request time and never stored; evidence is marked untrusted in the prompt; the output must
  follow a JSON schema; claims citing unknown labels are dropped; any failure falls
  back to the deterministic answer.

## Consequences

Answers are reproducible and auditable, and can be exported as JSON or Markdown
dossiers. Evidence Recall@5 is 1.0 on the fixture (git-log-grep baseline 0.97), and the
documented-versus-undocumented call is correct for every fixture question.
