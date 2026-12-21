"""Command-line interface: ``archaeon index|repos|commits|history|search|ask|compare|export|serve``."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Annotated

import typer

from archaeon import __version__
from archaeon.gitio import GitError, NotARepositoryError
from archaeon.indexing.ingest import IndexCancelled, IndexOptions, index_repository
from archaeon.remote import RemoteError, clones_root, looks_like_url, parse_remote_url
from archaeon.services import compare as compare_svc
from archaeon.services import evidence, export, history, remotes, search
from archaeon.services.common import BadRequest, NotFound, get_repo
from archaeon.storage import connect, default_db_path

app = typer.Typer(
    name="archaeon",
    help="Revision-aware software archaeology over local Git repositories.",
    no_args_is_help=True,
    add_completion=False,
)

DbOpt = Annotated[
    Path | None,
    typer.Option(
        "--db", help="Index database path (default ~/.archaeon/archaeon.sqlite3 or $ARCHAEON_DB)."
    ),
]
RepoOpt = Annotated[
    str,
    typer.Option(
        "--repo", "-r", help="Repository path or the URL it was imported from (default: .)."
    ),
]
JsonOpt = Annotated[bool, typer.Option("--json", help="Print JSON instead of text.")]


def _out(data: object, as_json: bool, text: str) -> None:
    if as_json:
        typer.echo(json.dumps(data, indent=2, default=str))
    else:
        typer.echo(text)


def _repo_id(conn, repo: str) -> int:
    if looks_like_url(repo):
        try:
            url = parse_remote_url(repo).url
        except RemoteError as exc:
            raise typer.BadParameter(str(exc)) from exc
        row = conn.execute("SELECT id FROM repositories WHERE source_url = ?", (url,)).fetchone()
        if row is None:
            raise typer.BadParameter(f"{repo} is not imported; run `archaeon index {repo}` first")
        return int(row[0])
    path = str(Path(repo).resolve())
    row = conn.execute("SELECT id FROM repositories WHERE path = ?", (path,)).fetchone()
    if row is None:
        # Accept a path inside the repository.
        for rid, rpath in conn.execute("SELECT id, path FROM repositories"):
            if path.startswith(rpath):
                return rid
        raise typer.BadParameter(f"{path} is not indexed; run `archaeon index {repo}` first")
    return int(row[0])


class _Progress:
    """One overwritten status line on a terminal; plain lines when output is redirected."""

    def __init__(self) -> None:
        self.tty = sys.stderr.isatty()
        self.phase: str | None = None
        self.open = False

    def show(self, msg: str, phase: str | None = None) -> None:
        if self.tty:
            typer.echo(f"\r{msg:<60}", nl=False, err=True)
            self.open = True
        elif phase is None or phase != self.phase:
            # Without a terminal, skip repeated percentages of the same download phase.
            typer.echo(msg, err=True)
        self.phase = phase

    def end(self) -> None:
        if self.open:
            typer.echo("", err=True)
            self.open = False


def _fail(exc: Exception) -> None:
    typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
    raise typer.Exit(code=1)


@app.callback()
def main(
    version: Annotated[bool, typer.Option("--version", help="Show the version.")] = False,
) -> None:
    if version:
        typer.echo(__version__)
        raise typer.Exit()


EnvFileOpt = Annotated[
    Path | None,
    typer.Option(
        "--env-file",
        help="Read OPENAI_API_KEY (and OPENAI_BASE_URL, ARCHAEON_OPENAI_MODEL) from this .env file.",
        exists=True,
        dir_okay=False,
    ),
]


def _use_env_file(path: Path | None) -> None:
    """Point the model provider at a .env file; the key itself is read only when needed."""
    if path is not None:
        os.environ["ARCHAEON_ENV_FILE"] = str(path.resolve())


@app.command()
def index(
    path: Annotated[
        str, typer.Argument(help="Repository folder, or a URL to download and index.")
    ] = ".",
    max_commits: Annotated[int, typer.Option(help="Newest N commits to index (0 = all).")] = 500,
    rev: Annotated[
        list[str] | None,
        typer.Option(
            "--rev",
            help="Revisions to index from (default HEAD). For a URL: branch names to download "
            "(default: the remote's default branch).",
        ),
    ] = None,
    first_parent: Annotated[bool, typer.Option(help="Follow only first parents.")] = False,
    rebuild: Annotated[
        bool, typer.Option(help="Drop and rebuild this repository's index.")
    ] = False,
    db: DbOpt = None,
) -> None:
    """Index a repository's history (incremental and resumable).

    Given a URL, the chosen branches are downloaded into a managed copy first; running
    the command again fetches new commits.
    """
    db_path = db or default_db_path()
    conn = connect(db_path)
    revisions = rev or ["HEAD"]

    live = _Progress()

    def progress(done: int, total: int, msg: str) -> None:
        live.show(f"[{done}/{total}] {msg}")

    target = path
    if looks_like_url(path):
        try:
            info = remotes.preview(conn, path, check_size=False)
            branches = [r.removeprefix("refs/heads/") for r in rev or []] or [
                info["default_branch"] or info["branches"][0]["name"]
            ]
            rid, plan = remotes.import_remote(
                conn,
                path,
                branches,
                clones_root(db_path),
                default_branch=info["default_branch"],
                max_commits=max_commits or None,
            )
            remotes.run_fetch(
                get_repo(conn, rid).path,
                plan,
                lambda pct, msg: live.show(msg, phase=msg.rstrip("0123456789% ")),
            )
            live.end()
        except (RemoteError, BadRequest) as exc:
            live.end()
            _fail(exc)
        target = get_repo(conn, rid).path
        revisions = [f"refs/heads/{b}" for b in plan.branches]
    options = IndexOptions(
        max_commits=max_commits or None,
        revisions=revisions,
        first_parent=first_parent,
        rebuild=rebuild,
    )

    try:
        stats = index_repository(conn, target, options, progress)
    except (NotARepositoryError, GitError, IndexCancelled) as exc:
        live.end()
        _fail(exc)
    except KeyboardInterrupt:
        typer.echo(
            "\ninterrupted; completed batches are kept and indexing resumes next run", err=True
        )
        raise typer.Exit(130) from None
    live.end()
    typer.echo(
        f"repository {stats.repository_id}: {stats.commits_indexed} commits indexed, "
        f"{stats.commits_skipped} already indexed, {stats.blobs_parsed} blobs parsed, "
        f"{stats.symbol_versions} symbol versions, {stats.lineage_edges} lineage edges"
        + (" (rebuilt)" if stats.rebuilt else "")
    )


@app.command()
def repos(db: DbOpt = None, as_json: JsonOpt = False) -> None:
    """List indexed repositories."""
    data = history.list_repositories(connect(db or default_db_path()))
    text = "\n".join(
        f"{r['id']:>3}  {r['name']:<24} {r['commit_count']:>6} commits  {r['path']}" for r in data
    )
    _out(data, as_json, text or "no repositories indexed")


@app.command()
def commits(
    repo: RepoOpt = ".",
    limit: int = 20,
    path: Annotated[str | None, typer.Option(help="Only commits touching this path.")] = None,
    db: DbOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Show indexed commits, newest first (DAG order)."""
    conn = connect(db or default_db_path())
    data = history.list_commits(conn, _repo_id(conn, repo), limit=limit, path=path)
    text = "\n".join(
        f"{c['sha'][:12]}  {c['authored_at'][:10]}  {c['subject'][:72]}"
        + ("  [boundary]" if c["is_boundary"] else "")
        for c in data["commits"]
    )
    _out(data, as_json, text)


@app.command("branches")
def branches_cmd(url: str, db: DbOpt = None, as_json: JsonOpt = False) -> None:
    """List a remote repository's branches without downloading its history."""
    conn = connect(db or default_db_path())
    try:
        data = remotes.preview(conn, url)
    except RemoteError as exc:
        _fail(exc)
    lines = [f"{data['name']}  {data['web_url'] or data['url']}"]
    if data["size_kb"] is not None:
        kb = data["size_kb"]
        lines.append(f"size: {kb / 1024:.1f} MB" if kb >= 1024 else f"size: {kb} KB")
    for b in data["branches"]:
        mark = "  (default)" if b["name"] == data["default_branch"] else ""
        lines.append(f"  {b['sha'][:12]}  {b['name']}{mark}")
    for e in data["existing"]:
        lines.append(f"already imported as repository {e['id']} ({e['path']})")
    _out(data, as_json, "\n".join(lines))


@app.command("history")
def symbol_history(
    symbol: Annotated[str, typer.Argument(help="Qualified, local or bare symbol name.")],
    rev: Annotated[str | None, typer.Option("--rev", help="Revision (default HEAD).")] = None,
    repo: RepoOpt = ".",
    db: DbOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Show a symbol's lineage across revisions."""
    conn = connect(db or default_db_path())
    try:
        rid = _repo_id(conn, repo)
        matches = history.find_symbol(conn, rid, rev, symbol)
        if not matches:
            raise NotFound(f"no symbol named {symbol!r} at {rev or 'HEAD'}")
        if len(matches) > 1:
            names = ", ".join(m["qualified_name"] for m in matches[:10])
            raise BadRequest(f"{symbol!r} is ambiguous: {names}")
        lin = history.lineage(conn, rid, matches[0]["version_id"])
    except (NotFound, BadRequest) as exc:
        _fail(exc)
    lines = [f"{matches[0]['qualified_name']}  {matches[0]['signature']}", ""]
    for n in lin["introduced_in"]:
        c = n["first_commit_info"]
        lines.append(
            f"introduced  {c['sha'][:12]}  {c['authored_at'][:10]}  {c['subject']}  ({n['path']})"
        )
    per_commit: dict[str, int] = {}
    for e in lin["edges"]:
        per_commit[e["commit"]["sha"]] = per_commit.get(e["commit"]["sha"], 0) + 1
    for e in lin["edges"]:
        c = e["commit"]
        flag = " ambiguous" if e["ambiguous"] else ""
        # A merge commit has one step per parent; name the parent to tell them apart.
        parent = f" (vs parent {e['parent_sha'][:12]})" if per_commit[c["sha"]] > 1 else ""
        lines.append(
            f"{e['kind']:<11} {c['sha'][:12]}  {c['authored_at'][:10]}  {c['subject'][:60]}"
            f"{parent}  [{e['confidence']} {e['score']:.2f}{flag}]"
        )
    if lin["truncated"]:
        lines.append("... history continues before the indexed range (boundary commit)")
    _out(lin, as_json, "\n".join(lines))


@app.command("search")
def search_cmd(
    query: str,
    rev: Annotated[str | None, typer.Option("--rev")] = None,
    limit: int = 10,
    repo: RepoOpt = ".",
    db: DbOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Full-text search over symbols, commit messages and diff hunks."""
    conn = connect(db or default_db_path())
    try:
        data = search.search(conn, _repo_id(conn, repo), query, rev, limit=limit)
    except (NotFound, BadRequest) as exc:
        _fail(exc)
    text = "\n".join(
        f"{r['score']:.2f} {r['kind']:<6} {r['commit_sha'][:12]}  {r['title'][:90]}"
        for r in data["results"]
    )
    _out(data, as_json, text or "no results")


@app.command()
def ask(
    question: str,
    rev: Annotated[str | None, typer.Option("--rev")] = None,
    symbol: Annotated[str | None, typer.Option(help="Subject symbol name.")] = None,
    synthesize: Annotated[
        bool, typer.Option("--synthesize", help="Write the answer with an OpenAI model.")
    ] = False,
    model: Annotated[str | None, typer.Option(help="OpenAI model (default gpt-6-luna).")] = None,
    allow_remote: Annotated[
        bool, typer.Option(help="Approve sending evidence excerpts to OpenAI.")
    ] = False,
    env_file: EnvFileOpt = None,
    repo: RepoOpt = ".",
    db: DbOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Ask an evidence-backed question about the history."""
    conn = connect(db or default_db_path())
    try:
        rid = _repo_id(conn, repo)
        version_id = None
        if symbol:
            matches = history.find_symbol(conn, rid, rev, symbol)
            if len(matches) != 1:
                raise BadRequest(f"symbol {symbol!r} matched {len(matches)} definitions")
            version_id = matches[0]["version_id"]
        _use_env_file(env_file)
        options = {
            "enabled": synthesize,
            "provider": "openai",
            "model": model,
            "allow_remote": allow_remote,
        }
        data = evidence.answer_question(conn, rid, question, rev, version_id, model=options)
    except (NotFound, BadRequest) as exc:
        _fail(exc)
    lines = [data["answer"], ""]
    for u in data["uncertainty"]:
        lines.append(f"! {u}")
    lines.append("")
    for e in data["evidence"]:
        where = f" {e['path']}:{e['span']['start_line']}" if e.get("span") else ""
        lines.append(
            f"[{e['label']}] {e['kind']:<6} {e['commit_sha'][:12]}{where}  {e['permalink'] or ''}"
        )
    _out(data, as_json, "\n".join(lines))


@app.command()
def compare(
    base: str,
    head: str,
    path: Annotated[str | None, typer.Option(help="Limit to a path prefix.")] = None,
    merge_base: Annotated[
        bool,
        typer.Option(
            "--merge-base/--direct",
            help="Show only HEAD's own changes since it split from BASE (like base...head).",
        ),
    ] = False,
    repo: RepoOpt = ".",
    db: DbOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Compare symbols and dependency edges between two revisions."""
    conn = connect(db or default_db_path())
    mode = "merge_base" if merge_base else "direct"
    try:
        data = compare_svc.compare(conn, _repo_id(conn, repo), base, head, path, mode=mode)
    except (NotFound, BadRequest) as exc:
        _fail(exc)
    lines = [f"ahead: {data['ahead']}", f"behind: {data['behind']}"]
    if data["merge_base"]:
        lines.append(f"merge base: {data['merge_base'][:12]}")
    lines += [f"{k}: {v}" for k, v in data["summary"].items()]
    for c in data["commits"]:
        lines.append(f"  commit {c['sha'][:12]} {c['subject']}")
    for c in data["changed"]:
        lines.append(
            f"  {c['status']:<15} {c['base']['qualified_name']} -> {c['head']['qualified_name']}"
        )
    for a in data["added"]:
        lines.append(f"  {'added':<15} {a['qualified_name']}")
    for r in data["removed"]:
        lines.append(f"  {'removed':<15} {r['qualified_name']}")
    _out(data, as_json, "\n".join(lines))


@app.command("export")
def export_cmd(
    query: Annotated[str | None, typer.Argument(help="Question to answer and export.")] = None,
    symbol: Annotated[
        str | None, typer.Option(help="Export a symbol lineage dossier instead.")
    ] = None,
    base: Annotated[str | None, typer.Option(help="Export a comparison: base revision.")] = None,
    head: Annotated[str | None, typer.Option(help="Export a comparison: head revision.")] = None,
    rev: Annotated[str | None, typer.Option("--rev")] = None,
    fmt: Annotated[str, typer.Option("--format", help="markdown or json")] = "markdown",
    out: Annotated[Path | None, typer.Option("--out", "-o")] = None,
    repo: RepoOpt = ".",
    db: DbOpt = None,
) -> None:
    """Export a portable dossier (Markdown or JSON) with pinned evidence."""
    conn = connect(db or default_db_path())
    try:
        rid = _repo_id(conn, repo)
        if symbol:
            matches = history.find_symbol(conn, rid, rev, symbol)
            if len(matches) != 1:
                raise BadRequest(f"symbol {symbol!r} matched {len(matches)} definitions")
            request = {"kind": "symbol", "version_id": matches[0]["version_id"]}
        elif base and head:
            request = {"kind": "compare", "base": base, "head": head}
        elif query:
            request = {"kind": "question", "question": query, "revision": rev}
        else:
            raise BadRequest("give a question, --symbol, or --base and --head")
        dossier = export.build_dossier(conn, rid, request)
    except (NotFound, BadRequest) as exc:
        _fail(exc)
    text = export.to_json(dossier) if fmt == "json" else export.to_markdown(dossier)
    if out:
        out.write_text(text, encoding="utf-8")
        typer.echo(f"wrote {out}", err=True)
    else:
        sys.stdout.write(text)


@app.command("eval")
def eval_cmd(
    bench: Annotated[bool, typer.Option(help="Also run the scaled performance benchmark.")] = False,
    bench_commits: Annotated[int, typer.Option(help="Commits in the benchmark repository.")] = 500,
    workdir: Annotated[Path | None, typer.Option(help="Keep fixtures and databases here.")] = None,
    out: Annotated[
        Path | None, typer.Option("--out", "-o", help="Write the JSON report here.")
    ] = None,
    as_json: JsonOpt = False,
) -> None:
    """Evaluate lineage, dependencies and evidence on the labeled synthetic fixture."""
    from archaeon import evaluation

    report = evaluation.run(workdir, bench=bench, bench_commits=bench_commits)
    if out:
        out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    if as_json:
        typer.echo(json.dumps(report, indent=2))
    else:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
        typer.echo(evaluation.to_markdown(report))
    if not all(report["checks"].values()):
        raise typer.Exit(code=2)


def _refresh_ui(build: bool) -> None:
    """Rebuild, or warn about, a workbench UI that is older than its source."""
    from archaeon import webbuild

    state = webbuild.check()
    if state is None or state.reason is None:
        return
    if build:
        typer.echo(f"{state.reason}; rebuilding it (npm run build)...", err=True)
        ok, message = webbuild.rebuild(state)
        if ok:
            typer.echo(message, err=True)
            return
        typer.secho(
            f"warning: could not rebuild the UI: {message}", fg=typer.colors.YELLOW, err=True
        )
    else:
        typer.secho(f"warning: {state.reason}", fg=typer.colors.YELLOW, err=True)
    served = "the previous build" if (state.dist / "index.html").is_file() else "no UI (API only)"
    typer.secho(
        f"Serving {served}. To update it: cd {state.web} && npm ci && npm run build",
        fg=typer.colors.YELLOW,
        err=True,
    )


@app.command()
def serve(
    host: str = "127.0.0.1",
    port: int = 8765,
    db: DbOpt = None,
    env_file: EnvFileOpt = None,
    build: Annotated[
        bool,
        typer.Option(
            "--build/--no-build",
            help="Rebuild the workbench UI first when its source is newer (source checkouts).",
        ),
    ] = True,
) -> None:
    """Run the local workbench API (and UI, when built)."""
    _use_env_file(env_file)
    _refresh_ui(build)
    import uvicorn

    from archaeon.api import create_app

    if host not in ("127.0.0.1", "localhost", "::1"):
        typer.secho(
            "warning: binding to a non-loopback address exposes indexed source code",
            fg=typer.colors.YELLOW,
            err=True,
        )
    uvicorn.run(create_app(db), host=host, port=port, log_level="info")


if __name__ == "__main__":
    app()
