import { useMemo, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, type RemotePreview } from "../api";
import { useApp } from "../state";
import { Badge, ErrorBox } from "./common";

/** Mirrors archaeon.remote.looks_like_url: URLs go through the branch-preview flow. */
export function looksLikeUrl(text: string): boolean {
  const t = text.trim();
  return /^(https?:\/\/|ssh:\/\/|git@|file:\/\/)/i.test(t) || /^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+\/[^/\s]+\/[^/\s]+$/.test(t);
}

function formatSize(kb: number): string {
  if (kb < 1024) return `${kb} KB`;
  if (kb < 1024 * 1024) return `${(kb / 1024).toFixed(0)} MB`;
  return `${(kb / 1024 / 1024).toFixed(1)} GB`;
}

/** Choose which branches of a previewed remote to download. */
function RemoteBranches({ preview, maxCommits, onCancel }: { preview: RemotePreview; maxCommits: number; onCancel: () => void }) {
  const qc = useQueryClient();
  const app = useApp();
  const [selected, setSelected] = useState<string[]>(() => [preview.default_branch ?? preview.branches[0].name]);
  const [filter, setFilter] = useState("");
  const visible = useMemo(
    () => preview.branches.filter((b) => b.name.toLowerCase().includes(filter.trim().toLowerCase())),
    [preview.branches, filter],
  );
  const imp = useMutation({
    mutationFn: () =>
      api.importUrl({ url: preview.url, branches: selected, default_branch: preview.default_branch, max_commits: maxCommits }),
    onSuccess: (res) => {
      qc.invalidateQueries({ queryKey: ["repositories"] });
      app.navigate({ repo: res.repository.id, view: "dashboard", rev: null, symbol: null });
      onCancel();
    },
  });
  const toggle = (name: string, on: boolean) =>
    setSelected((cur) => (on ? [...cur.filter((n) => n !== name), name] : cur.filter((n) => n !== name)));

  return (
    <div className="remote-preview grid">
      <div className="row">
        <strong>{preview.name}</strong>
        {preview.web_url ? (
          <a className="small mono" href={preview.web_url} target="_blank" rel="noreferrer noopener">
            {preview.web_url}
          </a>
        ) : (
          <span className="small mono muted">{preview.url}</span>
        )}
        {preview.size_kb !== null && <Badge kind={preview.large ? "medium" : undefined}>{formatSize(preview.size_kb)}</Badge>}
      </div>
      {preview.large && (
        <div className="notice">
          This repository is large ({formatSize(preview.size_kb ?? 0)}). Downloading full history of the chosen branches can take a while and use that much disk space.
        </div>
      )}
      {preview.existing.length > 0 && (
        <div className="notice">
          Already imported:{" "}
          {preview.existing.map((e) => (
            <button key={e.id} type="button" className="link" onClick={() => app.navigate({ repo: e.id, view: "dashboard", rev: null, symbol: null })}>
              {e.name} ({e.managed ? "downloaded copy" : e.path})
            </button>
          ))}
          . Importing again updates the downloaded copy instead of adding a duplicate.
        </div>
      )}
      <fieldset className="branch-picker">
        <legend>Branches to download and index ({preview.branches.length} on the remote)</legend>
        <div className="row">
          {preview.branches.length > 8 && (
            <input aria-label="Filter branches" placeholder="Filter branches" value={filter} onChange={(e) => setFilter(e.target.value)} style={{ flex: 1, minWidth: 160 }} />
          )}
          <button type="button" onClick={() => setSelected(preview.branches.map((b) => b.name))}>All</button>
          <button type="button" onClick={() => setSelected(preview.default_branch ? [preview.default_branch] : [])}>Default only</button>
        </div>
        <ul className="branch-items" role="listbox" aria-multiselectable aria-label="Remote branches">
          {visible.map((b) => (
            <li key={b.name}>
              <label className="check">
                <input type="checkbox" checked={selected.includes(b.name)} onChange={(e) => toggle(b.name, e.target.checked)} />
                <span className="mono">{b.name}</span>
                <span className="muted small mono">{b.sha.slice(0, 10)}</span>
                {b.name === preview.default_branch && <Badge kind="kind">default</Badge>}
              </label>
            </li>
          ))}
          {visible.length === 0 && <li className="muted small">No branches match.</li>}
        </ul>
        <div className="small muted">
          {selected.length === 0
            ? "Select at least one branch."
            : `${selected.length} selected. Full history of each is downloaded; the newest ${maxCommits.toLocaleString()} commits across them are indexed.`}
        </div>
      </fieldset>
      <p className="muted small">
        Archaeon keeps its own read-only copy (no files are checked out) and uses the sign-in Git has already saved for {preview.host || "this server"}. You can add or remove branches later in Index settings.
      </p>
      <div className="row">
        <button type="button" className="primary" disabled={selected.length === 0 || imp.isPending} onClick={() => imp.mutate()}>
          {imp.isPending ? "Starting…" : "Download and index"}
        </button>
        <button type="button" onClick={onCancel}>
          Cancel
        </button>
      </div>
      <ErrorBox error={imp.error} />
    </div>
  );
}

/** Import a local folder, or preview a repository URL and pick branches to download. */
export function ImportForm() {
  const qc = useQueryClient();
  const app = useApp();
  const [source, setSource] = useState("");
  const [maxCommits, setMaxCommits] = useState(500);
  const [preview, setPreview] = useState<RemotePreview | null>(null);
  const isUrl = looksLikeUrl(source);

  const local = useMutation({
    mutationFn: () => api.importRepo(source.trim(), true, maxCommits),
    onSuccess: (res) => {
      qc.invalidateQueries({ queryKey: ["repositories"] });
      app.navigate({ repo: res.repository.id, view: "dashboard", rev: null, symbol: null });
      setSource("");
    },
  });
  const list = useMutation({
    mutationFn: () => api.remoteBranches(source.trim()),
    onSuccess: (p) => setPreview(p),
  });
  const pending = local.isPending || list.isPending;

  return (
    <form
      id="import"
      className="panel grid"
      onSubmit={(e) => {
        e.preventDefault();
        if (!source.trim() || pending) return;
        if (isUrl) list.mutate();
        else local.mutate();
      }}
    >
      <h2>Add a repository</h2>
      <p className="muted small">
        Paste a local folder path, or a repository URL (https or SSH). Local folders are read in place and never changed. For a URL, Archaeon first lists its branches; nothing is downloaded until you choose them.
      </p>
      <div className="row">
        <input
          style={{ flex: 1, minWidth: 260 }}
          placeholder="C:\path\to\repository   or   https://github.com/owner/repo"
          value={source}
          onChange={(e) => {
            setSource(e.target.value);
            setPreview(null);
          }}
          aria-label="Repository path or URL"
        />
        <label className="check small">
          Commits
          <input type="number" min={1} max={20000} value={maxCommits} onChange={(e) => setMaxCommits(Number(e.target.value))} style={{ width: 90 }} />
        </label>
        <button className="primary" disabled={!source.trim() || pending}>
          {isUrl ? (list.isPending ? "Listing branches…" : "List branches") : local.isPending ? "Importing…" : "Import and index"}
        </button>
      </div>
      <ErrorBox error={isUrl ? list.error : local.error} />
      {preview && isUrl && (
        <RemoteBranches
          preview={preview}
          maxCommits={maxCommits}
          onCancel={() => {
            setPreview(null);
            setSource("");
          }}
        />
      )}
    </form>
  );
}
