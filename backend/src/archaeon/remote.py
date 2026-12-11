"""Remote repositories: list branches from a URL and keep a managed, bare copy.

Archaeon reads history from a local object store. For a URL it keeps its own bare
clone (no working tree, so no files are ever checked out) under the clones folder,
downloads only the branches the user picked, and updates them on later index runs.

Safety rules:
- only ``https://`` and SSH URLs are accepted (``file://`` only when
  ``ARCHAEON_ALLOW_FILE_REMOTES=1``, used by tests); ``ext::`` and other transports
  are refused by ``protocol.allow=never``;
- credentials are never accepted inside the URL and never stored: sign-in comes
  from Git's own credential helper, which is never allowed to prompt;
- submodules are not fetched and hooks never run.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from archaeon.gitio import GitError, is_sha

LS_REMOTE_TIMEOUT_S = 60.0
ENV_CLONES = "ARCHAEON_CLONES"
ENV_ALLOW_FILE = "ARCHAEON_ALLOW_FILE_REMOTES"

_NAME = r"[A-Za-z0-9_.~-]+"
_HOST = r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::\d{1,5})?"
_REPO_PATH = rf"{_NAME}(?:/{_NAME})*?"
_HTTPS = re.compile(
    rf"^https://(?:(?P<user>[^@/\s]+)@)?(?P<host>{_HOST})/(?P<path>{_REPO_PATH})(?:\.git)?/?$"
)
_SSH_URL = re.compile(
    rf"^ssh://(?:(?P<user>{_NAME})@)?(?P<host>{_HOST})/(?P<path>{_REPO_PATH})(?:\.git)?/?$"
)
_SCP = re.compile(
    rf"^(?P<user>{_NAME})@(?P<host>[A-Za-z0-9.-]+):(?P<path>{_REPO_PATH})(?:\.git)?/?$"
)
_BARE_HOST = re.compile(
    rf"^(?P<host>[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)/(?P<path>{_NAME}/{_NAME})(?:\.git)?/?$"
)
_PROGRESS = re.compile(r"(Counting|Compressing|Receiving|Resolving) objects:\s+(\d+)%")

# Remote operations use the same lock-down as local reads, plus transport limits.
_REMOTE_CONFIG: tuple[str, ...] = (
    "core.fsmonitor=false",
    f"core.hooksPath={os.devnull}",
    "core.pager=cat",
    "gc.auto=0",
    "maintenance.auto=false",
    "protocol.allow=never",
    "protocol.https.allow=always",
    "protocol.ssh.allow=always",
    "fetch.recurseSubmodules=false",
    "submodule.recurse=false",
    "credential.interactive=false",
)


class RemoteError(GitError):
    """A remote URL was refused or a download failed; the message is user-facing."""


@dataclass(frozen=True, slots=True)
class RemoteURL:
    url: str  # canonical URL passed to Git (no credentials)
    host: str  # host name, lowercased, without port
    path: str  # owner/repo (or deeper groups), without .git
    scheme: str  # "https" | "ssh" | "file"

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]

    @property
    def web_url(self) -> str | None:
        if self.scheme == "file":
            return None
        return f"https://{self.host}/{self.path}"

    @property
    def github_slug(self) -> str | None:
        if self.host == "github.com" and self.path.count("/") == 1:
            return self.path
        return None


def _clean(path: str) -> str:
    path = path.rstrip("/").removesuffix(".git")
    if not path or path.startswith(".") or "/." in path:
        raise RemoteError("the repository path in the URL is not valid")
    return path


def _file_remotes_allowed() -> bool:
    return os.environ.get(ENV_ALLOW_FILE) == "1"


def parse_remote_url(raw: str) -> RemoteURL:
    """Validate a user-typed repository URL and return its canonical form."""
    text = (raw or "").strip()
    if not text:
        raise RemoteError("enter a repository URL")
    if len(text) > 512 or any(ch.isspace() or ord(ch) < 32 for ch in text):
        raise RemoteError("the URL contains spaces or control characters")
    if text.startswith("-") or "::" in text:
        raise RemoteError("unsupported URL; use an https:// or SSH address")

    if text.startswith("file://"):
        if not _file_remotes_allowed():
            raise RemoteError("file:// URLs are not supported; import the folder as a local path")
        path = text.removeprefix("file://")
        return RemoteURL(url=text, host="", path=Path(path.rstrip("/")).name, scheme="file")

    if text.startswith("http://"):
        raise RemoteError("use https:// (plain http is not supported)")

    if m := _HTTPS.match(text):
        if m.group("user"):
            raise RemoteError(
                "remove the user name or token from the URL; Archaeon uses the sign-in Git "
                "has already saved and never stores credentials"
            )
        host, path = m.group("host").lower(), _clean(m.group("path"))
        return RemoteURL(
            url=f"https://{host}/{path}.git", host=host.split(":")[0], path=path, scheme="https"
        )
    if m := _SSH_URL.match(text):
        user = m.group("user") or "git"
        host, path = m.group("host").lower(), _clean(m.group("path"))
        return RemoteURL(
            url=f"ssh://{user}@{host}/{path}.git", host=host.split(":")[0], path=path, scheme="ssh"
        )
    if m := _SCP.match(text):
        host, path = m.group("host").lower(), _clean(m.group("path"))
        return RemoteURL(
            url=f"{m.group('user')}@{host}:{path}.git", host=host, path=path, scheme="ssh"
        )
    if m := _BARE_HOST.match(text):  # "github.com/owner/repo"
        host, path = m.group("host").lower(), _clean(m.group("path"))
        return RemoteURL(url=f"https://{host}/{path}.git", host=host, path=path, scheme="https")
    raise RemoteError(
        "not a repository URL; expected something like https://github.com/owner/repo "
        "or git@github.com:owner/repo.git"
    )


def looks_like_url(text: str) -> bool:
    t = text.strip()
    return t.startswith(("https://", "http://", "ssh://", "git@", "file://")) or bool(
        _BARE_HOST.match(t)
    )


# -- process plumbing ------------------------------------------------------------------


def _remote_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        {
            # Never prompt: the server has no terminal and must not block on a dialog.
            "GIT_TERMINAL_PROMPT": "0",
            "GCM_INTERACTIVE": "never",
            "GIT_ASKPASS": "",
            "SSH_ASKPASS": "",
            "GIT_SSH_COMMAND": "ssh -o BatchMode=yes",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "LC_ALL": "C",
            "LANG": "C",
        }
    )
    return env


def _argv(args: list[str], cwd: Path | None = None) -> list[str]:
    argv = ["git", "--no-pager"]
    if cwd is not None:
        argv += ["-C", str(cwd)]
    config = list(_REMOTE_CONFIG)
    if _file_remotes_allowed():
        config.append("protocol.file.allow=always")
    for item in config:
        argv += ["-c", item]
    return argv + args


def friendly_error(stderr: str, url: str) -> str:
    """Turn Git's stderr into an actionable message (never echoing credentials)."""
    low = stderr.lower()
    sign_in = f"Run `git ls-remote {url}` once in a terminal to sign in, then try again."
    if "repository not found" in low or ("not found" in low and "remote" in low):
        return (
            f"Repository not found, or it is private and Git has no saved sign-in for it. {sign_in}"
        )
    if any(
        s in low
        for s in (
            "authentication failed",
            "could not read username",
            "could not read password",
            "terminal prompts disabled",
            "permission denied",
            "access denied",
            "403",
        )
    ):
        return (
            f"Sign-in needed: Git has no saved credentials that can read this repository. {sign_in}"
        )
    if "host key verification failed" in low:
        return f"The SSH host is not trusted yet. Connect once with `ssh -T {url.split(':')[0]}`, then try again."
    if "could not resolve host" in low or "unable to access" in low or "timed out" in low:
        return "Could not reach the server. Check the URL and your network connection."
    if "couldn't find remote ref" in low:
        ref = re.search(r"couldn't find remote ref (\S+)", stderr, re.I)
        return f"Branch {ref.group(1) if ref else ''} no longer exists on the remote.".replace(
            "  ", " "
        )
    lines = [line for line in stderr.strip().splitlines() if line.strip()]
    return lines[-1] if lines else "git failed"


# -- branch listing --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RemoteBranch:
    name: str
    sha: str


def list_remote_branches(remote: RemoteURL, timeout: float = LS_REMOTE_TIMEOUT_S) -> dict:
    """Branches and default branch of a remote, without downloading any history."""
    try:
        proc = subprocess.run(
            _argv(["ls-remote", "--symref", "--", remote.url, "HEAD", "refs/heads/*"]),
            capture_output=True,
            env=_remote_env(),
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RemoteError("the server did not answer in time") from exc
    except FileNotFoundError as exc:
        raise RemoteError("git executable not found on PATH") from exc
    out = proc.stdout.decode("utf-8", errors="replace")
    if proc.returncode != 0:
        raise RemoteError(friendly_error(proc.stderr.decode("utf-8", errors="replace"), remote.url))
    default = None
    branches: list[RemoteBranch] = []
    for line in out.splitlines():
        if line.startswith("ref: ") and line.endswith("\tHEAD"):
            target = line[5:].split("\t", 1)[0]
            default = target.removeprefix("refs/heads/")
            continue
        sha, _, ref = line.partition("\t")
        if ref.startswith("refs/heads/") and is_sha(sha):
            branches.append(RemoteBranch(name=ref.removeprefix("refs/heads/"), sha=sha))
    branches.sort(key=lambda b: (b.name != default, b.name.lower()))
    return {"default_branch": default, "branches": branches}


def github_size_kb(remote: RemoteURL, timeout: float = 5.0) -> int | None:
    """Repository size reported by the GitHub API (public repos), or None."""
    slug = remote.github_slug
    if not slug:
        return None
    req = urllib.request.Request(
        f"https://api.github.com/repos/{slug}",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "archaeon"},
    )
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - fixed https host
            data = json.loads(resp.read(1_000_000))
    except (urllib.error.URLError, OSError, ValueError):
        return None
    size = data.get("size") if isinstance(data, dict) else None
    return int(size) if isinstance(size, int) else None


# -- managed clones --------------------------------------------------------------------


def clones_root(db_path: Path | None = None) -> Path:
    override = os.environ.get(ENV_CLONES)
    if override:
        return Path(override).resolve()
    if db_path is not None and str(db_path) != ":memory:":
        return (Path(db_path).resolve().parent / "clones").resolve()
    return (Path.home() / ".archaeon" / "clones").resolve()


def managed_path(root: Path, remote: RemoteURL) -> Path:
    parts = [remote.host or "local", *remote.path.split("/")]
    safe = [re.sub(r"[^A-Za-z0-9_.-]", "_", p).strip(".") or "_" for p in parts]
    safe[-1] += ".git"
    path = root.joinpath(*safe).resolve()
    if not path.is_relative_to(root):
        raise RemoteError("refusing a URL that maps outside the clones folder")
    return path


def is_managed(path: str | Path, root: Path) -> bool:
    try:
        return Path(path).resolve().is_relative_to(root.resolve())
    except OSError:
        return False


def ensure_bare_clone(path: Path, remote: RemoteURL) -> None:
    """Create an empty bare repository pointing at the remote (idempotent)."""
    if not (path / "HEAD").exists():
        path.mkdir(parents=True, exist_ok=True)
        _run_quick(["init", "--bare", "--quiet", str(path)])
    _run_quick(["config", "remote.origin.url", remote.url], cwd=path)
    # No default refspec: only explicitly chosen branches are ever downloaded.
    _run_quick(["config", "--unset-all", "remote.origin.fetch"], cwd=path, check=False)


def set_head(path: Path, branch: str) -> None:
    _run_quick(["symbolic-ref", "HEAD", f"refs/heads/{branch}"], cwd=path)


def _run_quick(args: list[str], cwd: Path | None = None, check: bool = True) -> str:
    proc = subprocess.run(
        _argv(args, cwd), capture_output=True, env=_remote_env(), timeout=60, check=False
    )
    if check and proc.returncode != 0:
        raise RemoteError(proc.stderr.decode("utf-8", errors="replace").strip() or "git failed")
    return proc.stdout.decode("utf-8", errors="replace")


ProgressFn = Callable[[int, str], None]


def fetch_branches(
    path: Path,
    remote: RemoteURL,
    branches: list[str],
    progress: ProgressFn | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> None:
    """Download full history for ``branches`` into ``refs/heads/*`` of the bare clone."""
    if not branches:
        raise RemoteError("choose at least one branch")
    for b in branches:
        if b.startswith("-") or ".." in b or not re.fullmatch(r"[A-Za-z0-9._/+@-]+", b):
            raise RemoteError(f"invalid branch name: {b!r}")
    progress = progress or (lambda pct, msg: None)
    should_cancel = should_cancel or (lambda: False)
    # A fetch left half-done by a crash may leave a shallow file behind; full history wanted.
    args = ["fetch", "--no-tags", "--progress", "--no-write-fetch-head"]
    if (path / "shallow").exists():
        args.append("--unshallow")
    refspecs = [f"+refs/heads/{b}:refs/heads/{b}" for b in branches]
    proc = subprocess.Popen(
        _argv([*args, "--", remote.url, *refspecs], path),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        env=_remote_env(),
    )
    tail: list[str] = []
    cancelled = threading.Event()

    def watch() -> None:
        while proc.poll() is None:
            if should_cancel():
                cancelled.set()
                proc.kill()
                return
            cancelled.wait(0.25)

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    assert proc.stderr is not None
    buf = b""
    while chunk := proc.stderr.read1(4096):  # type: ignore[attr-defined]
        buf += chunk
        *lines, buf = re.split(rb"[\r\n]", buf)
        for raw in lines:
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            tail = (tail + [line])[-20:]
            m = _PROGRESS.search(line)
            if m:
                phase, pct = m.group(1), int(m.group(2))
                # Receiving dominates; map phases onto one 0-100 bar.
                overall = {
                    "Counting": pct // 20,
                    "Compressing": 5 + pct // 20,
                    "Receiving": 10 + pct * 8 // 10,
                    "Resolving": 90 + pct // 10,
                }[phase]
                progress(min(overall, 100), f"downloading: {phase.lower()} objects {pct}%")
    code = proc.wait()
    cancelled.set()
    watcher.join(1)
    if should_cancel():
        raise RemoteError("download cancelled")
    if code != 0:
        raise RemoteError(friendly_error("\n".join(tail), remote.url))
    progress(100, "download complete")


def remove_clone(path: Path, root: Path) -> None:
    """Delete a managed clone; refuses anything outside the clones folder."""
    path = Path(path).resolve()
    if not path.is_relative_to(root.resolve()) or path == root.resolve():
        raise RemoteError("refusing to delete a folder outside the clones folder")
    if not path.exists():
        return

    def unlock(func, p, _exc):  # pack files are read-only on Windows
        os.chmod(p, stat.S_IWRITE)
        func(p)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=unlock)
    else:
        shutil.rmtree(path, onerror=unlock)
    # Tidy empty owner/host folders left behind.
    parent = path.parent
    while parent != root.resolve() and parent.is_relative_to(root.resolve()):
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent
