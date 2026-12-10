-- Archaeon temporal index, schema version 1.
--
-- Identity is content-addressed wherever possible: blobs and their parse outputs are
-- shared across commits and repositories, and a commit's snapshot is keyed by its root
-- tree so identical trees are stored once. A "symbol version" is a symbol at a
-- (path, blob) pair; it is valid at every commit whose tree maps that path to that blob.

CREATE TABLE repositories (
    id            INTEGER PRIMARY KEY,
    path          TEXT    NOT NULL UNIQUE,
    name          TEXT    NOT NULL,
    origin        TEXT,
    fingerprint   TEXT    NOT NULL,          -- sorted root commit SHAs, hashed
    is_shallow    INTEGER NOT NULL DEFAULT 0,
    head_ref      TEXT,
    settings      TEXT    NOT NULL DEFAULT '{}',
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE TABLE commits (
    repository_id   INTEGER NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    sha             TEXT    NOT NULL,
    tree_sha        TEXT    NOT NULL,
    author_name     TEXT    NOT NULL,
    author_email    TEXT    NOT NULL,
    authored_at     TEXT    NOT NULL,
    committer_name  TEXT    NOT NULL,
    committer_email TEXT    NOT NULL,
    committed_at    TEXT    NOT NULL,
    message         TEXT    NOT NULL,
    seq             INTEGER NOT NULL,        -- ingestion order, parents before children
    generation      INTEGER NOT NULL,        -- 1 + max(generation of indexed parents)
    is_boundary     INTEGER NOT NULL DEFAULT 0,  -- some parent is not indexed
    PRIMARY KEY (repository_id, sha)
) WITHOUT ROWID;
CREATE INDEX commits_by_seq ON commits(repository_id, seq);

CREATE TABLE commit_parents (
    repository_id INTEGER NOT NULL,
    child_sha     TEXT    NOT NULL,
    parent_sha    TEXT    NOT NULL,
    position      INTEGER NOT NULL,
    PRIMARY KEY (repository_id, child_sha, position)
) WITHOUT ROWID;
CREATE INDEX commit_parents_by_parent ON commit_parents(repository_id, parent_sha);

CREATE TABLE refs (
    repository_id INTEGER NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    name          TEXT    NOT NULL,
    sha           TEXT    NOT NULL,
    kind          TEXT    NOT NULL,
    PRIMARY KEY (repository_id, name)
) WITHOUT ROWID;

CREATE TABLE paths (
    id   INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE
);

CREATE TABLE snapshots (
    repository_id INTEGER NOT NULL,
    tree_sha      TEXT    NOT NULL,
    file_count    INTEGER NOT NULL,
    skipped_count INTEGER NOT NULL,
    PRIMARY KEY (repository_id, tree_sha)
) WITHOUT ROWID;

CREATE TABLE snapshot_entries (
    repository_id INTEGER NOT NULL,
    tree_sha      TEXT    NOT NULL,
    path_id       INTEGER NOT NULL,
    blob_sha      TEXT    NOT NULL,
    mode          TEXT    NOT NULL,
    PRIMARY KEY (repository_id, tree_sha, path_id)
) WITHOUT ROWID;
CREATE INDEX snapshot_entries_by_blob ON snapshot_entries(blob_sha);

CREATE TABLE skipped_paths (
    repository_id INTEGER NOT NULL,
    tree_sha      TEXT    NOT NULL,
    path          TEXT    NOT NULL,
    reason        TEXT    NOT NULL
);
CREATE INDEX skipped_paths_by_tree ON skipped_paths(repository_id, tree_sha);

CREATE TABLE file_changes (
    id            INTEGER PRIMARY KEY,
    repository_id INTEGER NOT NULL,
    commit_sha    TEXT    NOT NULL,
    parent_sha    TEXT,                       -- NULL for root commits
    status        TEXT    NOT NULL,           -- A D M T R C
    similarity    INTEGER,
    old_path_id   INTEGER,
    new_path_id   INTEGER,
    old_blob      TEXT,
    new_blob      TEXT
);
CREATE INDEX file_changes_by_commit ON file_changes(repository_id, commit_sha);
CREATE INDEX file_changes_by_new_path ON file_changes(repository_id, new_path_id);

-- Diff hunks between source blobs, used as evidence.
CREATE TABLE hunks (
    id            INTEGER PRIMARY KEY,
    repository_id INTEGER NOT NULL,
    commit_sha    TEXT    NOT NULL,
    parent_sha    TEXT,
    path_id       INTEGER NOT NULL,
    old_start     INTEGER NOT NULL,
    old_lines     INTEGER NOT NULL,
    new_start     INTEGER NOT NULL,
    new_lines     INTEGER NOT NULL,
    text          TEXT    NOT NULL,
    text_hash     TEXT    NOT NULL
);
CREATE INDEX hunks_by_commit ON hunks(repository_id, commit_sha, path_id);

CREATE TABLE blobs (
    sha            TEXT PRIMARY KEY,
    language       TEXT,
    size           INTEGER,
    parser_version INTEGER,
    parse_status   TEXT NOT NULL DEFAULT 'pending',  -- pending ok partial binary failed skipped
    error_count    INTEGER NOT NULL DEFAULT 0,
    parse_error    TEXT
) WITHOUT ROWID;

-- Parse outputs, one row per symbol per blob. Qualified names are local to the file
-- (Class.method); the module prefix depends on the path and is applied at query time.
CREATE TABLE blob_symbols (
    id             INTEGER PRIMARY KEY,
    blob_sha       TEXT    NOT NULL,
    local_name     TEXT    NOT NULL,
    name           TEXT    NOT NULL,
    kind           TEXT    NOT NULL,          -- function method class
    parent_name    TEXT,
    start_line     INTEGER NOT NULL,
    end_line       INTEGER NOT NULL,
    start_byte     INTEGER NOT NULL,
    end_byte       INTEGER NOT NULL,
    signature      TEXT    NOT NULL,
    docstring      TEXT,
    body_hash      TEXT    NOT NULL,          -- exact text of the definition
    shape_hash     TEXT    NOT NULL,          -- body with the symbol's own name, comments and whitespace normalized
    tokens         TEXT    NOT NULL,          -- space-joined normalized body tokens
    has_error      INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX blob_symbols_by_blob ON blob_symbols(blob_sha);
CREATE INDEX blob_symbols_by_shape ON blob_symbols(shape_hash);

CREATE TABLE blob_imports (
    id         INTEGER PRIMARY KEY,
    blob_sha   TEXT    NOT NULL,
    module     TEXT    NOT NULL,              -- as written, without leading dots
    level      INTEGER NOT NULL DEFAULT 0,    -- relative import depth
    name       TEXT,                          -- imported name for "from x import name"
    alias      TEXT,
    line       INTEGER NOT NULL,
    scope      TEXT                           -- enclosing local symbol, NULL for module level
);
CREATE INDEX blob_imports_by_blob ON blob_imports(blob_sha);

CREATE TABLE blob_refs (
    id         INTEGER PRIMARY KEY,
    blob_sha   TEXT    NOT NULL,
    scope      TEXT,                          -- enclosing local symbol, NULL for module level
    target     TEXT    NOT NULL,              -- dotted expression as written
    kind       TEXT    NOT NULL,              -- call inherits decorates
    line       INTEGER NOT NULL,
    start_col  INTEGER NOT NULL,
    end_line   INTEGER NOT NULL,
    end_col    INTEGER NOT NULL
);
CREATE INDEX blob_refs_by_blob ON blob_refs(blob_sha);

CREATE TABLE symbol_versions (
    id              INTEGER PRIMARY KEY,
    repository_id   INTEGER NOT NULL,
    path_id         INTEGER NOT NULL,
    blob_symbol_id  INTEGER NOT NULL,
    qualified_name  TEXT    NOT NULL,         -- module-qualified
    first_commit    TEXT    NOT NULL,         -- first indexed commit where it appears
    UNIQUE (repository_id, path_id, blob_symbol_id)
);
CREATE INDEX symbol_versions_by_qname ON symbol_versions(repository_id, qualified_name);
CREATE INDEX symbol_versions_by_path ON symbol_versions(repository_id, path_id);

CREATE TABLE lineage_edges (
    id              INTEGER PRIMARY KEY,
    repository_id   INTEGER NOT NULL,
    commit_sha      TEXT    NOT NULL,
    parent_sha      TEXT    NOT NULL,
    from_version    INTEGER NOT NULL,
    to_version      INTEGER NOT NULL,
    kind            TEXT    NOT NULL,         -- identical modified file_renamed moved renamed split merged
    score           REAL    NOT NULL,
    confidence      TEXT    NOT NULL,         -- high medium low
    ambiguous       INTEGER NOT NULL DEFAULT 0,
    matcher_version INTEGER NOT NULL,
    reasons         TEXT    NOT NULL DEFAULT '{}',
    UNIQUE (repository_id, commit_sha, from_version, to_version)
);
CREATE INDEX lineage_by_to ON lineage_edges(repository_id, to_version);
CREATE INDEX lineage_by_from ON lineage_edges(repository_id, from_version);

-- Ingestion state, one row per (repository, commit, stage).
CREATE TABLE index_checkpoints (
    repository_id   INTEGER NOT NULL,
    revision        TEXT    NOT NULL,
    stage           TEXT    NOT NULL,          -- ingested parsed lineage
    ingest_version  INTEGER NOT NULL,
    parser_version  INTEGER NOT NULL,
    matcher_version INTEGER NOT NULL,
    completed_at    TEXT    NOT NULL,
    PRIMARY KEY (repository_id, revision, stage)
) WITHOUT ROWID;

CREATE TABLE index_jobs (
    id            INTEGER PRIMARY KEY,
    repository_id INTEGER NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    status        TEXT    NOT NULL,           -- queued running done failed cancelled
    options       TEXT    NOT NULL DEFAULT '{}',
    total         INTEGER NOT NULL DEFAULT 0,
    done          INTEGER NOT NULL DEFAULT 0,
    message       TEXT,
    created_at    TEXT    NOT NULL,
    started_at    TEXT,
    finished_at   TEXT
);

CREATE TABLE pull_requests (
    repository_id INTEGER NOT NULL,
    reference     TEXT    NOT NULL,
    metadata      TEXT    NOT NULL,
    fetched_at    TEXT    NOT NULL,
    PRIMARY KEY (repository_id, reference)
) WITHOUT ROWID;

-- Full-text search.
CREATE VIRTUAL TABLE commits_fts USING fts5(
    repository_id UNINDEXED, sha UNINDEXED, message, tokenize = 'porter unicode61'
);
CREATE VIRTUAL TABLE hunks_fts USING fts5(
    hunk_id UNINDEXED, repository_id UNINDEXED, path, text, tokenize = 'porter unicode61'
);
CREATE VIRTUAL TABLE symbols_fts USING fts5(
    version_id UNINDEXED, repository_id UNINDEXED, qualified_name, path, signature, docstring,
    tokenize = 'unicode61 tokenchars ''_'''
);
