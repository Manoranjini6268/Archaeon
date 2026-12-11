from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

_ENV = {
    "GIT_AUTHOR_NAME": "Fixture Author",
    "GIT_AUTHOR_EMAIL": "author@example.invalid",
    "GIT_COMMITTER_NAME": "Fixture Author",
    "GIT_COMMITTER_EMAIL": "author@example.invalid",
    "GIT_CONFIG_NOSYSTEM": "1",
}


class RepoBuilder:
    """Tiny helper for building throwaway Git repositories in tests."""

    def __init__(self, path: Path):
        self.path = path
        self._tick = 0
        path.mkdir(parents=True, exist_ok=True)
        self.git("init", "-q", "-b", "main")
        self.git("config", "core.autocrlf", "false")

    def git(self, *args: str) -> str:
        self._tick += 1
        env = {**os.environ, **_ENV}
        stamp = f"2024-01-01T00:00:{self._tick % 60:02d}+00:00"
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = stamp
        out = subprocess.run(
            ["git", "-C", str(self.path), *args],
            check=True,
            capture_output=True,
            env=env,
        )
        return out.stdout.decode()

    def write(self, rel: str, content: str) -> None:
        target = self.path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")

    def remove(self, rel: str) -> None:
        self.git("rm", "-q", rel)

    def move(self, src: str, dst: str) -> None:
        (self.path / dst).parent.mkdir(parents=True, exist_ok=True)
        self.git("mv", src, dst)

    def stage_raw(self, rel: str, content: bytes, mode: str = "100644") -> None:
        """Stage a path that may be impossible to create on this filesystem."""
        env = {**os.environ, **_ENV}
        sha = (
            subprocess.run(
                ["git", "-C", str(self.path), "hash-object", "-w", "--stdin"],
                input=content,
                check=True,
                capture_output=True,
                env=env,
            )
            .stdout.decode()
            .strip()
        )
        self.git(
            "-c",
            "core.protectNTFS=false",
            "update-index",
            "--add",
            "--cacheinfo",
            f"{mode},{sha},{rel}",
        )

    def commit_index(self, message: str) -> str:
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD").strip()

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD").strip()


@pytest.fixture
def repo_builder(tmp_path: Path) -> RepoBuilder:
    return RepoBuilder(tmp_path / "repo")


AUTH_V1 = """def validate(token):
    if not token:
        raise ValueError("empty")
    return token.strip()


def helper(x):
    return x * 2
"""

AUTH_V2 = '''from app.util import normalize


def validate(token, strict=False):
    """Validate a token; reject whitespace when strict."""
    if not token:
        raise ValueError("empty")
    if strict and " " in token:
        raise ValueError("whitespace")
    return normalize(token)


def helper(x):
    return x * 2
'''


@pytest.fixture
def sample_history(repo_builder):
    """Four-commit history: add, modify with a documented reason, move, file rename."""
    rb = repo_builder
    rb.write("app/__init__.py", "")
    rb.write("app/util.py", "def normalize(v):\n    return v.strip()\n")
    rb.write("app/auth.py", AUTH_V1)
    c1 = rb.commit("Add token validation")
    rb.write("app/auth.py", AUTH_V2)
    c2 = rb.commit(
        "Add strict mode to validate\n\nTokens containing spaces broke the session cache, "
        "so strict mode rejects them to prevent cache poisoning."
    )
    rb.write("app/auth.py", AUTH_V2.split("\n\ndef helper")[0] + "\n")
    rb.write(
        "app/util.py",
        "def normalize(v):\n    return v.strip()\n\n\ndef helper(x):\n    return x * 2\n",
    )
    c3 = rb.commit("Move helper into util")
    rb.move("app/auth.py", "app/security.py")
    c4 = rb.commit("Rename auth module to security")
    return rb, (c1, c2, c3, c4)


@pytest.fixture
def indexed(sample_history, tmp_path):
    from archaeon.indexing.ingest import IndexOptions, index_repository
    from archaeon.storage import connect

    rb, shas = sample_history
    conn = connect(tmp_path / "svc.sqlite3")
    stats = index_repository(conn, rb.path, IndexOptions(max_commits=None))
    return conn, stats.repository_id, shas


@pytest.fixture
def remote(repo_builder, monkeypatch, tmp_path):
    """A repository reachable through a file:// URL, with two branches."""
    monkeypatch.setenv("ARCHAEON_ALLOW_FILE_REMOTES", "1")
    monkeypatch.setenv("ARCHAEON_CLONES", str(tmp_path / "clones"))
    rb = repo_builder
    rb.write("app/core.py", "def core():\n    return 1\n")
    rb.commit("Initial")
    rb.write("app/core.py", "def core():\n    return 2\n")
    rb.commit("Return two\n\nBecause one was off by one.")
    rb.git("checkout", "-q", "-b", "feature/extra")
    rb.write("app/extra.py", "def extra():\n    return 3\n")
    extra = rb.commit("Add extra")
    rb.git("checkout", "-q", "main")
    return rb, rb.path.resolve().as_uri(), extra
