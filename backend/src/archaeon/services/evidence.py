"""Evidence-grounded answers to historical questions.

Retrieval and the baseline answer are deterministic and work offline:

1. Identify the subject symbol (given explicitly, or named in the question).
2. Collect its lineage commits, the hunks that touched its span, and FTS hits over
   commit messages and hunks, all constrained to the revision's ancestry.
3. Extract *documented* reasons only from commit-message / PR text that states one.
   If none exists, say the motivation is undocumented instead of inventing one.

An optional model (see ``llm.py``) may rewrite the answer, but its claims must cite
evidence IDs from the retrieved set; anything else is discarded.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass, field

from archaeon.services import history
from archaeon.services.common import (
    ANCESTORS_CTE,
    BadRequest,
    RepoInfo,
    blob_permalink,
    commit_dict,
    commit_permalink,
    commit_row,
    fts_query,
    get_repo,
    resolve_revision,
    symbols_at,
    version_row,
)

REASON_RE = re.compile(
    r"\b(because|since|so that|in order to|due to|otherwise|caus(?:e|ed|es|ing)|"
    r"to (?:fix|prevent|avoid|support|allow|handle|ensure|reduce|improve|address|comply|"
    r"mitigate|guard|protect|enable|match|keep)|fix(?:es|ed)?\b|prevent(?:s|ed)?|avoid(?:s|ed)?|"
    r"regression|vulnerab\w*|security (?:fix|issue|hole|concern|reasons?)|for security|CVE-\d+|required by|needed (?:for|by)|reported in|"
    r"closes #\d+|resolves #\d+|see #\d+|issue #?\d+)",
    re.IGNORECASE,
)
SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
MAX_EVIDENCE = 12
EXCERPT_LINES = 40


@dataclass
class EvidenceItem:
    label: str  # E1, E2, …
    evidence_id: str  # stable: commit:<sha> | hunk:<sha>:<path>:<start>:<hash12> | pr:<ref>
    kind: str  # commit | hunk | pr | symbol
    commit_sha: str | None
    path: str | None
    span: dict | None
    text: str
    text_hash: str
    permalink: str | None
    why: str  # why this was retrieved
    weight: float
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "label": self.label,
            "evidence_id": self.evidence_id,
            "kind": self.kind,
            "commit_sha": self.commit_sha,
            "path": self.path,
            "span": self.span,
            "excerpt": self.text,
            "text_hash": self.text_hash,
            "permalink": self.permalink,
            "retrieved_because": self.why,
            **self.meta,
        }


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _excerpt(text: str) -> str:
    lines = text.splitlines()
    if len(lines) <= EXCERPT_LINES:
        return text
    return "\n".join(lines[:EXCERPT_LINES]) + f"\n… ({len(lines) - EXCERPT_LINES} more lines)"


class _Collector:
    def __init__(self, conn: sqlite3.Connection, repo: RepoInfo, revision: str):
        self.conn = conn
        self.repo = repo
        self.revision = revision
        self.items: dict[str, EvidenceItem] = {}

    def add_commit(self, sha: str, why: str, weight: float) -> None:
        key = f"commit:{sha}"
        if key in self.items:
            self.items[key].weight = max(self.items[key].weight, weight)
            return
        row = commit_row(self.conn, self.repo.id, sha)
        message = row["message"].strip()
        self.items[key] = EvidenceItem(
            label="",
            evidence_id=key,
            kind="commit",
            commit_sha=sha,
            path=None,
            span=None,
            text=message,
            text_hash=_hash(row["message"]),
            permalink=commit_permalink(self.repo, sha),
            why=why,
            weight=weight,
            meta={"authored_at": row["authored_at"], "author": row["author_name"]},
        )

    def add_hunk(self, hunk: sqlite3.Row, path: str, why: str, weight: float) -> None:
        key = f"hunk:{hunk['commit_sha']}:{path}:{hunk['new_start']}:{hunk['text_hash'][:12]}"
        if key in self.items:
            self.items[key].weight = max(self.items[key].weight, weight)
            return
        end = hunk["new_start"] + max(hunk["new_lines"], 1) - 1
        self.items[key] = EvidenceItem(
            label="",
            evidence_id=key,
            kind="hunk",
            commit_sha=hunk["commit_sha"],
            path=path,
            span={"start_line": hunk["new_start"], "end_line": end},
            text=_excerpt(hunk["text"]),
            text_hash=hunk["text_hash"],
            permalink=blob_permalink(self.repo, hunk["commit_sha"], path, hunk["new_start"], end),
            why=why,
            weight=weight,
            meta={"parent_sha": hunk["parent_sha"]},
        )

    def add_pr(self, ref: str, metadata: dict, commit_sha: str, weight: float) -> None:
        key = f"pr:{ref}"
        text = f"{metadata.get('title', '')}\n\n{metadata.get('body') or ''}".strip()
        self.items[key] = EvidenceItem(
            label="",
            evidence_id=key,
            kind="pr",
            commit_sha=commit_sha,
            path=None,
            span=None,
            text=_excerpt(text),
            text_hash=_hash(text),
            permalink=metadata.get("html_url"),
            why=f"pull request referenced by {commit_sha[:12]}",
            weight=weight,
            meta={"pr": ref, "merged_at": metadata.get("merged_at")},
        )

    def finalize(self, limit: int) -> list[EvidenceItem]:
        ordered = sorted(self.items.values(), key=lambda e: (-e.weight, e.evidence_id))[:limit]
        for i, item in enumerate(ordered, 1):
            item.label = f"E{i}"
        return ordered


def _hunks_for_version(
    conn: sqlite3.Connection, rid: int, commit_sha: str, path: str, start: int, end: int
) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT h.* FROM hunks h JOIN paths p ON p.id = h.path_id
        WHERE h.repository_id = ? AND h.commit_sha = ? AND p.path = ?
          AND h.new_start <= ? AND (h.new_start + MAX(h.new_lines, 1) - 1) >= ?
        ORDER BY h.new_start
        """,
        (rid, commit_sha, path, end, start),
    ).fetchall()


def _guess_subject(conn: sqlite3.Connection, rid: int, sha: str, question: str) -> int | None:
    """Pick a symbol named in the question (exact identifier match at the revision)."""
    words = set(re.findall(r"[A-Za-z_][A-Za-z0-9_.:]*", question))
    if not words:
        return None
    best: tuple[int, int] | None = None
    for row in symbols_at(conn, rid, sha):
        for candidate, score in (
            (row["qualified_name"], 3),
            (row["local_name"], 2),
            (row["name"], 1),
        ):
            if candidate in words and len(row["name"]) > 2:
                if best is None or score > best[0]:
                    best = (score, row["version_id"])
                break
    return best[1] if best else None


def reason_sentences(text: str) -> list[str]:
    out = []
    for sentence in SENTENCE_SPLIT.split(text):
        s = sentence.strip(" -*\t")
        if len(s) > 8 and REASON_RE.search(s):
            out.append(s)
    return out


def gather(
    conn: sqlite3.Connection,
    rid: int,
    question: str,
    revision: str | None = None,
    version_id: int | None = None,
    max_evidence: int = MAX_EVIDENCE,
    pr_lookup=None,
) -> dict:
    repo = get_repo(conn, rid)
    sha = resolve_revision(conn, rid, revision)
    if not question.strip():
        raise BadRequest("question is empty")
    subject_id = version_id or _guess_subject(conn, rid, sha, question)
    col = _Collector(conn, repo, sha)
    subject = None
    lineage_info = None
    introducing: list[str] = []
    lineage_commits: set[str] = set()

    if subject_id is not None:
        version_row(conn, rid, subject_id)  # existence check
        subject = history.symbol_detail(conn, rid, subject_id)
        lineage_info = history.lineage(conn, rid, subject_id)
        full = history.lineage(conn, rid, subject_id, include_identical=True)
        anc = _ancestor_set(conn, rid, sha)
        # A version is a meaningful change unless it only arrived through 'identical'
        # edges (the symbol was untouched while something else in its file changed).
        incoming: dict[int, set[str]] = {}
        for edge in full["edges"]:
            incoming.setdefault(edge["to_version"], set()).add(edge["kind"])
        for node in full["nodes"]:
            first = node["first_commit"]
            kinds = incoming.get(node["version_id"], set())
            if first not in anc or (kinds and kinds <= {"identical"}):
                continue
            if node["origin"] == "truncated":
                # First seen at a history boundary: that commit did not change it.
                continue
            is_origin = node["origin"] == "introduced"
            lineage_commits.add(first)
            if is_origin:
                introducing.append(first)
            weight = 10.0 if is_origin else 6.0
            why = (
                "commit that introduced the symbol"
                if is_origin
                else "commit that changed the symbol"
            )
            col.add_commit(first, why, weight)
            span = node["span"]
            for h in _hunks_for_version(
                conn, rid, first, node["path"], span["start_line"], span["end_line"]
            ):
                col.add_hunk(h, node["path"], f"diff touching {node['qualified_name']}", weight - 1)
        for edge in lineage_info["edges"]:
            if edge["commit"]["sha"] in anc and edge["kind"] != "identical":
                lineage_commits.add(edge["commit"]["sha"])
                col.add_commit(edge["commit"]["sha"], f"lineage step: {edge['kind']}", 5.0)

    # Free-text retrieval over messages and hunks.
    match = fts_query(question)
    if match:
        params = {"rid": rid, "rev": sha, "q": match}
        for i, r in enumerate(
            conn.execute(
                ANCESTORS_CTE
                + """SELECT f.sha FROM commits_fts f WHERE commits_fts MATCH :q AND f.repository_id = :rid
                     AND f.sha IN (SELECT sha FROM anc) ORDER BY bm25(commits_fts) LIMIT 8""",
                params,
            )
        ):
            col.add_commit(r[0], "commit message matches the question", 3.0 - i * 0.2)
        for i, h in enumerate(
            conn.execute(
                ANCESTORS_CTE
                + """SELECT h.*, f.path AS fpath FROM hunks_fts f JOIN hunks h ON h.id = f.hunk_id
                     WHERE hunks_fts MATCH :q AND f.repository_id = :rid
                       AND h.commit_sha IN (SELECT sha FROM anc)
                     ORDER BY bm25(hunks_fts, 0, 0, 1.0, 1.0) LIMIT 8""",
                params,
            )
        ):
            col.add_hunk(h, h["fpath"], "diff text matches the question", 2.5 - i * 0.2)

    # Optional PR metadata for retrieved commits.
    if pr_lookup is not None:
        for item in list(col.items.values()):
            if item.kind == "commit" and item.commit_sha:
                for ref, meta in pr_lookup(item.commit_sha, item.text):
                    col.add_pr(ref, meta, item.commit_sha, item.weight + 0.5)

    evidence = col.finalize(max_evidence)
    return {
        "repository": repo,
        "revision": sha,
        "subject": subject,
        "lineage": lineage_info,
        "introducing_commits": introducing,
        "lineage_commits": sorted(lineage_commits),
        "merge_commits": _merge_commits(conn, rid, lineage_commits),
        "evidence": evidence,
    }


def _ancestor_set(conn: sqlite3.Connection, rid: int, sha: str) -> set[str]:
    return {
        r[0] for r in conn.execute(ANCESTORS_CTE + "SELECT sha FROM anc", {"rev": sha, "rid": rid})
    }


_FACT_INTENT = re.compile(r"^\s*(who|when|which commit|what commit)\b", re.I)
_INTRO_INTENT = re.compile(r"\b(introduc\w*|creat\w*|first|origin\w*|exist\w*|written)\b", re.I)


def _merge_commits(conn: sqlite3.Connection, rid: int, shas: set[str]) -> list[str]:
    if not shas:
        return []
    marks = ",".join("?" * len(shas))
    return [
        r[0]
        for r in conn.execute(
            f"SELECT child_sha FROM commit_parents WHERE repository_id = ? AND child_sha IN ({marks}) "
            "GROUP BY child_sha HAVING COUNT(*) > 1",
            (rid, *shas),
        )
    ]


def _stem(term: str) -> str:
    """Crude suffix stripping so "capped" matches "cap" and "renamed" matches "rename"."""
    for suffix in ("ing", "ed", "es", "s"):
        if term.endswith(suffix) and len(term) - len(suffix) >= 3:
            term = term[: -len(suffix)]
            break
    if len(term) >= 4 and term[-1] == term[-2] and term[-1] not in "sl":
        term = term[:-1]
    return term


def _focus_commit(question: str, gathered: dict, candidates: list[EvidenceItem]) -> str | None:
    """The commit the question is most likely about.

    Scored by overlap between question terms and each candidate commit's evidence text
    (message, PR and the diffs retrieved for it); ties prefer the introducing commit for
    "why was X introduced/created" questions and the latest change otherwise.
    """
    shas = list(dict.fromkeys(e.commit_sha for e in candidates if e.commit_sha))
    if not shas:
        return None
    terms = {_stem(t.strip('"*').lower()) for t in (fts_query(question) or "").split(" OR ") if t}
    terms.discard("")
    merges = set(gathered.get("merge_commits", []))
    generation: dict[str, int] = {}
    lineage = gathered.get("lineage") or {}
    for node in lineage.get("nodes", []):
        info = node.get("first_commit_info") or {}
        generation[node["first_commit"]] = info.get("generation", 0)
    for edge in lineage.get("edges", []):
        generation[edge["commit"]["sha"]] = edge["commit"]["generation"]
    messages: dict[str, str] = {}
    diffs: dict[str, str] = {}
    for item in gathered["evidence"]:
        if item.commit_sha not in shas:
            continue
        bucket = diffs if item.kind == "hunk" else messages
        bucket[item.commit_sha] = bucket.get(item.commit_sha, "") + "\n" + item.text.lower()
    # Terms found in many candidate commits discriminate less (inverse document frequency).
    df = {
        t: sum(1 for sha in shas if t in messages.get(sha, "") or t in diffs.get(sha, ""))
        for t in terms
    }
    weights = {e.commit_sha: e.weight for e in candidates}
    intro = set(gathered["introducing_commits"])
    wants_origin = bool(_INTRO_INTENT.search(question))
    # Merge commits integrate changes made elsewhere; their reasons live in the merged commits.
    non_merge = [s for s in shas if s not in merges] or shas
    latest = max(non_merge, key=lambda s: generation.get(s, 0))

    def score(sha: str) -> tuple[float, float]:
        overlap = 0.0
        for t in terms:
            if not df[t]:
                continue
            if t in messages.get(sha, ""):
                overlap += 1.0 / df[t]
            elif t in diffs.get(sha, ""):
                overlap += 0.5 / df[t]
        bonus = (
            0.5 if (wants_origin and sha in intro) or (not wants_origin and sha == latest) else 0.0
        )
        if sha in merges:
            overlap *= 0.5
        return (overlap + bonus, weights.get(sha, 0.0))

    return max(shas, key=score)


def deterministic_answer(question: str, gathered: dict) -> dict:
    evidence: list[EvidenceItem] = gathered["evidence"]
    subject = gathered["subject"]
    repo: RepoInfo = gathered["repository"]
    claims: list[dict] = []
    by_commit = {e.commit_sha: e for e in evidence if e.kind == "commit"}

    if not evidence:
        return {
            "status": "no_evidence",
            "answer": "No indexed history matches this question at the selected revision.",
            "claims": [],
            "uncertainty": ["Nothing in the indexed commits, diffs or symbols matched."],
        }

    introducing = [c for c in gathered["introducing_commits"] if c in by_commit]
    if subject and introducing:
        intro = by_commit[introducing[0]]
        claims.append(
            {
                "text": f"{subject['qualified_name']} first appears in commit {intro.commit_sha[:12]} "
                f'("{intro.text.splitlines()[0]}").',
                "evidence": [intro.label],
                "kind": "observed",
            }
        )
    elif subject and gathered["lineage"] and gathered["lineage"]["truncated"]:
        claims.append(
            {
                "text": f"The origin of {subject['qualified_name']} is before the indexed history "
                "range; lineage is truncated.",
                "evidence": [],
                "kind": "observed",
            }
        )

    changes = [
        e
        for e in (gathered["lineage"] or {}).get("edges", [])
        if e["kind"] not in ("identical",) and e["commit"]["sha"] in by_commit
    ]
    for edge in changes[:4]:
        item = by_commit[edge["commit"]["sha"]]
        claims.append(
            {
                "text": f"Lineage step '{edge['kind']}' in {item.commit_sha[:12]} "
                f"(confidence {edge['confidence']}, score {edge['score']:.2f}).",
                "evidence": [item.label],
                "kind": "observed",
            }
        )

    # Documented reasons come only from commits (and their PRs) in the subject's own
    # lineage; without a subject, from commit/PR evidence that matched the question.
    lineage_commits = set(gathered["lineage_commits"])
    candidates = [
        e
        for e in evidence
        if e.kind in ("commit", "pr") and (not subject or e.commit_sha in lineage_commits)
    ]
    focus = _focus_commit(question, gathered, candidates)
    focus_reasons: list[dict] = []
    context_reasons: list[dict] = []
    for item in sorted(candidates, key=lambda e: -e.weight):
        for sentence in reason_sentences(item.text)[:2]:
            claim = {"text": sentence, "evidence": [item.label], "kind": "documented"}
            if item.commit_sha == focus:
                focus_reasons.append(claim)
            elif len(context_reasons) < 2:
                claim["text"] = f"(for an earlier change, {item.commit_sha[:12]}) {sentence}"
                claim["scope"] = "context"
                context_reasons.append(claim)

    uncertainty: list[str] = []
    focus_item = by_commit.get(focus) if focus else None
    focus_desc = (
        f'the change in {focus[:12]} ("{focus_item.text.splitlines()[0]}")'
        if focus and focus_item
        else "this change"
    )
    if focus_reasons:
        status = "documented"
        lead = f"The history documents a reason for {focus_desc}"
    else:
        status = "undocumented"
        lead = f"The motivation for {focus_desc} is undocumented in the indexed history"
        uncertainty.append(
            "The cited commit and diffs show what changed, but do not state why. "
            "Any explanation beyond them would be inference."
        )
    claims.extend(focus_reasons)
    claims.extend(context_reasons)
    if focus_item is not None and _FACT_INTENT.search(question):
        # "Who/when" questions are answered from commit metadata first; the motivation
        # status still reflects whether a reason was recorded.
        subject_line = focus_item.text.splitlines()[0] if focus_item.text else ""
        fact = (
            f'The change in {focus[:12]} ("{subject_line}") was authored by '
            f"{focus_item.meta.get('author') or 'an unknown author'} on "
            f"{(focus_item.meta.get('authored_at') or '')[:10] or 'an unknown date'}"
        )
        claims.insert(0, {"text": fact + ".", "evidence": [focus_item.label], "kind": "observed"})
        lead = fact + (
            "; the reason it records is cited below"
            if focus_reasons
            else "; no reason for it is recorded in the indexed history"
        )
    if gathered["lineage"] and any(e["ambiguous"] for e in gathered["lineage"]["edges"]):
        uncertainty.append(
            "Some lineage links are ambiguous; alternatives are listed in the lineage view."
        )
    if gathered["lineage"] and gathered["lineage"]["truncated"]:
        uncertainty.append(
            "History is truncated at a boundary commit; earlier changes are not indexed."
        )
    if repo.is_shallow:
        uncertainty.append("The repository is a shallow clone.")

    parts = [lead + "."]
    for c in claims:
        refs = "".join(f" [{label}]" for label in c["evidence"])
        prefix = "Reason: " if c["kind"] == "documented" else ""
        parts.append(f"- {prefix}{c['text']}{refs}")
    return {
        "status": status,
        "answer": "\n".join(parts),
        "claims": claims,
        "uncertainty": uncertainty,
    }


def validate_claims(
    claims: list[dict], evidence: list[EvidenceItem]
) -> tuple[list[dict], list[str]]:
    """Keep only claims whose citations all exist; downgrade unsupported 'documented' claims."""
    labels = {e.label: e for e in evidence}
    kept, problems = [], []
    for claim in claims:
        cites = [c for c in claim.get("evidence", []) if isinstance(c, str)]
        missing = [c for c in cites if c not in labels]
        if not cites or missing:
            problems.append(
                f"dropped claim with missing/invalid citations: {claim.get('text', '')[:80]!r}"
            )
            continue
        kind = claim.get("kind", "inferred")
        if kind == "documented" and not any(
            labels[c].kind in ("commit", "pr") and reason_sentences(labels[c].text) for c in cites
        ):
            kind = "inferred"
            problems.append("downgraded a 'documented' claim whose citations state no reason")
        kept.append({"text": str(claim.get("text", "")), "evidence": cites, "kind": kind})
    return kept, problems


def answer_question(
    conn: sqlite3.Connection,
    rid: int,
    question: str,
    revision: str | None = None,
    version_id: int | None = None,
    model: dict | None = None,
    pr_lookup=None,
) -> dict:
    gathered = gather(conn, rid, question, revision, version_id, pr_lookup=pr_lookup)
    result = deterministic_answer(question, gathered)
    result["synthesizer"] = {"type": "deterministic"}
    if model and model.get("enabled") and gathered["evidence"]:
        from archaeon.services.llm import synthesize

        synthesized = synthesize(question, gathered, result, model)
        if synthesized.get("ok"):
            claims, problems = validate_claims(synthesized["claims"], gathered["evidence"])
            if claims or synthesized.get("abstain"):
                result = {
                    "status": result["status"],
                    "answer": synthesized["answer"],
                    "claims": claims,
                    "uncertainty": result["uncertainty"] + synthesized.get("uncertainty", []),
                    "deterministic_answer": result["answer"],
                }
            result["synthesizer"] = {
                "type": synthesized["provider"],
                "model": synthesized["model"],
                "validation": problems,
                "usage": synthesized.get("usage"),
                "trace_id": synthesized.get("trace_id"),
            }
        else:
            result["synthesizer"] = {
                "type": "deterministic",
                "fallback_reason": synthesized.get("error"),
                "trace_id": synthesized.get("trace_id"),
            }
    repo: RepoInfo = gathered["repository"]
    return {
        "question": question,
        "repository": {
            "id": repo.id,
            "name": repo.name,
            "origin": repo.origin,
            "fingerprint": repo.fingerprint,
        },
        "revision": commit_dict(repo, commit_row(conn, rid, gathered["revision"])),
        "subject": gathered["subject"],
        **result,
        "evidence": [e.to_dict() for e in gathered["evidence"]],
    }
