"""SQLite connection management and migrations."""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

ENV_DB_PATH = "ARCHAEON_DB"


def default_db_path() -> Path:
    override = os.environ.get(ENV_DB_PATH)
    if override:
        return Path(override)
    return Path.home() / ".archaeon" / "archaeon.sqlite3"


def utcnow() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _migrations() -> list[tuple[int, str]]:
    pkg = resources.files("archaeon.storage") / "migrations"
    found: list[tuple[int, str]] = []
    for entry in pkg.iterdir():
        name = entry.name
        if name.endswith(".sql") and name[:4].isdigit():
            found.append((int(name[:4]), entry.read_text(encoding="utf-8")))
    return sorted(found)


def connect(path: str | os.PathLike[str] | None = None) -> sqlite3.Connection:
    """Open (and migrate) the index database."""
    db_path = Path(path) if path is not None else default_db_path()
    if str(db_path) != ":memory:":
        db_path.parent.mkdir(parents=True, exist_ok=True)
    # Autocommit mode: transactions are always explicit (see ``transaction``).
    conn = sqlite3.connect(str(db_path), timeout=30, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA temp_store = MEMORY")
    conn.execute("PRAGMA cache_size = -65536")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> int:
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY)")
    applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
    current = max(applied, default=0)
    for version, sql in _migrations():
        if version in applied:
            continue
        try:
            # Migration SQL ships inside the package; ``version`` is an int.
            conn.executescript(
                f"BEGIN;\n{sql}\n;INSERT INTO schema_migrations(version) VALUES ({version});COMMIT;"
            )
        except sqlite3.Error:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        current = version
    return current


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Explicit transaction: everything inside is published atomically."""
    if conn.in_transaction:
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()


class Database:
    """Thread-local connections to one database file (used by the API server)."""

    def __init__(self, path: str | os.PathLike[str] | None = None):
        self.path = Path(path) if path is not None else default_db_path()
        self._local = threading.local()
        connect(self.path).close()  # migrate once up-front

    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = connect(self.path)
            self._local.conn = conn
        return conn

    def new_connection(self) -> sqlite3.Connection:
        return connect(self.path)


def intern_path(conn: sqlite3.Connection, path: str, cache: dict[str, int] | None = None) -> int:
    if cache is not None and path in cache:
        return cache[path]
    row = conn.execute("SELECT id FROM paths WHERE path = ?", (path,)).fetchone()
    if row is None:
        path_id = int(conn.execute("INSERT INTO paths(path) VALUES (?)", (path,)).lastrowid or 0)
    else:
        path_id = int(row[0])
    if cache is not None:
        cache[path] = path_id
    return path_id
