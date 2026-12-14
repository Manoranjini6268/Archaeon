# Archaeon

A local-first software archaeology workbench. Archaeon reconstructs how a repository
evolved: symbol lineage across renames, moves, splits and merges; dependency changes
between revisions; and evidence-backed answers about why code changed, always pinned
to immutable commit SHAs.

Status: P0 feature set (PRD R1–R10) implemented and evaluated. Python,
TypeScript/TSX and JavaScript/JSX are supported.

## Principles

- **Read-only.** Archaeon reads the Git object store through the Git CLI with argument
  arrays. It never checks out, never runs hooks, filters or fsmonitor, and never
  executes repository code. Local folders are never fetched or changed; the network is
  used only when you import a repository by URL.
- **SHA is identity, the DAG is chronology.** Author timestamps are metadata, not order.
- **Uncertainty is data.** Ambiguous lineage, unresolved imports, truncated history and
  undocumented motivations are surfaced, not hidden.
- **Local by default.** The server binds to `127.0.0.1` and rejects non-local `Host`
  headers. Model providers are optional and never receive source without approval.

## Features

| Area | What it does |
|---|---|
| Sources | Local folders read in place, or a URL: preview branches, download the chosen ones into a managed bare clone, fetch updates later |
| Ingestion | Git DAG with generation numbers, refs, file changes, diff hunks; incremental, resumable, cancellable background jobs |
| Symbols | Tree-sitter extraction of functions, classes, methods, interfaces and types; imports and references (calls, inheritance, decorators) |
| Lineage | Staged matcher across commits and every merge parent with kind, score, confidence and ambiguity |
| Time travel | Files, symbols and the dependency graph at any indexed revision |
| Compare | Two revisions: moved / renamed / modified / reformatted / added / removed symbols, per-symbol diffs, dependency deltas |
| Search | SQLite FTS5 (BM25) over symbols, commit messages and hunks, restricted to the revision's ancestry; optional embedding rerank |
| Evidence desk | Cited answers with documented / undocumented / no-evidence status, uncertainty notes and optional local or remote model synthesis |
| Export | JSON and Markdown dossiers with pinned SHAs, permalinks and evidence hashes |
| Workbench | Dashboard, history atlas (commit DAG lanes, hotspots), symbol explorer, compare, evidence desk, index settings |

## Getting started

Requires Python 3.11+, Git 2.30+, [uv](https://docs.astral.sh/uv/) and Node 20+.

```bash
# Build the workbench into the Python package (served by `archaeon serve`)
cd web
npm ci
npm run build

# Install and run
cd ../backend
uv sync
uv run archaeon serve            # http://127.0.0.1:8765
```

After pulling new code, `archaeon serve` notices when the UI source in `web/` is newer
than the built workbench and runs `npm run build` first (this needs `npm ci` to have
been run once). If it cannot, it says so and serves the previous build; `--no-build`
skips the check. Installed packages, and a build chosen with `ARCHAEON_WEB_DIST`, are
served as they are.

Open the workbench, add a repository by local folder path or by URL, and indexing
starts in the background. Everything can also be done from the CLI:

```bash
uv run archaeon index /path/to/repo --max-commits 500
uv run archaeon commits -r /path/to/repo --limit 20
uv run archaeon history validate_token -r /path/to/repo
uv run archaeon search "cache poisoning" -r /path/to/repo
uv run archaeon ask "Why was strict mode added to validate_token?" -r /path/to/repo
uv run archaeon compare v1.0 HEAD -r /path/to/repo
uv run archaeon export "Why was strict mode added?" -r /path/to/repo -o dossier.md
```

### Importing from a URL

Paste an `https://` or SSH URL (or `github.com/owner/repo`) instead of a folder path:

1. Archaeon lists the remote's branches with `git ls-remote`; nothing is downloaded yet.
   GitHub repositories also report their size, and large ones are flagged.
2. Pick the branches to index (the default branch is preselected).
3. The chosen branches are downloaded with full history into a managed **bare** clone
   under `clones/` next to the database (`~/.archaeon/clones/<host>/<owner>/<repo>.git`),
   then indexed.

Later index runs fetch first, so **Fetch and index new commits** in Index settings picks
up new commits, and ticking another branch there downloads it. Removing the repository
deletes its managed clone; local folders are never deleted.

### Automatic fetch

Tick **Fetch and index new commits automatically** in Index settings (default every 30
minutes, at least 5) and save. While `archaeon serve` is running, the server then runs
the same job on that interval: repositories imported from a URL fetch their chosen
branches first, and local folders are re-indexed in place. Any index run, manual or
automatic, restarts the interval; a repository whose job is still queued or running is
skipped; and a run that cannot start (for example, a chosen branch was deleted) is shown
on the page and tried again one interval later. Nothing runs while the server is
stopped, and the CLI never fetches on its own. Automatic runs are marked `auto` in
Recent jobs. The setting is off by default for every repository.

Safety: only `https://` and SSH are accepted (no plain `http://`, `file://` or `ext::`).
Credentials are never accepted in the URL or stored: private repositories use the
sign-in Git already has (Git Credential Manager or SSH keys), and Git is never allowed
to prompt, so sign in once with `git ls-remote <url>` in a terminal if needed. Files are
never checked out, submodules are not fetched and hooks never run.

```bash
uv run archaeon branches https://github.com/owner/repo
uv run archaeon index https://github.com/owner/repo --rev main --rev develop
uv run archaeon commits -r https://github.com/owner/repo   # -r accepts the URL too
```

Every command accepts `--db` (default `~/.archaeon/archaeon.sqlite3` or `$ARCHAEON_DB`)
and most accept `--json`.

For UI development, run the API with `uv run archaeon serve` and the Vite dev server
with `npm run dev` in `web/`; it proxies `/api` to `127.0.0.1:8765`.

## Optional model synthesis

The deterministic answer is always available. To have a model rewrite it from the same
evidence (claims citing unknown evidence are removed):

- **OpenAI:** give the server a key, either as `OPENAI_API_KEY` or from an existing
  `.env` file: `uv run archaeon serve --env-file path/to/.env`. Then tick
  "Synthesize with a model" and "Send evidence excerpts to OpenAI" in the evidence
  desk, or use `archaeon ask "..." --synthesize --allow-remote --env-file path/to/.env`.
  The default model is `gpt-6-luna`; `ARCHAEON_OPENAI_MODEL` (in the environment or the
  `.env` file) or the model box overrides it, and `OPENAI_BASE_URL` points at a
  compatible endpoint. The key is read when a question is asked and is never stored in
  the index or returned by the API.

### Tracing tokens and cost with Langfuse

Every synthesized answer can be sent to [Langfuse](https://langfuse.com) as a trace with
one generation: model, latency, input/output tokens (cached and reasoning tokens split
out) and cost, plus failed calls marked as errors. It is off until a Langfuse host and
project keys are set, in the environment or the `--env-file`:

```
LANGFUSE_HOST=http://localhost:3100        # or LANGFUSE_BASE_URL; https, or http only for this machine
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
# Optional: price the model yourself (US$ per million tokens), for models Langfuse does not know
ARCHAEON_PRICE_INPUT_PER_MTOK=2
ARCHAEON_PRICE_OUTPUT_PER_MTOK=10
# Optional: keep the prompt and answer out of traces (tokens and cost are still sent)
ARCHAEON_LANGFUSE_CONTENT=0
```

Without the price settings, Langfuse calculates cost from its own model price list; a
model it does not list shows tokens with no cost until you add it under the project's
**Settings → Models** or set the prices above. Traces are sent from a background thread
and a Langfuse outage never affects answers. Traces include the evidence sent to the
model, so point `LANGFUSE_HOST` at a self-hosted Langfuse unless you are happy for that
text to leave the machine; there is no default host. `GET /api/model` reports whether
tracing is on (never the keys), and each answer's `synthesizer` carries the token usage
and the trace id.

Pull-request metadata (titles and descriptions of PRs that contain a commit) can be
fetched from GitHub per repository when enabled in index settings; set `GITHUB_TOKEN`
for higher rate limits. Responses are cached for seven days.

## Configuration

| Variable | Purpose |
|---|---|
| `ARCHAEON_DB` | Index database path |
| `ARCHAEON_CLONES` | Folder for repositories imported by URL (default `clones/` next to the database) |
| `ARCHAEON_ALLOWED_ROOTS` | `os.pathsep`-separated directories the API may import repositories from |
| `ARCHAEON_ALLOWED_HOSTS` | Extra `Host` header values accepted by the API (comma-separated) |
| `ARCHAEON_WEB_DIST` | Serve the workbench from another build directory |
| `ARCHAEON_AUTO_FETCH_TICK` | Seconds between checks for due automatic fetches (default 30) |
| `ARCHAEON_EMBEDDINGS=1` | Rerank search with sentence-transformers (`uv sync --extra embeddings`) |

## Evaluation

`uv run archaeon eval` builds a labeled synthetic history (39 commits covering edits,
renames, moves, file renames, splits, merges, a branch merge, a deleted module and
ambiguous clones), indexes it and reports:

| Metric | Archaeon | Baseline |
|---|---|---|
| Lineage precision, high confidence | 1.00 | — |
| Lineage recall, any confidence | 0.98 | 0.37 (qualified name only) |
| Abstention where a 1:1 link would be wrong | 0.87 | — |
| Dependency precision / recall | 1.00 / 1.00 | — |
| Evidence Recall@5 | 1.00 | 0.97 (git log grep) |
| Documented vs undocumented accuracy | 1.00 | — |

`uv run archaeon eval --bench` adds a scaled repository (500 commits, ~50k LOC) and
reports indexing time, peak memory and search latency. On a Windows 11 laptop:

| Benchmark (500 commits, 56k LOC at HEAD) | Result | Target |
|---|---|---|
| Initial index | 184 s | ≤ 300 s |
| Peak RSS | 119 MB | ≤ 2 GB |
| Search p95 | 0.19 s | < 1 s |

CI runs the evaluation and uploads the report.

## Limitations

- Lineage follows commits as recorded. Squash merges collapse intermediate history and
  rebases rewrite it; Archaeon reports what the indexed DAG contains.
- History older than `max_commits` or missing in a shallow clone is a boundary: answers
  say the history is truncated instead of guessing an origin.
- Rename-with-rewrite and split/merge links are deliberately not high confidence; very
  large rewrites can lose lineage.
- Dependency resolution is static: dynamic imports, runtime dispatch and
  monkey-patching are reported as unresolved. TypeScript path aliases are not resolved.
- JavaScript: functions, arrow-function components, classes, methods (including
  arrow-function class fields) and functions assigned at module level are symbols:
  `exports.name = …`, `module.exports = function name`, `app.use = function` and
  `Foo.prototype.bar = function`. Functions in a module-level object literal are named
  after the object (`const api = { get() {} }` gives `api.get`; members of
  `module.exports = {…}` keep their own names). An anonymous default export
  (`export default () => …`, `module.exports = function () {…}`) is the symbol
  `default`, which keeps its history when the file is renamed. Inline callbacks (such
  as `router.get("/", (req, res) => …)`) and objects nested inside functions are not
  symbols. Rendering `<Card />` links to `Card`, passing a known function by name
  (`router.get("/", getHotels)`) is a "uses" link, and `import Card from "./Card"`
  links to that file's default export, or to `Card` when the file defines it. Calls
  through parameters and local variables (`setData()`, `e.preventDefault()`,
  `res.json()`) are not dependencies, and a call on an imported module that is not one
  of its symbols (`Hotel.find()` on a Mongoose model) links to that module's file.
- Routes: a module-level `router.get("/hotels", …)` or
  `router.route("/x").get(…).post(…)` is a symbol of kind `route`, named `GET /hotels`
  or `GET|POST /x` (a repeat of the same route in one file gets ` (2)`). Its
  dependencies are the handlers and middleware it names and the calls inside inline
  handlers; `app.use("/api", routes)` and `app.use("/api", require("./routes"))` link
  to the mounted routes file. Only top-level statements with literal
  paths starting with `/`, on a variable created at module level by a call
  (`express()`, `express.Router()`, `new Hono()`), count, so `axios.get(url)` is not a
  route. Routes registered inside functions or callbacks (such as a test's
  `describe(...)`) are not symbols, and mount prefixes are
  not added to the paths of the routes they mount.
- Pull-request evidence is GitHub-only and requires network access when enabled.
- Only Python, TypeScript/TSX and JavaScript/JSX (`.js`, `.jsx`, `.mjs`, `.cjs`) are
  parsed; other files appear in history and search but have no symbols.

## Layout

```
backend/   Python package `archaeon`: Git layer, indexer, SQLite index, services,
           FastAPI app, CLI, synthetic fixture and evaluation harness
web/       React + TypeScript + Vite workbench (builds into the Python package)
docs/adr/  Architecture decision records
```

## Development

```bash
cd backend
uv run pytest
uv run ruff check src tests && uv run ruff format --check src tests
cd ../web && npm run build
```
