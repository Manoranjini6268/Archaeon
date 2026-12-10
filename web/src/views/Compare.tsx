import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import { useApp } from "../state";
import { RevisionPicker } from "../components/RevisionPicker";
import { Badge, CommitLine, download, Empty, ErrorBox, Loading, UnifiedDiff } from "../components/common";

const STATUS_ORDER = ["moved_modified", "moved", "renamed", "modified", "reformatted", "file_renamed"];

export function Compare() {
  const app = useApp();
  const repo = app.repo;
  const [path, setPath] = useState("");
  const [applied, setApplied] = useState("");
  const [open, setOpen] = useState<number | null>(null);
  const ready = repo !== null && !!app.base && !!app.head;
  const cmp = useQuery({
    queryKey: ["compare", repo, app.base, app.head, applied],
    queryFn: () => api.compare(repo!, app.base!, app.head!, applied || undefined),
    enabled: ready,
  });

  if (repo === null) return <Empty>Select or import a repository first.</Empty>;

  const exportAs = async (format: "json" | "markdown") => {
    const body = await api.exportDossier({ repository_id: repo, kind: "compare", format, base: app.base, head: app.head, path: applied || null });
    const text = typeof body === "string" ? body : JSON.stringify(body, null, 2);
    download(`archaeon-compare-${app.base!.slice(0, 8)}-${app.head!.slice(0, 8)}.${format === "json" ? "json" : "md"}`, text, format === "json" ? "application/json" : "text/markdown");
  };

  const r = cmp.data;
  const changed = r ? [...r.changed].sort((a, b) => STATUS_ORDER.indexOf(a.status) - STATUS_ORDER.indexOf(b.status)) : [];

  return (
    <div className="grid">
      <div className="panel row">
        <h2 style={{ margin: 0 }}>Compare</h2>
        <label className="check small">Base <RevisionPicker repo={repo} value={app.base} onChange={(base) => app.navigate({ base })} label="Base revision" /></label>
        <label className="check small">Head <RevisionPicker repo={repo} value={app.head} onChange={(head) => app.navigate({ head })} label="Head revision" /></label>
        <button onClick={() => app.navigate({ base: app.head, head: app.base })} disabled={!ready}>Swap</button>
        <form className="row" onSubmit={(e) => { e.preventDefault(); setApplied(path.trim()); }}>
          <input data-search placeholder="Limit to path prefix" value={path} onChange={(e) => setPath(e.target.value)} aria-label="Path scope" />
          <button>Apply</button>
        </form>
        {r && (
          <>
            <button onClick={() => exportAs("markdown")}>Export Markdown</button>
            <button onClick={() => exportAs("json")}>Export JSON</button>
          </>
        )}
      </div>
      {!app.base || !app.head ? (
        <Empty>Pick a base and a head revision. Leaving a picker on HEAD compares against the current head; choose a commit for each to begin.</Empty>
      ) : cmp.isLoading ? (
        <Loading what="Comparing" />
      ) : cmp.error ? (
        <ErrorBox error={cmp.error} />
      ) : r && (
        <>
          <div className="panel small">
            <div>Base: <CommitLine c={r.base} /></div>
            <div>Head: <CommitLine c={r.head} /></div>
            <div className="muted">
              Relation: {r.relation.replace(/_/g, " ")} · {r.commits_between} commits between
            </div>
            <div className="row" style={{ marginTop: 6 }}>
              {Object.entries(r.summary).map(([k, v]) => (
                <Badge key={k} kind={k === "added" ? "added" : k === "removed" ? "removed" : "kind"}>
                  {k.replace(/_/g, " ")}: {v}
                </Badge>
              ))}
            </div>
          </div>
          <div className="grid cols-2" style={{ alignItems: "start" }}>
            <div className="panel">
              <h3>Changed symbols ({changed.length})</h3>
              {changed.length === 0 && <div className="muted small">No symbol changed.</div>}
              <ul className="list small">
                {changed.map((c, i) => (
                  <li key={i} className="clickable" onClick={() => setOpen(open === i ? null : i)}>
                    <div className="row">
                      <Badge kind="kind">{c.status.replace(/_/g, " ")}</Badge>
                      <span className="mono">
                        {c.base.path === c.head.path && c.base.local_name === c.head.local_name ? `${c.head.path}::${c.head.local_name}` : `${c.base.path}::${c.base.local_name} → ${c.head.path}::${c.head.local_name}`}
                      </span>
                      <button className="link" onClick={(e) => { e.stopPropagation(); app.navigate({ view: "symbols", symbol: c.head.version_id, rev: r.head.sha }); }}>open</button>
                    </div>
                    {open === i && c.diff !== undefined && <UnifiedDiff text={c.diff} />}
                  </li>
                ))}
              </ul>
            </div>
            <div className="grid">
              <div className="panel">
                <h3>Added ({r.added.length})</h3>
                <ul className="list small">{r.added.map((s) => <li key={s.version_id} className="mono">{s.path}::{s.local_name}</li>)}</ul>
                <h3 style={{ marginTop: 12 }}>Removed ({r.removed.length})</h3>
                <ul className="list small">{r.removed.map((s) => <li key={s.version_id} className="mono">{s.path}::{s.local_name}</li>)}</ul>
              </div>
              <div className="panel">
                <h3>Dependency changes</h3>
                <ul className="list small">
                  {r.edges_added.map((e, i) => <li key={`a${i}`}><Badge kind="added">+</Badge> <span className="mono">{e.source} —{e.type}→ {e.target}</span>{e.unresolved && <span className="muted"> (unresolved)</span>}</li>)}
                  {r.edges_removed.map((e, i) => <li key={`r${i}`}><Badge kind="removed">−</Badge> <span className="mono">{e.source} —{e.type}→ {e.target}</span>{e.unresolved && <span className="muted"> (unresolved)</span>}</li>)}
                  {r.edges_added.length + r.edges_removed.length === 0 && <li className="muted">None.</li>}
                </ul>
              </div>
              <div className="panel">
                <h3>Files ({r.file_changes.length})</h3>
                <ul className="list small scroll" style={{ maxHeight: 300 }}>
                  {r.file_changes.map((f, i) => (
                    <li key={i}>
                      <Badge kind={f.status === "added" || f.status === "A" ? "added" : f.status === "removed" || f.status === "D" ? "removed" : "kind"}>{f.status}</Badge>{" "}
                      <span className="mono">{f.old_path && f.new_path && f.old_path !== f.new_path ? `${f.old_path} → ${f.new_path}` : f.new_path ?? f.old_path}</span>
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
