"""Optional, read-only GitHub pull-request metadata with caching.

Only used when explicitly enabled. Requests are GETs against api.github.com for the
repository's own origin; responses are cached in SQLite (``pull_requests``) and reused
until they expire. Rate limiting stops further fetches for the rest of the run and
falls back to cached data.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta

from archaeon.services.common import RepoInfo
from archaeon.storage.db import transaction, utcnow

PR_REF_RE = re.compile(r"(?:Merge pull request #|\(#|\bPR #|pull/)(\d+)")
CACHE_TTL = timedelta(days=7)
API = "https://api.github.com"


def github_slug(repo: RepoInfo) -> str | None:
    base = repo.web_base
    if not base or not base.startswith("https://github.com/"):
        return None
    return base.removeprefix("https://github.com/")


def pr_numbers(message: str) -> list[str]:
    return list(dict.fromkeys(PR_REF_RE.findall(message)))


class PullRequestCache:
    def __init__(
        self, conn: sqlite3.Connection, repo: RepoInfo, fetch: bool = True, token: str | None = None
    ):
        self.conn = conn
        self.repo = repo
        self.slug = github_slug(repo)
        self.fetch = fetch and self.slug is not None
        self.token = token or os.environ.get("GITHUB_TOKEN")
        self.rate_limited = False

    def _cached(self, ref: str) -> tuple[dict | None, bool]:
        row = self.conn.execute(
            "SELECT metadata, fetched_at FROM pull_requests WHERE repository_id = ? AND reference = ?",
            (self.repo.id, ref),
        ).fetchone()
        if row is None:
            return None, False
        fresh = datetime.fromisoformat(row[1]) > datetime.now(UTC) - CACHE_TTL
        return json.loads(row[0]), fresh

    def _get(self, number: str) -> dict | None:
        url = f"{API}/repos/{self.slug}/pulls/{number}"
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "archaeon"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(url, headers=headers)  # noqa: S310 - fixed https host
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310
                data = json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 429):
                self.rate_limited = True
            return None
        except urllib.error.URLError:
            return None
        return {
            "number": data.get("number"),
            "title": data.get("title"),
            "body": (data.get("body") or "")[:8000],
            "html_url": data.get("html_url"),
            "merged_at": data.get("merged_at"),
            "state": data.get("state"),
            "labels": [label.get("name") for label in data.get("labels", [])],
        }

    def lookup(self, commit_sha: str, message: str) -> Iterable[tuple[str, dict]]:
        for number in pr_numbers(message):
            ref = f"#{number}"
            meta, fresh = self._cached(ref)
            if (meta is None or not fresh) and self.fetch and not self.rate_limited:
                fetched = self._get(number)
                if fetched is not None:
                    meta = fetched
                    with transaction(self.conn):
                        self.conn.execute(
                            "INSERT OR REPLACE INTO pull_requests(repository_id, reference, metadata, fetched_at) VALUES (?, ?, ?, ?)",
                            (self.repo.id, ref, json.dumps(meta), utcnow()),
                        )
            if meta is not None:
                yield ref, meta


def lookup_fn(conn: sqlite3.Connection, repo: RepoInfo, enabled: bool) -> Callable | None:
    if not enabled:
        return None
    cache = PullRequestCache(conn, repo)
    return lambda sha, message: list(cache.lookup(sha, message))
