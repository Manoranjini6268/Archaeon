"""What a branch does, written up from its own commits and changes.

The summary compares the branch with its merge base on the target branch (``base...head``)
and turns the result into the Evidence desk's answer shape: claims that cite numbered
evidence (the branch's commits and its changed symbols), plus a ready-to-paste pull-request
description. It is deterministic and works offline; an optional model may rewrite it under
the same citation rules as question answers.
"""

from __future__ import annotations

import sqlite3

from archaeon.services import compare as compare_svc
from archaeon.services.common import commit_dict, commit_row, get_repo
from archaeon.services.evidence import (
    EvidenceItem,
    _excerpt,
    _hash,
    reason_sentences,
    validate_claims,
)

MAX_COMMIT_EVIDENCE = 20
MAX_SYMBOL_EVIDENCE = 20
MAX_DESCRIPTION_ITEMS = 25


def _branch_name(conn: sqlite3.Connection, rid: int, rev: str, sha: str) -> str:
    """A readable name for ``rev``: the branch it names, or a branch pointing at ``sha``
    (the workbench passes SHAs), else the short SHA."""
    if not sha.startswith(rev.lower()):
        return rev.removeprefix("refs/heads/").removeprefix("refs/remotes/")
    rows = conn.execute(
        "SELECT name FROM refs WHERE repository_id = ? AND sha = ? "
        "ORDER BY name NOT LIKE 'refs/heads/%', name NOT LIKE 'refs/remotes/%', name",
        (rid, sha),
    ).fetchall()
    for (name,) in rows:
        if name.startswith(("refs/heads/", "refs/remotes/")):
            return name.removeprefix("refs/heads/").removeprefix("refs/remotes/")
    return sha[:12]


def _evidence(cmp: dict) -> tuple[list[EvidenceItem], dict[str, str], dict[str, str]]:
    """Evidence items for the branch's commits (oldest first) and changed symbols."""
    items: list[EvidenceItem] = []
    by_commit: dict[str, str] = {}
    by_symbol: dict[str, str] = {}

    def add(item: EvidenceItem) -> str:
        item.label = f"E{len(items) + 1}"
        items.append(item)
        return item.label

    for c in reversed(cmp["commits"][:MAX_COMMIT_EVIDENCE]):
        text = c["message"].strip()
        by_commit[c["sha"]] = add(
            EvidenceItem(
                label="",
                evidence_id=f"commit:{c['sha']}",
                kind="commit",
                commit_sha=c["sha"],
                path=None,
                span=None,
                text=text,
                text_hash=_hash(text),
                permalink=c["permalink"],
                why="commit on the branch",
                weight=1.0,
                meta={"authored_at": c["authored_at"], "author": c["author_name"]},
            )
        )

    head = cmp["head"]["sha"]
    symbols: list[tuple[str, dict, str]] = [
        *(("added", s, s.get("signature") or s["qualified_name"]) for s in cmp["added"]),
        *(
            (c["status"], c["head"], c.get("diff") or c["head"]["qualified_name"])
            for c in cmp["changed"]
        ),
        *(("removed", s, s.get("signature") or s["qualified_name"]) for s in cmp["removed"]),
    ]
    for status, sym, text in symbols[:MAX_SYMBOL_EVIDENCE]:
        sha = cmp["diff_base"]["sha"] if status == "removed" else head
        text = _excerpt(text)
        by_symbol[f"{status}:{sym['qualified_name']}"] = add(
            EvidenceItem(
                label="",
                evidence_id=f"symbol:{sha}:{sym['path']}:{sym['qualified_name']}",
                kind="symbol",
                commit_sha=sha,
                path=sym["path"],
                span=sym["span"],
                text=text,
                text_hash=_hash(text),
                permalink=sym["permalink"],
                why=f"{status.replace('_', ' ')} on the branch",
                weight=0.8,
                meta={"status": status},
            )
        )
    return items, by_commit, by_symbol


def _claims(cmp: dict, by_commit: dict[str, str], by_symbol: dict[str, str]) -> list[dict]:
    claims: list[dict] = []
    commits = list(reversed(cmp["commits"]))
    cited = [by_commit[c["sha"]] for c in commits if c["sha"] in by_commit]
    if commits:
        claims.append(
            {
                "text": f"The branch adds {cmp['ahead']} commit(s) on top of the merge base "
                f"{cmp['diff_base']['sha'][:12]}, changing {len(cmp['file_changes'])} file(s).",
                "evidence": cited[:6],
                "kind": "observed",
            }
        )
    for c in commits:
        label = by_commit.get(c["sha"])
        if not label:
            continue
        reasons = reason_sentences(c["message"])
        if reasons:
            # The reason is often the subject line itself; don't repeat it.
            reason = reasons[0]
            text = reason if c["subject"] in reason else f"{c['subject']}: {reason}"
            claims.append({"text": text, "evidence": [label], "kind": "documented"})
        else:
            claims.append({"text": c["subject"], "evidence": [label], "kind": "observed"})
    verbs = {
        "added": "Adds",
        "removed": "Removes",
        "modified": "Changes",
        "reformatted": "Reformats",
        "moved": "Moves",
        "moved_modified": "Moves and changes",
        "renamed": "Renames",
        "file_renamed": "Moves the file of",
    }
    for key, label in by_symbol.items():
        status, name = key.split(":", 1)
        claims.append(
            {
                "text": f"{verbs.get(status, status.capitalize())} `{name}`.",
                "evidence": [label],
                "kind": "observed",
            }
        )
    return claims


def _uncertainty(cmp: dict, by_commit: dict[str, str], undocumented: bool) -> list[str]:
    notes: list[str] = []
    if cmp["commits_truncated"] or len(cmp["commits"]) > len(by_commit):
        notes.append(
            f"Only the newest {len(by_commit)} of {cmp['commits_between']} commits are cited."
        )
    if undocumented:
        notes.append("No commit message on the branch states why the change was made.")
    if cmp["behind"]:
        notes.append(
            f"The target branch has {cmp['behind']} commit(s) the branch does not; they are "
            "not part of this summary and may conflict."
        )
    unparsed = [
        fc["new_path"] or fc["old_path"]
        for fc in cmp["file_changes"]
        if not any(
            (s["path"] == (fc["new_path"] or fc["old_path"]))
            for s in [*cmp["added"], *cmp["removed"], *(c["head"] for c in cmp["changed"])]
        )
    ]
    if unparsed:
        notes.append(
            f"{len(unparsed)} changed file(s) have no symbol-level changes (for example "
            "configuration, data or imports only); read their file diffs."
        )
    return notes


def pr_description(cmp: dict, base_name: str, head_name: str) -> str:
    """A Markdown pull-request description with links back to the code."""

    def link(text: str, url: str | None) -> str:
        return f"[{text}]({url})" if url else text

    review = cmp.get("review") or {}
    lines = [f"## {head_name} → {base_name}", "", "### Summary", ""]
    commits = list(reversed(cmp["commits"]))
    if not commits:
        lines.append(f"- No commits on `{head_name}` that `{base_name}` does not already have.")
    for c in commits[:MAX_DESCRIPTION_ITEMS]:
        lines.append(f"- {c['subject']} ({link(c['sha'][:7], c['permalink'])})")
    if len(commits) > MAX_DESCRIPTION_ITEMS:
        lines.append(f"- … and {len(commits) - MAX_DESCRIPTION_ITEMS} more commit(s)")
    changes: list[str] = []
    for s in cmp["added"]:
        changes.append(f"- Added `{s['qualified_name']}` in {link(s['path'], s['permalink'])}")
    for c in cmp["changed"]:
        h = c["head"]
        what = c["status"].replace("_", " ")
        if c["base"]["qualified_name"] != h["qualified_name"]:
            changes.append(
                f"- {what.capitalize()} `{c['base']['qualified_name']}` → `{h['qualified_name']}`"
            )
        else:
            changes.append(
                f"- {what.capitalize()} `{h['qualified_name']}` in {link(h['path'], h['permalink'])}"
            )
    for s in cmp["removed"]:
        changes.append(f"- Removed `{s['qualified_name']}` from `{s['path']}`")
    if changes:
        lines += ["", "### Code changes", ""] + changes[:MAX_DESCRIPTION_ITEMS]
        if len(changes) > MAX_DESCRIPTION_ITEMS:
            lines.append(f"- … and {len(changes) - MAX_DESCRIPTION_ITEMS} more")
    files = [fc["new_path"] or fc["old_path"] for fc in cmp["file_changes"]]
    if files:
        lines += ["", f"### Files ({len(files)})", ""]
        lines += [f"- `{f}`" for f in files[:MAX_DESCRIPTION_ITEMS]]
        if len(files) > MAX_DESCRIPTION_ITEMS:
            lines.append(f"- … and {len(files) - MAX_DESCRIPTION_ITEMS} more")
    risks = (
        [f"Removes public `{s['qualified_name']}`" for s in review.get("removed_public", [])]
        + [f"Moves public `{m['from']}` → `{m['to']}`" for m in review.get("moved_public", [])]
        + [
            f"Changes the signature of `{s['qualified_name']}`"
            for s in review.get("signature_changes", [])
        ]
        + [f"New import `{e['target']}`" for e in review.get("new_imports", [])]
        + [f"`{h['path']}` changed in {h['commits']} commits" for h in review.get("hot_files", [])]
    )
    if risks:
        lines += ["", "### Review notes", ""] + [f"- [ ] {r}" for r in risks]
    return "\n".join(lines) + "\n"


def summarize_branch(
    conn: sqlite3.Connection,
    rid: int,
    base: str,
    head: str,
    model: dict | None = None,
) -> dict:
    cmp = compare_svc.compare(conn, rid, base, head, mode="merge_base", include_diffs=True)
    repo = get_repo(conn, rid)
    evidence, by_commit, by_symbol = _evidence(cmp)
    claims = _claims(cmp, by_commit, by_symbol)
    documented = any(c["kind"] == "documented" for c in claims)
    base_name = _branch_name(conn, rid, base, cmp["base"]["sha"])
    head_name = _branch_name(conn, rid, head, cmp["head"]["sha"])
    question = f"What does {head_name} change compared with {base_name}?"
    if not evidence:
        status = "no_evidence"
        answer = f"{head_name} has no commits or changes that {base_name} does not already have."
    else:
        status = "documented" if documented else "undocumented"
        answer = (
            f"{head_name} is {cmp['ahead']} commit(s) ahead of and {cmp['behind']} behind "
            f"{base_name}; it changes {len(cmp['file_changes'])} file(s) and "
            f"{len(cmp['added']) + len(cmp['changed']) + len(cmp['removed'])} symbol(s)."
        )
    result = {
        "status": status,
        "answer": answer,
        "claims": claims,
        "uncertainty": _uncertainty(cmp, by_commit, bool(evidence) and not documented),
        "synthesizer": {"type": "deterministic"},
    }
    if model and model.get("enabled") and evidence:
        from archaeon.services.llm import synthesize

        gathered = {"evidence": evidence, "subject": None}
        synthesized = synthesize(
            question + " Write it as a short pull-request summary.", gathered, result, model
        )
        if synthesized.get("ok"):
            kept, problems = validate_claims(synthesized["claims"], evidence)
            if kept:
                result |= {
                    "answer": synthesized["answer"],
                    "claims": kept,
                    "uncertainty": result["uncertainty"] + synthesized.get("uncertainty", []),
                    "deterministic_answer": answer,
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
    return {
        "kind": "branch_summary",
        "question": question,
        "repository": {
            "id": repo.id,
            "name": repo.name,
            "origin": repo.origin,
            "fingerprint": repo.fingerprint,
        },
        "revision": commit_dict(repo, commit_row(conn, rid, cmp["head"]["sha"])),
        "subject": None,
        **result,
        "evidence": [e.to_dict() for e in evidence],
        "compare": {
            "base": cmp["base"],
            "head": cmp["head"],
            "merge_base": cmp["merge_base"],
            "ahead": cmp["ahead"],
            "behind": cmp["behind"],
            "files_changed": len(cmp["file_changes"]),
            "review": cmp["review"],
        },
        "pr_description": pr_description(cmp, base_name, head_name),
    }
