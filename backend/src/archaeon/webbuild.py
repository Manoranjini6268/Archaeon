"""Keep the bundled workbench UI in step with its source when running from a checkout.

The built UI (``archaeon/web_dist``) is not committed, so after pulling new code the
server would otherwise keep serving an older build. Installed packages have no ``web/``
folder next to them and are never checked.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

# Files whose changes need a rebuild, relative to web/.
_INPUTS = (
    "src",
    "index.html",
    "package.json",
    "package-lock.json",
    "tsconfig.json",
    "vite.config.ts",
    "vite.config.js",
)


@dataclass(frozen=True)
class BuildState:
    web: Path  # the web/ source folder
    dist: Path  # where the build goes
    reason: str | None  # why a rebuild is needed, None when up to date


def package_dist() -> Path:
    return Path(str(resources.files("archaeon") / "web_dist"))


def source_dir(dist: Path | None = None) -> Path | None:
    """The web/ folder of the checkout this package runs from, if any."""
    dist = dist or package_dist()
    # backend/src/archaeon/web_dist -> <checkout>/web
    web = dist.parent.parent.parent.parent / "web"
    return web if (web / "package.json").is_file() and (web / "src").is_dir() else None


def _newest(paths: list[Path]) -> tuple[float, Path | None]:
    newest, which = 0.0, None
    for root in paths:
        if not root.exists():
            continue
        files = [root] if root.is_file() else (p for p in root.rglob("*") if p.is_file())
        for f in files:
            mtime = f.stat().st_mtime
            if mtime > newest:
                newest, which = mtime, f
    return newest, which


def check(dist: Path | None = None) -> BuildState | None:
    """Whether the UI build is missing or older than its source; None outside a checkout."""
    if os.environ.get("ARCHAEON_WEB_DIST"):
        return None  # a build chosen by hand is served as it is
    dist = dist or package_dist()
    web = source_dir(dist)
    if web is None:
        return None
    index = dist / "index.html"
    if not index.is_file():
        return BuildState(web, dist, "the workbench UI has not been built")
    newest, which = _newest([web / name for name in _INPUTS])
    if newest > index.stat().st_mtime and which is not None:
        changed = which.relative_to(web).as_posix()
        return BuildState(web, dist, f"web/{changed} changed after the UI was last built")
    return BuildState(web, dist, None)


def build_command() -> list[str] | None:
    npm = shutil.which("npm")
    return [npm, "run", "build"] if npm else None


def rebuild(state: BuildState) -> tuple[bool, str]:
    """Run ``npm run build`` in web/; (succeeded, message)."""
    cmd = build_command()
    if cmd is None:
        return False, "npm was not found"
    if not (state.web / "node_modules").is_dir():
        return False, "web packages are not installed (run `npm ci` in web/)"
    proc = subprocess.run(cmd, cwd=state.web, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-5:]
        return False, "npm run build failed:\n" + "\n".join(tail)
    return True, "rebuilt the workbench UI"
