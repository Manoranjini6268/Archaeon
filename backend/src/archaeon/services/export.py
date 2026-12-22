"""Portable dossiers (JSON / Markdown) with exact evidence and revision identifiers.

Dossiers cite evidence (SHA, path, span, content hash, short excerpt) rather than
bundling third-party source wholesale.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

from archaeon import __version__
from archaeon.services import compare as compare_svc
from archaeon.services import evidence as evidence_svc
from archaeon.services import history
from archaeon.services.common import BadRequest, get_repo

DOSSIER_SCHEMA = "archaeon.dossier/v1"


def _header(conn: sqlite3.Connection, rid: int, kind: str) -> dict:
    repo = get_repo(conn, rid)
    return {
        "schema": DOSSIER_SCHEMA,
        "kind": kind,
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "generator": f"archaeon {__version__}",
        "repository": {
            "name": repo.name,
            "origin": repo.origin,
            "fingerprint": repo.fingerprint,
            "web_base": repo.web_base,
            "shallow": repo.is_shallow,
        },
    }


def build_dossier(conn: sqlite3.Connection, rid: int, request: dict) -> dict:
    kind = request.get("kind", "question")
    if kind == "question":
        answer = evidence_svc.answer_question(
            conn,
            rid,
            request["question"],
            request.get("revision"),
            request.get("version_id"),
            model=request.get("model"),
        )
        return _header(conn, rid, kind) | {
            "revision": answer["revision"],
            "question": answer["question"],
            "status": answer["status"],
            "answer": answer["answer"],
            "claims": answer["claims"],
            "uncertainty": answer["uncertainty"],
            "synthesizer": answer["synthesizer"],
            "subject": _strip_source(answer["subject"]),
            "evidence": answer["evidence"],
        }
    if kind == "symbol":
        version_id = int(request["version_id"])
        detail = history.symbol_detail(conn, rid, version_id)
        lin = history.lineage(conn, rid, version_id)
        return _header(conn, rid, kind) | {
            "subject": _strip_source(detail),
            "lineage": {
                "versions": [_strip_source(n) for n in lin["nodes"]],
                "steps": lin["edges"],
                "truncated": lin["truncated"],
            },
        }
    if kind == "compare":
        result = compare_svc.compare(
            conn,
            rid,
            request["base"],
            request["head"],
            request.get("path"),
            include_diffs=True,
            mode=request.get("mode") or "direct",
        )
        return _header(conn, rid, kind) | result
    raise BadRequest(f"unknown export kind {kind!r}")


def _review_lines(review: dict | None) -> list[str]:
    """A reviewer's checklist: risky changes first, each as an unticked item."""
    if not review:
        return []
    items: list[str] = []
    for s in review["removed_public"]:
        items.append(f"Public {s['kind']} removed: `{s['qualified_name']}` ({s['path']})")
    for m in review["moved_public"]:
        items.append(f"Public symbol {m['status'].replace('_', ' ')}: `{m['from']}` → `{m['to']}`")
    for c in review["signature_changes"]:
        items.append(
            f"Signature changed: `{c['qualified_name']}` — `{c['before']}` → `{c['after']}`"
        )
    for e in review["new_imports"]:
        where = "external package" if e["external"] else "module"
        items.append(f"New import of {where} `{e['target']}` from `{e['source']}`")
    for h in review["hot_files"]:
        items.append(f"Hotspot: `{h['path']}` changed in {h['commits']} of the compared commits")
    lines = ["", "## Review checklist", ""]
    if not items:
        return [*lines, "- No removed or moved public API, new imports or hotspots found."]
    return lines + [f"- [ ] {i}" for i in items]


def _strip_source(symbol: dict | None) -> dict | None:
    if symbol is None:
        return None
    return {k: v for k, v in symbol.items() if k != "source"}


def to_json(dossier: dict) -> str:
    return json.dumps(dossier, indent=2, sort_keys=False, ensure_ascii=False)


def _link(text: str, url: str | None) -> str:
    return f"[{text}]({url})" if url else f"`{text}`"


def to_markdown(d: dict) -> str:
    repo = d["repository"]
    lines = [
        f"# Archaeon dossier: {d['kind']}",
        "",
        f"- Repository: **{repo['name']}** ({repo['origin'] or 'local'}), fingerprint `{repo['fingerprint']}`",
        f"- Generated: {d['generated_at']} by {d['generator']}",
    ]
    if repo.get("shallow"):
        lines.append("- Note: repository is a shallow clone; history is incomplete.")
    if d["kind"] == "question":
        rev = d["revision"]
        lines += [
            f"- Revision: {_link(rev['sha'], rev.get('permalink'))}",
            "",
            f"## Question\n\n{d['question']}",
            "",
            f"## Answer ({d['status']})",
            "",
            d["answer"],
            "",
        ]
        if d["uncertainty"]:
            lines += ["### Uncertainty", ""] + [f"- {u}" for u in d["uncertainty"]] + [""]
        lines += ["## Evidence", ""]
        for e in d["evidence"]:
            span = f" L{e['span']['start_line']}-{e['span']['end_line']}" if e.get("span") else ""
            where = f" `{e['path']}`{span}" if e.get("path") else ""
            lines += [
                f"### {e['label']} — {e['kind']} {_link(e['commit_sha'][:12] if e['commit_sha'] else e['evidence_id'], e.get('permalink'))}{where}",
                "",
                f"- Evidence ID: `{e['evidence_id']}`",
                f"- SHA-256 of exact text: `{e['text_hash']}`",
                f"- Retrieved because: {e['retrieved_because']}",
                "",
                "```" + ("diff" if e["kind"] == "hunk" else "text"),
                e["excerpt"],
                "```",
                "",
            ]
    elif d["kind"] == "symbol":
        s = d["subject"]
        lines += [
            "",
            f"## {s['qualified_name']}",
            "",
            f"`{s['signature']}` — {_link(s['path'], s.get('permalink'))} "
            f"L{s['span']['start_line']}-{s['span']['end_line']}",
            "",
            "## Lineage",
            "",
            "| Commit | Step | Confidence | Score | From → To |",
            "|---|---|---|---|---|",
        ]
        names = {
            v["version_id"]: f"{v['qualified_name']} ({v['path']})"
            for v in d["lineage"]["versions"]
        }
        for step in d["lineage"]["steps"]:
            c = step["commit"]
            lines.append(
                f"| {_link(c['sha'][:12], c.get('permalink'))} | {step['kind']}"
                f"{' (ambiguous)' if step['ambiguous'] else ''} | {step['confidence']} | {step['score']:.2f} | "
                f"{names.get(step['from_version'], step['from_version'])} → {names.get(step['to_version'], step['to_version'])} |"
            )
        if d["lineage"]["truncated"]:
            lines += ["", "_Lineage reaches a boundary commit; earlier history is not indexed._"]
    elif d["kind"] == "compare":
        b, h, s = d["base"], d["head"], d["summary"]
        lines += [
            f"- Base: {_link(b['sha'], b.get('permalink'))} — {b['subject']}",
            f"- Head: {_link(h['sha'], h.get('permalink'))} — {h['subject']}",
            f"- Relation: {d['relation']}, {d['commits_between']} commit(s) between",
        ]
        if d.get("merge_base"):
            mb = d["diff_base"]
            lines.append(
                f"- Changes since merge base {_link(mb['sha'], mb.get('permalink'))}"
                f" ({d['ahead']} ahead, {d['behind']} behind)"
            )
        lines += ["", "## Summary", ""] + [f"- {k}: {v}" for k, v in s.items()]
        lines += _review_lines(d.get("review"))
        if d.get("commits"):
            lines += ["", "## Commits", ""] + [
                f"- {_link(c['sha'][:12], c.get('permalink'))} {c['subject']} — {c['author_name']}"
                for c in d["commits"]
            ]
            if d.get("commits_truncated"):
                lines.append("- …")
        for title, items in (("Added", d["added"]), ("Removed", d["removed"])):
            if items:
                lines += ["", f"## {title}", ""] + [
                    f"- `{i['qualified_name']}` — {_link(i['path'], i.get('permalink'))}"
                    for i in items
                ]
        if d["changed"]:
            lines += ["", "## Changed", ""]
            for c in d["changed"]:
                lines.append(
                    f"- **{c['status']}** `{c['base']['qualified_name']}` → `{c['head']['qualified_name']}`"
                )
    return "\n".join(lines) + "\n"
