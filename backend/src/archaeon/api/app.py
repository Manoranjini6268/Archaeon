"""FastAPI application: the local workbench backend.

Binds to localhost by default and rejects requests whose Host header is not a local
name, which blocks DNS-rebinding attempts from web pages. No CORS is enabled: the
workbench is served from the same origin.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import asynccontextmanager
from importlib import resources
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field

from archaeon import __version__, autofetch
from archaeon.gitio import GitError, GitRepository, NotARepositoryError
from archaeon.indexing.ingest import IndexOptions, register_repository
from archaeon.jobs import JobManager
from archaeon.parsing import SUPPORTED_LANGUAGES
from archaeon.paths import DEFAULT_IGNORES
from archaeon.remote import RemoteError, clones_root, is_managed, remove_clone
from archaeon.services import branch_summary as branch_summary_svc
from archaeon.services import compare as compare_svc
from archaeon.services import evidence, export, graph, history, pulls, remotes, search
from archaeon.services.common import BadRequest, NotFound, get_repo, git_for
from archaeon.storage.db import Database, transaction, utcnow

Language = Literal["python", "typescript", "tsx", "javascript"]

LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1", "testserver"}
MAX_COMMITS_CAP = 20_000


class ImportRequest(BaseModel):
    path: str
    index: bool = False
    max_commits: int | None = Field(500, ge=1, le=MAX_COMMITS_CAP)


class RemotePreviewRequest(BaseModel):
    url: str = Field(min_length=1, max_length=512)


BranchName = Annotated[str, Field(min_length=1, max_length=255, pattern=r"^[A-Za-z0-9._/+@-]+$")]


class RemoteImportRequest(BaseModel):
    url: str = Field(min_length=1, max_length=512)
    branches: Annotated[list[BranchName], Field(min_length=1, max_length=50)]
    default_branch: BranchName | None = None
    max_commits: int | None = Field(500, ge=1, le=MAX_COMMITS_CAP)
    index: bool = True


Revision = Annotated[str, Field(min_length=1, max_length=256, pattern=r"^[^-\s][^\s]*$")]
Revisions = Annotated[list[Revision], Field(min_length=1, max_length=50)]


class IndexRequest(BaseModel):
    max_commits: int | None = Field(500, ge=1, le=MAX_COMMITS_CAP)
    revisions: Revisions = ["HEAD"]
    first_parent: bool = False
    languages: list[Language] = list(SUPPORTED_LANGUAGES)
    ignore_patterns: list[str] | None = None
    rebuild: bool = False


class SettingsRequest(BaseModel):
    max_commits: int | None = Field(None, ge=1, le=MAX_COMMITS_CAP)
    first_parent: bool | None = None
    languages: list[Language] | None = None
    ignore_patterns: list[str] | None = None
    storage_cap_mb: int | None = Field(None, ge=10)
    enable_pr_metadata: bool | None = None
    revisions: Revisions | None = None
    # 0 switches automatic fetch-and-index off.
    auto_fetch_minutes: int | None = Field(None, ge=0, le=autofetch.MAX_MINUTES)


class CompareRequest(BaseModel):
    repository_id: int
    base: str
    head: str
    path: str | None = None
    mode: Literal["direct", "merge_base"] = "direct"


class SearchRequest(BaseModel):
    repository_id: int
    query: str = Field(min_length=1, max_length=500)
    revision: str | None = None
    kinds: list[Literal["symbol", "commit", "hunk"]] = ["symbol", "commit", "hunk"]
    limit: int = Field(20, ge=1, le=100)
    rerank: bool | None = None


class ModelOptions(BaseModel):
    enabled: bool = False
    provider: Literal["openai"] = "openai"
    model: str | None = Field(None, max_length=100, pattern=r"^[A-Za-z0-9._:/-]+$")
    allow_remote: bool = False
    max_output_tokens: int = Field(4000, ge=256, le=16000)


class BranchSummaryRequest(BaseModel):
    repository_id: int
    base: str
    head: str
    model: ModelOptions = ModelOptions()


class QuestionRequest(BaseModel):
    repository_id: int
    question: str = Field(min_length=1, max_length=2000)
    revision: str | None = None
    version_id: int | None = None
    model: ModelOptions = ModelOptions()
    use_pr_metadata: bool = False


class ExportRequest(BaseModel):
    repository_id: int
    kind: Literal["question", "symbol", "compare"] = "question"
    format: Literal["json", "markdown"] = "json"
    question: str | None = None
    revision: str | None = None
    version_id: int | None = None
    base: str | None = None
    head: str | None = None
    path: str | None = None
    mode: Literal["direct", "merge_base"] = "direct"
    model: ModelOptions = ModelOptions()


def _conn(request: Request) -> sqlite3.Connection:
    return request.app.state.db.conn()


Conn = Annotated[sqlite3.Connection, Depends(_conn)]


def _hostname(header: str) -> str:
    """Host header without the port ("[::1]:8765" -> "[::1]")."""
    if header.startswith("["):
        return header.split("]", 1)[0] + "]"
    return header.rsplit(":", 1)[0] if header.count(":") == 1 else header


def _web_dist() -> Path | None:
    override = os.environ.get("ARCHAEON_WEB_DIST")
    if override:
        p = Path(override)
        return p if (p / "index.html").exists() else None
    try:
        p = Path(str(resources.files("archaeon") / "web_dist"))
    except (ModuleNotFoundError, TypeError):
        return None
    return p if (p / "index.html").exists() else None


def _allowed_roots() -> list[Path] | None:
    raw = os.environ.get("ARCHAEON_ALLOWED_ROOTS")
    if not raw:
        return None
    return [Path(p).resolve() for p in raw.split(os.pathsep) if p]


def create_app(db_path: str | os.PathLike[str] | None = None) -> FastAPI:
    db = Database(db_path)
    jobs = JobManager(db)

    def start_index(
        c: sqlite3.Connection, rid: int, req: IndexRequest | None = None, trigger: str = "manual"
    ) -> int:
        """Validate and queue an index job; shared by the API and the auto-fetch timer."""
        repo = get_repo(c, rid)
        s = repo.settings
        req = req or IndexRequest(
            max_commits=s.get("max_commits", 500),
            revisions=s.get("revisions", ["HEAD"]),
            first_parent=s.get("first_parent", False),
            languages=s.get("languages", list(SUPPORTED_LANGUAGES)),
            ignore_patterns=s.get("ignore_patterns"),
        )
        # Fail the request, not the background job, when a branch has gone away.
        # Branches of a downloaded repository are fetched by the job, so they are
        # checked against the remote there instead.
        plan = remotes.plan_for(repo, list(req.revisions))
        fetched_later = {f"refs/heads/{b}" for b in plan.branches} | {"HEAD"} if plan else set()
        git = git_for(repo)
        missing = []
        for rev in req.revisions:
            if rev in fetched_later:
                continue
            try:
                git.resolve(rev)
            except GitError:
                missing.append(rev)
        if missing:
            raise HTTPException(400, f"unknown revision(s): {', '.join(missing)}")
        options = IndexOptions(
            max_commits=req.max_commits,
            revisions=req.revisions,
            first_parent=req.first_parent,
            languages=tuple(req.languages),
            ignore_patterns=tuple(DEFAULT_IGNORES) + tuple(req.ignore_patterns or ()),
            rebuild=req.rebuild,
        )
        cap = s.get("storage_cap_mb")
        if cap and db.path.exists() and db.path.stat().st_size > cap * 1024 * 1024:
            raise HTTPException(507, f"index database exceeds the configured {cap} MB storage cap")
        return jobs.submit(rid, options, plan, trigger)

    fetcher = autofetch.AutoFetcher(
        db,
        lambda c, rid: start_index(c, rid, trigger="auto"),
        tick=float(os.environ.get("ARCHAEON_AUTO_FETCH_TICK", "30")),
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        # Runs under ``archaeon serve``; the timer stops with the server.
        fetcher.start()
        try:
            yield
        finally:
            fetcher.stop()

    app = FastAPI(
        title="Archaeon",
        version=__version__,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.db = db
    app.state.jobs = jobs
    app.state.autofetch = fetcher
    clones = clones_root(db.path)
    app.state.clones = clones

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = _hostname(request.headers.get("host") or "")
        extra = {
            h.strip() for h in os.environ.get("ARCHAEON_ALLOWED_HOSTS", "").split(",") if h.strip()
        }
        if host not in LOCAL_HOSTS | extra:
            return JSONResponse({"detail": "host not allowed"}, status_code=403)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    @app.exception_handler(NotFound)
    async def not_found(_: Request, exc: NotFound):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(BadRequest)
    async def bad_request(_: Request, exc: BadRequest):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(RemoteError)
    async def remote_error(_: Request, exc: RemoteError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(GitError)
    async def git_error(_: Request, exc: GitError):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.get("/api/health")
    def health():
        return {"status": "ok", "version": __version__}

    @app.get("/api/model")
    def model_status():
        """Whether answer synthesis is available; never includes the key."""
        from archaeon.services import tracing
        from archaeon.services.llm import openai_status

        return openai_status() | {"tracing": tracing.status()}

    @app.get("/api/repositories")
    def repositories(c: Conn):
        return history.list_repositories(c)

    @app.post("/api/repositories/import")
    def import_repository(req: ImportRequest, c: Conn):
        raw = req.path.strip()
        path = Path(raw).expanduser()
        if not raw or not path.is_absolute():
            raise HTTPException(400, "provide an absolute path to a local Git repository")
        roots = _allowed_roots()
        resolved = path.resolve()
        if roots is not None and not any(resolved.is_relative_to(r) for r in roots):
            raise HTTPException(403, "path is outside ARCHAEON_ALLOWED_ROOTS")
        try:
            repo = GitRepository(resolved)
        except NotARepositoryError as exc:
            raise HTTPException(400, str(exc)) from exc
        rid = register_repository(c, repo)
        job_id = None
        if req.index:
            job_id = jobs.submit(rid, IndexOptions(max_commits=req.max_commits))
        return {"repository": get_repo(c, rid).to_dict(), "job_id": job_id}

    @app.post("/api/remote/branches")
    def remote_branches_preview(req: RemotePreviewRequest, c: Conn):
        """List a remote repository's branches without downloading its history."""
        return remotes.preview(c, req.url)

    @app.post("/api/repositories/import-url")
    def import_url(req: RemoteImportRequest, c: Conn):
        """Download the chosen branches of a remote into a managed copy and index them."""
        rid, plan = remotes.import_remote(
            c,
            req.url,
            req.branches,
            clones,
            default_branch=req.default_branch,
            max_commits=req.max_commits,
        )
        job_id = None
        if req.index:
            repo = get_repo(c, rid)
            options = IndexOptions(
                max_commits=req.max_commits,
                revisions=[f"refs/heads/{b}" for b in plan.branches],
                languages=tuple(repo.settings.get("languages", SUPPORTED_LANGUAGES)),
                ignore_patterns=tuple(DEFAULT_IGNORES)
                + tuple(repo.settings.get("ignore_patterns") or ()),
            )
            job_id = jobs.submit(rid, options, plan)
        return {"repository": get_repo(c, rid).to_dict(), "job_id": job_id}

    @app.get("/api/repositories/{rid}")
    def repository(rid: int, c: Conn):
        return history.overview(c, rid)

    @app.delete("/api/repositories/{rid}")
    def delete_repository(rid: int, c: Conn):
        get_repo(c, rid)
        from archaeon.indexing.ingest import clear_repository_index

        # A job left running would keep writing rows for a deleted (and reusable) id.
        if not jobs.stop_repository(rid):
            raise HTTPException(409, "an index job for this repository did not stop; retry")

        repo = get_repo(c, rid)
        clear_repository_index(c, rid)
        with transaction(c):
            for table in ("refs", "pull_requests", "index_jobs"):
                c.execute(f"DELETE FROM {table} WHERE repository_id = ?", (rid,))
            c.execute("DELETE FROM repositories WHERE id = ?", (rid,))
        # A downloaded copy belongs to Archaeon; a local folder is never touched.
        removed_clone = False
        if repo.source_url and is_managed(repo.path, clones):
            from archaeon.services.common import _git

            _git.cache_clear()
            remove_clone(Path(repo.path), clones)
            removed_clone = True
        return {"deleted": rid, "removed_clone": removed_clone}

    @app.patch("/api/repositories/{rid}/settings")
    def update_settings(rid: int, req: SettingsRequest, c: Conn):
        repo = get_repo(c, rid)
        minutes = req.auto_fetch_minutes
        if minutes is not None and 0 < minutes < autofetch.MIN_MINUTES:
            raise HTTPException(
                400, f"automatic fetch runs at most every {autofetch.MIN_MINUTES} minutes"
            )
        settings = repo.settings | {k: v for k, v in req.model_dump().items() if v is not None}
        if minutes and not autofetch.interval(repo.settings):
            # Switched on now: the first automatic run is one interval from now.
            settings["auto_fetch_since"] = utcnow()
        with transaction(c):
            c.execute(
                "UPDATE repositories SET settings = ?, updated_at = ? WHERE id = ?",
                (json.dumps(settings), utcnow(), rid),
            )
        return get_repo(c, rid).to_dict()

    @app.get("/api/repositories/{rid}/branches")
    def branches(rid: int, c: Conn):
        """Branches as they are in the repository now (not as of the last index run)."""
        repo = get_repo(c, rid)
        warning = None
        if repo.source_url:
            try:
                return remotes.remote_branches(c, rid)
            except RemoteError as exc:
                # Offline or signed out: fall back to the branches already downloaded.
                warning = f"Showing downloaded branches only: {exc}"
        try:
            git = git_for(repo)
            refs = git.refs()
            head = git.head()
        except (GitError, OSError) as exc:
            raise HTTPException(409, f"repository is not readable: {exc}") from exc
        indexed = {
            r[0] for r in c.execute("SELECT sha FROM commits WHERE repository_id = ?", (rid,))
        }
        out = []
        for ref in refs:
            if ref.kind not in ("branch", "remote") or ref.name.endswith("/HEAD"):
                continue
            prefix = "refs/heads/" if ref.kind == "branch" else "refs/remotes/"
            out.append(
                {
                    "ref": ref.name,
                    "name": ref.name.removeprefix(prefix),
                    "kind": ref.kind,
                    "sha": ref.sha,
                    "current": ref.name == head,
                    "indexed": ref.sha in indexed,
                }
            )
        out.sort(key=lambda b: (b["kind"] != "branch", not b["current"], b["name"].lower()))
        return {"head": head, "branches": out, "remote": False, "warning": warning}

    @app.post("/api/repositories/{rid}/index")
    def index(rid: int, c: Conn, req: Annotated[IndexRequest | None, Body()] = None):
        return {"job_id": start_index(c, rid, req)}

    @app.get("/api/repositories/{rid}/auto-fetch")
    def auto_fetch_status(rid: int, c: Conn):
        repo = get_repo(c, rid)
        return autofetch.status(c, rid, repo.settings, fetcher.errors.get(rid))

    @app.get("/api/jobs/{job_id}")
    def job(job_id: int):
        info = jobs.get(job_id)
        if info is None:
            raise HTTPException(404, "job not found")
        return info

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: int):
        if jobs.get(job_id) is None:
            raise HTTPException(404, "job not found")
        return {"cancelled": jobs.cancel(job_id)}

    @app.get("/api/commits")
    def commits(
        c: Conn,
        repository_id: int,
        limit: int = Query(200, ge=1, le=2000),
        offset: int = Query(0, ge=0),
        path: str | None = None,
        revision: str | None = None,
    ):
        return history.list_commits(c, repository_id, limit, offset, path, revision)

    @app.get("/api/commits/{rev:path}")
    def commit(rev: str, c: Conn, repository_id: int):
        return history.commit_detail(c, repository_id, rev)

    @app.get("/api/hotspots")
    def hotspots(
        c: Conn, repository_id: int, path: str | None = None, limit: int = Query(30, le=200)
    ):
        return history.hotspots(c, repository_id, limit, path)

    @app.get("/api/tree")
    def tree(c: Conn, repository_id: int, revision: str | None = None):
        return history.tree(c, repository_id, revision)

    @app.get("/api/file")
    def file(c: Conn, repository_id: int, path: str, revision: str | None = None):
        return history.file_at(c, repository_id, revision, path)

    @app.get("/api/file-diff")
    def file_diff(
        c: Conn,
        repository_id: int,
        head: str,
        base: str | None = None,
        old_path: str | None = None,
        new_path: str | None = None,
    ):
        return history.file_diff(c, repository_id, base, head, old_path, new_path)

    @app.get("/api/symbols")
    def symbols(
        c: Conn,
        repository_id: int,
        revision: str | None = None,
        q: str | None = None,
        path: str | None = None,
        kind: str | None = None,
        limit: int = Query(500, ge=1, le=5000),
    ):
        return history.list_symbols(c, repository_id, revision, q, path, kind, limit)

    @app.get("/api/symbols/{version_id}")
    def symbol(version_id: int, c: Conn, repository_id: int):
        return history.symbol_detail(c, repository_id, version_id)

    @app.get("/api/symbols/{version_id}/lineage")
    def symbol_lineage(
        version_id: int, c: Conn, repository_id: int, include_identical: bool = False
    ):
        return history.lineage(c, repository_id, version_id, include_identical)

    @app.get("/api/graph")
    def dependency_graph(
        c: Conn,
        repository_id: int,
        revision: str | None = None,
        root: str | None = None,
        depth: int = Query(1, ge=0, le=4),
        include_unresolved: bool = True,
        max_nodes: int = Query(150, ge=10, le=500),
    ):
        return graph.neighborhood(
            c, repository_id, revision, root, depth, include_unresolved, max_nodes
        )

    @app.post("/api/compare")
    def compare(req: CompareRequest, c: Conn):
        return compare_svc.compare(
            c, req.repository_id, req.base, req.head, req.path, mode=req.mode
        )

    @app.post("/api/branch-summary")
    def branch_summary(req: BranchSummaryRequest, c: Conn):
        return branch_summary_svc.summarize_branch(
            c, req.repository_id, req.base, req.head, model=req.model.model_dump()
        )

    @app.post("/api/search")
    def run_search(req: SearchRequest, c: Conn):
        return search.search(
            c, req.repository_id, req.query, req.revision, tuple(req.kinds), req.limit, req.rerank
        )

    @app.post("/api/questions")
    def questions(req: QuestionRequest, c: Conn):
        repo = get_repo(c, req.repository_id)
        use_pr = req.use_pr_metadata or bool(repo.settings.get("enable_pr_metadata"))
        return evidence.answer_question(
            c,
            req.repository_id,
            req.question,
            req.revision,
            req.version_id,
            model=req.model.model_dump(),
            pr_lookup=pulls.lookup_fn(c, repo, use_pr),
        )

    @app.post("/api/export")
    def export_dossier(req: ExportRequest, c: Conn):
        if req.kind == "question" and not req.question:
            raise HTTPException(400, "question is required")
        if req.kind == "symbol" and req.version_id is None:
            raise HTTPException(400, "version_id is required")
        if req.kind == "compare" and not (req.base and req.head):
            raise HTTPException(400, "base and head are required")
        payload = req.model_dump()
        payload["model"] = req.model.model_dump()
        dossier = export.build_dossier(c, req.repository_id, payload)
        if req.format == "markdown":
            return PlainTextResponse(export.to_markdown(dossier), media_type="text/markdown")
        return Response(export.to_json(dossier), media_type="application/json")

    dist = _web_dist()
    if dist is not None:

        @app.get("/{full_path:path}", include_in_schema=False)
        def spa(full_path: str):
            if full_path.startswith("api/"):
                raise HTTPException(404)
            candidate = (dist / full_path).resolve()
            if full_path and candidate.is_file() and candidate.is_relative_to(dist.resolve()):
                # Vite puts a content hash in asset names, so they never change in place.
                hashed = full_path.startswith("assets/")
                headers = {"Cache-Control": "public, max-age=31536000, immutable"} if hashed else {}
                return FileResponse(candidate, headers=headers)
            # The page names the current asset hashes: always revalidate it after an upgrade.
            return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})

    return app
