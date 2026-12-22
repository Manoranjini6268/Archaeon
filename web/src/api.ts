// Typed client for the Archaeon API (same origin; /api is proxied in development).

export interface Span {
  start_line: number;
  end_line: number;
}

export interface Repository {
  id: number;
  path: string;
  name: string;
  origin: string | null;
  fingerprint: string;
  is_shallow: boolean;
  head_ref: string | null;
  web_base: string | null;
  settings: RepoSettings;
  commit_count?: number;
  boundary_count?: number;
  /** Set when the repository was imported from a URL into a managed copy. */
  source_url?: string | null;
  managed?: boolean;
}

export interface RemotePreview {
  url: string;
  web_url: string | null;
  name: string;
  host: string;
  default_branch: string | null;
  branches: { name: string; sha: string }[];
  size_kb: number | null;
  large: boolean;
  existing: { id: number; name: string; path: string; managed: boolean }[];
}

export interface RepoSettings {
  max_commits?: number;
  first_parent?: boolean;
  languages?: string[];
  ignore_patterns?: string[];
  storage_cap_mb?: number;
  enable_pr_metadata?: boolean;
  /** Revisions whose history is indexed; defaults to ["HEAD"]. */
  revisions?: string[];
  /** Minutes between automatic fetch-and-index runs; 0 or missing means off. */
  auto_fetch_minutes?: number;
}

export interface AutoFetchStatus {
  minutes: number;
  enabled: boolean;
  last_run: { id: number; status: Job["status"]; created_at: string; finished_at: string | null; message: string | null } | null;
  next_run: string | null;
  last_error: string | null;
}

export interface Branch {
  ref: string;
  name: string;
  kind: "branch" | "remote";
  sha: string;
  current: boolean;
  indexed: boolean;
}

export interface Commit {
  sha: string;
  subject: string;
  message: string;
  author_name: string;
  authored_at: string;
  committed_at: string;
  generation: number;
  is_boundary: boolean;
  permalink: string | null;
  parents?: string[];
  files_changed?: number;
}

export interface Job {
  id: number;
  repository_id: number;
  status: "queued" | "running" | "done" | "failed" | "cancelled";
  total: number;
  done: number;
  message: string | null;
  created_at: string;
  finished_at: string | null;
  stats?: Record<string, number | boolean>;
  /** Job options: an object from /api/jobs, a JSON string in the overview's job list. */
  options?: string | { trigger?: string };
}

/** Whether a job was started by the automatic fetch timer. */
export function isAutoJob(job: Job): boolean {
  const o = job.options;
  if (!o) return false;
  if (typeof o === "string") {
    try {
      return JSON.parse(o).trigger === "auto";
    } catch {
      return false;
    }
  }
  return o.trigger === "auto";
}

export interface Overview {
  repository: Repository;
  head: string | null;
  commits: { indexed: number; boundary: number; first_authored: string | null; last_authored: string | null; max_generation: number | null };
  coverage_complete: boolean;
  coverage_notes: string[];
  refs: { name: string; sha: string; kind: string; indexed: boolean }[];
  languages: Record<string, number>;
  parse_status: Record<string, number>;
  skipped_paths: { path: string; reason: string }[];
  symbol_versions: number;
  lineage_edges: number;
  high_confidence_edges: number;
  ambiguous_edges: number;
  hunks: number;
  jobs: Job[];
}

export interface Symbol {
  version_id: number;
  qualified_name: string;
  local_name: string;
  name: string;
  kind: string;
  path: string;
  language: string | null;
  blob_sha: string;
  first_commit: string;
  span: Span;
  signature: string;
  docstring: string | null;
  body_hash: string;
  has_error: boolean;
  permalink: string | null;
  source?: string;
}

export interface LineageNode extends Symbol {
  first_commit_info: Commit;
  origin: "introduced" | "truncated" | null;
}

export interface LineageEdge {
  id: number;
  from_version: number;
  to_version: number;
  commit: Commit;
  parent_sha: string;
  kind: string;
  score: number;
  confidence: "high" | "medium" | "low";
  ambiguous: boolean;
  reasons: Record<string, unknown>;
}

export interface Lineage {
  root: number;
  nodes: LineageNode[];
  edges: LineageEdge[];
  introduced_in: LineageNode[];
  truncated: boolean;
}

export interface GraphNode {
  id: string;
  type: "symbol" | "module" | "unresolved";
  label: string;
  kind?: string;
  path?: string;
  qualified_name?: string;
  version_id?: number;
}

export interface GraphEdge {
  source: string;
  target: string;
  type: string;
  resolved: boolean;
  reason: string | null;
  evidence: { path: string; start_line: number; end_line: number; permalink: string | null };
}

export interface Graph {
  revision: string;
  root: string | null;
  truncated: boolean;
  nodes: GraphNode[];
  edges: GraphEdge[];
}

export interface FileAt {
  revision: string;
  path: string;
  blob_sha: string;
  language: string | null;
  binary: boolean;
  content: string | null;
  truncated: boolean;
  symbols: Symbol[];
  permalink: string | null;
}

export interface TreeFile {
  path: string;
  blob_sha: string;
  mode: string;
  language: string | null;
  parse_status: string | null;
  symbols: number;
}

export interface CommitDetail extends Commit {
  parents: string[];
  changes: { status: string; similarity: number | null; parent_sha: string | null; old_path: string | null; new_path: string | null }[];
  symbol_changes: { kind: string; score: number; confidence: string; ambiguous: number; from_name: string; to_name: string; from_version: number; to_version: number }[];
}

export type CompareMode = "merge_base" | "direct";

export interface CompareResult {
  mode: CompareMode;
  base: Commit;
  head: Commit;
  /** The revision the changes are measured from: the merge base, or `base` in direct mode. */
  diff_base: Commit;
  merge_base: string | null;
  relation: string;
  ahead: number;
  behind: number;
  commits_between: number;
  commits: Commit[];
  commits_truncated: boolean;
  summary: Record<string, number>;
  added: Symbol[];
  removed: Symbol[];
  changed: { status: string; base: Symbol; head: Symbol; diff?: string }[];
  edges_added: { source: string; target: string; type: string; unresolved: boolean }[];
  edges_removed: { source: string; target: string; type: string; unresolved: boolean }[];
  file_changes: { status: string; old_path: string | null; new_path: string | null; base_link: string | null; head_link: string | null }[];
  review: ReviewChecklist;
}

export interface ReviewChecklist {
  removed_public: { qualified_name: string; path: string; kind: string }[];
  moved_public: { status: string; from: string; to: string }[];
  signature_changes: { qualified_name: string; before: string; after: string }[];
  new_imports: { source: string; target: string; external: boolean }[];
  hot_files: { path: string; commits: number }[];
  hot_file_threshold: number;
}

export interface FileSide {
  revision: string;
  path: string;
  language: string | null;
  binary: boolean;
  content: string | null;
  truncated: boolean;
  permalink: string | null;
}

export interface FileDiff {
  base: string | null;
  head: string;
  a: FileSide | null;
  b: FileSide | null;
}

export interface SearchResult {
  kind: "symbol" | "commit" | "hunk";
  id: string;
  title: string;
  snippet: string;
  commit_sha: string;
  path: string | null;
  span: Span | null;
  score: number;
  permalink: string | null;
  version_id?: number;
}

export interface EvidenceItem {
  label: string;
  evidence_id: string;
  kind: string;
  commit_sha: string | null;
  path: string | null;
  span: Span | null;
  excerpt: string;
  text_hash: string;
  permalink: string | null;
  retrieved_because: string;
  authored_at?: string;
}

export interface Claim {
  text: string;
  evidence: string[];
  kind: "documented" | "observed" | "inferred";
  scope?: string;
}

export interface Answer {
  question: string;
  revision: Commit;
  subject: Symbol | null;
  status: "documented" | "undocumented" | "no_evidence";
  answer: string;
  claims: Claim[];
  uncertainty: string[];
  synthesizer: { type: string; model?: string; fallback_reason?: string; validation?: string[] };
  evidence: EvidenceItem[];
}

export interface BranchSummary extends Answer {
  kind: "branch_summary";
  compare: { base: Commit; head: Commit; merge_base: string | null; ahead: number; behind: number; files_changed: number; review: ReviewChecklist };
  pr_description: string;
}

export interface ModelOptions {
  enabled: boolean;
  provider: "openai";
  model?: string;
  allow_remote: boolean;
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  const res = await fetch(url, {
    method,
    headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const data = await res.json();
      detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
    } catch {
      /* non-JSON error */
    }
    throw new ApiError(res.status, detail);
  }
  const type = res.headers.get("content-type") ?? "";
  return (type.includes("json") ? res.json() : res.text()) as Promise<T>;
}

const qs = (params: Record<string, string | number | boolean | null | undefined>) => {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") p.set(k, String(v));
  return p.toString();
};

export const api = {
  repositories: () => request<Repository[]>("GET", "/api/repositories"),
  importRepo: (path: string, index: boolean, max_commits: number) =>
    request<{ repository: Repository; job_id: number | null }>("POST", "/api/repositories/import", { path, index, max_commits }),
  modelStatus: () => request<{ provider: string; configured: boolean; default_model: string; key_source: string | null }>("GET", "/api/model"),
  overview: (rid: number) => request<Overview>("GET", `/api/repositories/${rid}`),
  branches: (rid: number) =>
    request<{ head: string | null; branches: Branch[]; remote?: boolean; warning?: string | null }>("GET", `/api/repositories/${rid}/branches`),
  remoteBranches: (url: string) => request<RemotePreview>("POST", "/api/remote/branches", { url }),
  importUrl: (body: { url: string; branches: string[]; default_branch: string | null; max_commits: number }) =>
    request<{ repository: Repository; job_id: number | null }>("POST", "/api/repositories/import-url", body),
  deleteRepo: (rid: number) => request<{ deleted: number; removed_clone?: boolean }>("DELETE", `/api/repositories/${rid}`),
  updateSettings: (rid: number, s: RepoSettings) => request<Repository>("PATCH", `/api/repositories/${rid}/settings`, s),
  autoFetch: (rid: number) => request<AutoFetchStatus>("GET", `/api/repositories/${rid}/auto-fetch`),
  index: (rid: number, body?: Record<string, unknown>) => request<{ job_id: number }>("POST", `/api/repositories/${rid}/index`, body),
  job: (id: number) => request<Job>("GET", `/api/jobs/${id}`),
  cancelJob: (id: number) => request<{ cancelled: boolean }>("POST", `/api/jobs/${id}/cancel`),
  commits: (rid: number, p: { limit?: number; offset?: number; path?: string; revision?: string }) =>
    request<{ total: number; commits: Commit[] }>("GET", `/api/commits?${qs({ repository_id: rid, ...p })}`),
  commit: (rid: number, rev: string) => request<CommitDetail>("GET", `/api/commits/${rev}?${qs({ repository_id: rid })}`),
  hotspots: (rid: number, path?: string, limit?: number) =>
    request<{ path: string; commits: number; last_generation: number }[]>("GET", `/api/hotspots?${qs({ repository_id: rid, path, limit })}`),
  tree: (rid: number, revision?: string) =>
    request<{ revision: string; tree_sha: string; files: TreeFile[] }>("GET", `/api/tree?${qs({ repository_id: rid, revision })}`),
  file: (rid: number, path: string, revision?: string) => request<FileAt>("GET", `/api/file?${qs({ repository_id: rid, path, revision })}`),
  symbols: (rid: number, p: { revision?: string; q?: string; path?: string; kind?: string; limit?: number }) =>
    request<{ revision: string; total: number; symbols: Symbol[] }>("GET", `/api/symbols?${qs({ repository_id: rid, ...p })}`),
  symbol: (rid: number, vid: number) => request<Symbol>("GET", `/api/symbols/${vid}?${qs({ repository_id: rid })}`),
  lineage: (rid: number, vid: number, includeIdentical = false) =>
    request<Lineage>("GET", `/api/symbols/${vid}/lineage?${qs({ repository_id: rid, include_identical: includeIdentical })}`),
  graph: (rid: number, p: { revision?: string; root?: string | null; depth?: number; max_nodes?: number }) =>
    request<Graph>("GET", `/api/graph?${qs({ repository_id: rid, ...p })}`),
  compare: (rid: number, base: string, head: string, path?: string, mode: CompareMode = "direct") =>
    request<CompareResult>("POST", "/api/compare", { repository_id: rid, base, head, path: path || null, mode }),
  search: (rid: number, query: string, revision?: string, kinds?: string[]) =>
    request<{ revision: string; results: SearchResult[] }>("POST", "/api/search", { repository_id: rid, query, revision, kinds }),
  ask: (rid: number, question: string, revision: string | undefined, version_id: number | undefined, model: ModelOptions, use_pr_metadata: boolean) =>
    request<Answer>("POST", "/api/questions", { repository_id: rid, question, revision, version_id, model, use_pr_metadata }),
  fileDiff: (rid: number, base: string | null, head: string, oldPath: string | null, newPath: string | null) =>
    request<FileDiff>("GET", `/api/file-diff?${qs({ repository_id: rid, base: base ?? undefined, head, old_path: oldPath ?? undefined, new_path: newPath ?? undefined })}`),
  branchSummary: (rid: number, base: string, head: string, model: ModelOptions) =>
    request<BranchSummary>("POST", "/api/branch-summary", { repository_id: rid, base, head, model }),
  exportDossier: (body: Record<string, unknown>) => request<string>("POST", "/api/export", body),
};

export const short = (sha: string | null | undefined) => (sha ? sha.slice(0, 10) : "");
