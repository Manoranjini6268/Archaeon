"""Read-only access to a Git object store through the Git CLI.

Every call uses an argument array (never a shell string), a sanitized environment and
configuration overrides that disable anything able to execute repository-controlled
programs (hooks, fsmonitor, external diff/textconv drivers, pagers, credential
prompts). Output carrying paths is always requested NUL-delimited (``-z``).
"""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
import threading
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

DEFAULT_TIMEOUT_S = 120.0
MAX_BLOB_BYTES = 2 * 1024 * 1024

_SHA_RE = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")

# Configuration overrides applied to every invocation. Command-line ``-c`` wins over
# repository-local config, so a hostile ``.git/config`` cannot re-enable these.
_SAFE_CONFIG: tuple[str, ...] = (
    "core.fsmonitor=false",
    f"core.hooksPath={os.devnull}",
    "core.pager=cat",
    "core.quotePath=false",
    "core.untrackedCache=false",
    "diff.external=",
    "log.showSignature=false",
    "protocol.allow=never",
    "gc.auto=0",
    "maintenance.auto=false",
)

# Environment variables that would redirect Git to another repository or inject config.
_STRIPPED_ENV_PREFIXES = ("GIT_",)


class GitError(RuntimeError):
    """A Git command failed or produced output we refuse to trust."""


class NotARepositoryError(GitError):
    pass


def is_sha(value: str) -> bool:
    return bool(_SHA_RE.match(value))


def _safe_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(_STRIPPED_ENV_PREFIXES)}
    env.update(
        {
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_PAGER": "cat",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_ASKPASS": "",
            "SSH_ASKPASS": "",
            "LC_ALL": "C",
            "LANG": "C",
        }
    )
    return env


def _decode(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")


@dataclass(frozen=True, slots=True)
class Ref:
    name: str
    sha: str  # peeled commit sha (annotated tags are peeled)
    kind: str  # "branch" | "remote" | "tag" | "other"


@dataclass(frozen=True, slots=True)
class CommitInfo:
    sha: str
    parents: tuple[str, ...]
    tree: str
    author_name: str
    author_email: str
    authored_at: str
    committer_name: str
    committer_email: str
    committed_at: str
    message: str


@dataclass(frozen=True, slots=True)
class TreeEntry:
    mode: str
    type: str  # "blob" | "commit" (submodule) | "tree"
    sha: str
    size: int | None
    path: str
    raw_path: bytes


@dataclass(frozen=True, slots=True)
class FileChange:
    status: str  # A, D, M, T, R, C (single letter)
    similarity: int | None  # for R/C, 0-100
    old_mode: str
    new_mode: str
    old_sha: str | None
    new_sha: str | None
    old_path: str | None
    new_path: str | None


_NULL_SHA_RE = re.compile(r"^0+$")


class GitRepository:
    """A handle on a local repository. All methods are read-only."""

    def __init__(self, path: str | os.PathLike[str], timeout: float = DEFAULT_TIMEOUT_S):
        self.path = Path(path).resolve()
        self.timeout = timeout
        if not self.path.is_dir():
            raise NotARepositoryError(f"not a directory: {self.path}")
        try:
            git_dir = self._text("rev-parse", "--absolute-git-dir").strip()
        except GitError as exc:
            raise NotARepositoryError(f"not a git repository: {self.path}") from exc
        self.git_dir = Path(git_dir)
        # A path inside a working tree means the whole repository; bare repositories
        # have no top level and keep their own path.
        with contextlib.suppress(GitError):
            top = self._text("rev-parse", "--show-toplevel").strip()
            if top:
                self.path = Path(top).resolve()

    # -- process plumbing -------------------------------------------------------------

    def _argv(self, args: Sequence[str]) -> list[str]:
        argv = ["git", "--no-pager", "-C", str(self.path)]
        for item in _SAFE_CONFIG:
            argv += ["-c", item]
        argv += list(args)
        return argv

    def run(self, *args: str, input: bytes | None = None, check: bool = True) -> bytes:
        try:
            proc = subprocess.run(
                self._argv(args),
                input=input,
                capture_output=True,
                env=_safe_env(),
                timeout=self.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise GitError(f"git {args[0]} timed out after {self.timeout}s") from exc
        except FileNotFoundError as exc:
            raise GitError("git executable not found on PATH") from exc
        if check and proc.returncode != 0:
            raise GitError(
                f"git {args[0]} failed ({proc.returncode}): {_decode(proc.stderr).strip()}"
            )
        return proc.stdout

    def _text(self, *args: str) -> str:
        return _decode(self.run(*args))

    # -- repository metadata -----------------------------------------------------------

    def is_shallow(self) -> bool:
        return self._text("rev-parse", "--is-shallow-repository").strip() == "true"

    def shallow_commits(self) -> set[str]:
        """Commits whose parents were cut off by a shallow clone (``.git/shallow``)."""
        path = self._text("rev-parse", "--git-path", "shallow").strip()
        shallow = Path(path) if Path(path).is_absolute() else self.path / path
        try:
            text = shallow.read_text(encoding="ascii", errors="ignore")
        except OSError:
            return set()
        return {line.strip() for line in text.splitlines() if is_sha(line.strip())}

    def origin_url(self) -> str | None:
        out = self.run("config", "--get", "remote.origin.url", check=False)
        url = _decode(out).strip()
        return url or None

    def root_commits(self, rev: str = "HEAD") -> list[str]:
        out = self._text("rev-list", "--max-parents=0", "--end-of-options", rev)
        return sorted(line for line in out.split() if line)

    def head(self) -> str | None:
        out = self.run("symbolic-ref", "-q", "HEAD", check=False)
        name = _decode(out).strip()
        return name or None

    def resolve(self, rev: str) -> str:
        """Resolve a revision expression to a full commit SHA."""
        if rev.startswith("-"):
            raise GitError(f"refusing revision that looks like an option: {rev!r}")
        out = self._text(
            "rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}^{{commit}}"
        )
        sha = out.strip()
        if not is_sha(sha):
            raise GitError(f"unknown revision: {rev!r}")
        return sha

    def refs(self) -> list[Ref]:
        fmt = "%(refname)%00%(objectname)%00%(objecttype)%00%(*objectname)%00%(*objecttype)"
        out = self._text("for-each-ref", f"--format={fmt}")
        refs: list[Ref] = []
        for line in out.splitlines():
            if not line:
                continue
            name, sha, otype, peeled, ptype = line.split("\x00")
            if otype == "tag":
                if ptype != "commit":
                    continue
                sha = peeled
            elif otype != "commit":
                continue
            if name.startswith("refs/heads/"):
                kind = "branch"
            elif name.startswith("refs/remotes/"):
                kind = "remote"
            elif name.startswith("refs/tags/"):
                kind = "tag"
            else:
                kind = "other"
            refs.append(Ref(name=name, sha=sha, kind=kind))
        return refs

    # -- history ---------------------------------------------------------------------

    _LOG_FIELDS = ("%H", "%P", "%T", "%an", "%ae", "%aI", "%cn", "%ce", "%cI", "%B")

    def iter_commits(
        self,
        revs: Iterable[str],
        *,
        max_count: int | None = None,
        first_parent: bool = False,
        oldest_first: bool = True,
    ) -> Iterator[CommitInfo]:
        """Yield commits reachable from ``revs`` in topological order.

        With ``max_count`` the newest N commits (in topological order) are selected;
        ``oldest_first`` then yields them parents-before-children.
        """
        args = [
            "log",
            "-z",
            "--no-color",
            "--no-decorate",
            "--no-show-signature",
            "--topo-order",
            "--format=" + "%x1f".join(self._LOG_FIELDS),
        ]
        if first_parent:
            args.append("--first-parent")
        if max_count is not None:
            args.append(f"--max-count={int(max_count)}")
        if oldest_first:
            args.append("--reverse")
        rev_list = list(revs)
        for rev in rev_list:
            if rev.startswith("-"):
                raise GitError(f"refusing revision that looks like an option: {rev!r}")
        args += ["--end-of-options", *rev_list, "--"]
        raw = self.run(*args)
        for record in raw.split(b"\x00"):
            if not record.strip():
                continue
            parts = _decode(record).split("\x1f", len(self._LOG_FIELDS) - 1)
            if len(parts) != len(self._LOG_FIELDS):
                raise GitError("unexpected git log record shape")
            sha, parents, tree, an, ae, ad, cn, ce, cd, msg = parts
            sha = sha.lstrip("\n")
            yield CommitInfo(
                sha=sha,
                parents=tuple(p for p in parents.split() if p),
                tree=tree,
                author_name=an,
                author_email=ae,
                authored_at=ad,
                committer_name=cn,
                committer_email=ce,
                committed_at=cd,
                message=msg,
            )

    def ls_tree(self, treeish: str) -> list[TreeEntry]:
        """Recursively list a tree. Paths are decoded as UTF-8 with replacement."""
        raw = self.run("ls-tree", "-r", "-z", "-l", "--full-tree", "--end-of-options", treeish)
        entries: list[TreeEntry] = []
        for record in raw.split(b"\x00"):
            if not record:
                continue
            meta, _, raw_path = record.partition(b"\t")
            mode, otype, sha, size = _decode(meta).split(maxsplit=3)
            entries.append(
                TreeEntry(
                    mode=mode,
                    type=otype,
                    sha=sha,
                    size=None if size.strip() == "-" else int(size),
                    path=_decode(raw_path),
                    raw_path=raw_path,
                )
            )
        return entries

    def diff_tree(
        self, old: str | None, new: str, *, find_renames: bool = True
    ) -> list[FileChange]:
        """Raw changes from ``old`` to ``new`` (``old=None`` diffs a root commit)."""
        args = ["diff-tree", "-r", "-z", "--raw", "--no-ext-diff", "--no-textconv", "--no-color"]
        if find_renames:
            args.append("-M50%")
        else:
            args.append("--no-renames")
        if old is None:
            args += ["--root", "--end-of-options", new]
        else:
            args += ["--end-of-options", old, new]
        tokens = self.run(*args).split(b"\x00")
        changes: list[FileChange] = []
        i = 0
        while i < len(tokens):
            head = tokens[i]
            if not head.startswith(b":"):
                i += 1  # commit header line emitted for --root
                continue
            old_mode, new_mode, old_sha, new_sha, status = _decode(head[1:]).split()
            letter = status[0]
            similarity = int(status[1:]) if len(status) > 1 and status[1:].isdigit() else None
            if letter in ("R", "C"):
                old_path, new_path = _decode(tokens[i + 1]), _decode(tokens[i + 2])
                i += 3
            else:
                path = _decode(tokens[i + 1])
                old_path = None if letter == "A" else path
                new_path = None if letter == "D" else path
                i += 2
            changes.append(
                FileChange(
                    status=letter,
                    similarity=similarity,
                    old_mode=old_mode,
                    new_mode=new_mode,
                    old_sha=None if _NULL_SHA_RE.match(old_sha) else old_sha,
                    new_sha=None if _NULL_SHA_RE.match(new_sha) else new_sha,
                    old_path=old_path,
                    new_path=new_path,
                )
            )
        return changes

    def blob_reader(self) -> BlobReader:
        return BlobReader(self)


class BlobReader:
    """Streams blob contents through one long-lived ``git cat-file --batch`` process."""

    def __init__(self, repo: GitRepository, max_bytes: int = MAX_BLOB_BYTES):
        self._repo = repo
        self._max_bytes = max_bytes
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None

    def __enter__(self) -> BlobReader:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _ensure(self) -> subprocess.Popen[bytes]:
        if self._proc is None or self._proc.poll() is not None:
            self._proc = subprocess.Popen(
                self._repo._argv(["cat-file", "--batch"]),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=_safe_env(),
            )
        return self._proc

    def read(self, sha: str) -> bytes | None:
        """Return blob bytes, or ``None`` if missing, not a blob, or over the size cap."""
        if not is_sha(sha):
            raise GitError(f"invalid object id: {sha!r}")
        with self._lock:
            proc = self._ensure()
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(sha.encode("ascii") + b"\n")
            proc.stdin.flush()
            header = proc.stdout.readline()
            if not header:
                raise GitError("cat-file process exited unexpectedly")
            parts = header.split()
            if len(parts) == 2 and parts[1] == b"missing":
                return None
            _, otype, size_s = parts
            size = int(size_s)
            data = proc.stdout.read(size)
            proc.stdout.read(1)  # trailing LF
            if otype != b"blob" or size > self._max_bytes:
                return None
            return data

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
            proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            proc.kill()
        finally:
            if proc.stdout:
                proc.stdout.close()
