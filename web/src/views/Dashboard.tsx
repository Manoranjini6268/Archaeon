import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import { useApp } from "../state";
import { Badge, Empty, ErrorBox, Loading, when } from "../components/common";
import { JobProgress } from "./Settings";

function ImportForm() {
  const qc = useQueryClient();
  const app = useApp();
  const [path, setPath] = useState("");
  const [maxCommits, setMaxCommits] = useState(500);
  const imp = useMutation({
    mutationFn: () => api.importRepo(path.trim(), true, maxCommits),
    onSuccess: (res) => {
      qc.invalidateQueries({ queryKey: ["repositories"] });
      app.navigate({ repo: res.repository.id, view: "dashboard", rev: null, symbol: null });
      setPath("");
    },
  });
  return (
    <form
      className="panel"
      onSubmit={(e) => {
        e.preventDefault();
        if (path.trim()) imp.mutate();
      }}
    >
      <h2>Import a local repository</h2>
      <p className="muted small">
        Archaeon reads the repository with Git and never changes it, runs its hooks or fetches anything. Indexing runs in the background.
      </p>
      <div className="row">
        <input style={{ flex: 1, minWidth: 260 }} placeholder="C:\path\to\repository or /path/to/repository" value={path} onChange={(e) => setPath(e.target.value)} aria-label="Repository path" />
        <label className="check small">
          Commits
          <input type="number" min={1} max={20000} value={maxCommits} onChange={(e) => setMaxCommits(Number(e.target.value))} style={{ width: 90 }} />
        </label>
        <button className="primary" disabled={!path.trim() || imp.isPending}>
          {imp.isPending ? "Importing…" : "Import and index"}
        </button>
      </div>
      <ErrorBox error={imp.error} />
    </form>
  );
}

function Stat({ value, label }: { value: React.ReactNode; label: string }) {
  return (
    <div className="panel stat">
      <div className="value">{value}</div>
      <div className="label">{label}</div>
    </div>
  );
}

export function Dashboard() {
  const app = useApp();
  const ov = useQuery({
    queryKey: ["overview", app.repo],
    queryFn: () => api.overview(app.repo!),
    enabled: app.repo !== null,
    refetchInterval: (q) => (q.state.data?.jobs.some((j) => j.status === "running" || j.status === "queued") ? 1500 : false),
  });

  if (app.repo === null)
    return (
      <div className="grid">
        <h1>Welcome to Archaeon</h1>
        <p className="muted">Import a local Git repository to reconstruct its history: symbols, lineage across renames and moves, dependencies and the evidence behind changes.</p>
        <ImportForm />
      </div>
    );
  if (ov.isLoading) return <Loading />;
  if (ov.error) return <ErrorBox error={ov.error} />;
  const o = ov.data!;
  const active = o.jobs.find((j) => j.status === "running" || j.status === "queued");
  const langTotal = Object.values(o.languages).reduce((a, b) => a + b, 0) || 1;
  const colours = ["var(--accent)", "var(--add)", "var(--warn)", "var(--del)", "var(--muted)"];

  return (
    <div className="grid">
      <div className="row">
        <h1 style={{ margin: 0 }}>{o.repository.name}</h1>
        <span className="muted mono small">{o.repository.path}</span>
        {o.repository.origin && <span className="muted small">origin: {o.repository.origin}</span>}
      </div>
      {active && <JobProgress jobId={active.id} />}
      {o.coverage_notes.length > 0 && (
        <div className="notice">
          {o.coverage_notes.map((n) => (
            <div key={n}>{n}</div>
          ))}
        </div>
      )}
      {o.commits.indexed === 0 && !active && <Empty>This repository has not been indexed yet. Start indexing from Index settings.</Empty>}
      <div className="grid cols-4">
        <Stat value={o.commits.indexed.toLocaleString()} label={`commits indexed${o.commits.boundary ? ` · ${o.commits.boundary} boundary` : ""}`} />
        <Stat value={o.symbol_versions.toLocaleString()} label="symbol versions" />
        <Stat value={o.lineage_edges.toLocaleString()} label={`lineage links · ${o.high_confidence_edges.toLocaleString()} high confidence`} />
        <Stat value={o.ambiguous_edges.toLocaleString()} label="ambiguous links" />
      </div>
      <div className="grid cols-3">
        <div className="panel">
          <h3>History span</h3>
          <div>{when(o.commits.first_authored)}</div>
          <div className="muted small">to</div>
          <div>{when(o.commits.last_authored)}</div>
          <div className="small muted" style={{ marginTop: 8 }}>
            Coverage: {o.coverage_complete ? <Badge kind="high">complete</Badge> : <Badge kind="medium">{o.commits.indexed ? "partial" : "not indexed"}</Badge>}
          </div>
        </div>
        <div className="panel">
          <h3>Languages at HEAD</h3>
          <div className="bar" aria-hidden>
            {Object.entries(o.languages).map(([l, n], i) => (
              <span key={l} style={{ width: `${(n / langTotal) * 100}%`, background: colours[i % colours.length] }} />
            ))}
          </div>
          <ul className="list small">
            {Object.entries(o.languages).map(([l, n]) => (
              <li key={l}>
                {l}: {n} files
              </li>
            ))}
            {Object.keys(o.languages).length === 0 && <li className="muted">No supported source files.</li>}
          </ul>
        </div>
        <div className="panel">
          <h3>Parse status</h3>
          <ul className="list small">
            {Object.entries(o.parse_status).map(([s, n]) => (
              <li key={s}>
                <Badge kind={s === "ok" ? "high" : s === "partial" ? "medium" : "low"}>{s}</Badge> {n}
              </li>
            ))}
          </ul>
        </div>
      </div>
      <div className="grid cols-2">
        <div className="panel">
          <h3>Refs</h3>
          <ul className="list small scroll" style={{ maxHeight: 220 }}>
            {o.refs.map((r) => (
              <li key={r.name} className="clickable" onClick={() => app.navigate({ rev: r.sha, view: "atlas" })}>
                <span className="mono">{r.name}</span> {r.indexed ? <Badge kind="high">indexed</Badge> : <Badge>not indexed</Badge>}
              </li>
            ))}
          </ul>
        </div>
        <div className="panel">
          <h3>Skipped paths</h3>
          {o.skipped_paths.length === 0 ? (
            <div className="muted small">None.</div>
          ) : (
            <ul className="list small scroll" style={{ maxHeight: 220 }}>
              {o.skipped_paths.map((s) => (
                <li key={s.path}>
                  <span className="mono">{s.path}</span> <span className="muted">— {s.reason}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
      <ImportForm />
    </div>
  );
}
