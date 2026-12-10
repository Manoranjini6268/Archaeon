import { useCallback, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import { useApp } from "../state";
import { DagLanes } from "../components/DagLanes";
import { Badge, CommitLine, Empty, ErrorBox, Loading, Sha, useListKeys, when } from "../components/common";

const PAGE = 200;

function CommitPanel({ repo, sha }: { repo: number; sha: string }) {
  const app = useApp();
  const q = useQuery({ queryKey: ["commit", repo, sha], queryFn: () => api.commit(repo, sha) });
  if (q.isLoading) return <Loading />;
  if (q.error) return <ErrorBox error={q.error} />;
  const c = q.data!;
  return (
    <div className="grid">
      <div>
        <CommitLine c={c} />
      </div>
      <pre className="small" style={{ background: "var(--panel-2)", padding: 8, borderRadius: 6 }}>
        {c.message}
      </pre>
      <div className="row small">
        Parents:{" "}
        {c.parents.length ? c.parents.map((p) => <button key={p} className="link mono" onClick={() => app.navigate({ rev: p })}>{p.slice(0, 10)}</button>) : <span className="muted">none (root)</span>}
        {c.is_boundary && <Badge kind="medium">history boundary</Badge>}
      </div>
      <div className="row">
        <button onClick={() => app.navigate({ rev: c.sha, view: "symbols" })}>Browse symbols here</button>
        {c.parents[0] && <button onClick={() => app.navigate({ base: c.parents[0], head: c.sha, view: "compare" })}>Compare with parent</button>}
      </div>
      <div>
        <h3>Files ({c.changes.length})</h3>
        <ul className="list small">
          {c.changes.map((f, i) => (
            <li key={i}>
              <Badge kind={f.status === "A" ? "added" : f.status === "D" ? "removed" : "kind"}>{f.status}</Badge>{" "}
              <span className="mono">{f.old_path && f.old_path !== f.new_path ? `${f.old_path} → ${f.new_path}` : f.new_path ?? f.old_path}</span>
            </li>
          ))}
        </ul>
      </div>
      <div>
        <h3>Symbol lineage in this commit ({c.symbol_changes.length})</h3>
        {c.symbol_changes.length === 0 ? (
          <div className="muted small">No symbol-level changes recorded.</div>
        ) : (
          <ul className="list small">
            {c.symbol_changes.map((s, i) => (
              <li key={i} className="clickable" onClick={() => app.navigate({ symbol: s.to_version, view: "symbols", rev: c.sha })}>
                <Badge kind="kind">{s.kind}</Badge> <Badge kind={s.confidence}>{s.confidence}</Badge>
                {s.ambiguous ? <Badge kind="ambiguous">ambiguous</Badge> : null} <span className="mono">{s.from_name === s.to_name ? s.to_name : `${s.from_name} → ${s.to_name}`}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

export function Atlas() {
  const app = useApp();
  const repo = app.repo;
  const [path, setPath] = useState("");
  const [appliedPath, setAppliedPath] = useState("");
  const [pages, setPages] = useState(1);
  const [selected, setSelected] = useState<string | null>(app.rev);
  const commits = useQuery({
    queryKey: ["commits", repo, appliedPath, app.rev, pages],
    queryFn: () => api.commits(repo!, { limit: PAGE * pages, path: appliedPath || undefined, revision: app.rev ?? undefined }),
    enabled: repo !== null,
  });
  const hotspots = useQuery({ queryKey: ["hotspots", repo, appliedPath], queryFn: () => api.hotspots(repo!, appliedPath || undefined), enabled: repo !== null });
  const list = commits.data?.commits;
  const index = list?.findIndex((c) => c.sha === selected) ?? -1;
  const select = useCallback((i: number) => list && setSelected(list[i].sha), [list]);
  useListKeys(list, Math.max(0, index), select);

  if (repo === null) return <Empty>Select or import a repository first.</Empty>;
  const maxHot = Math.max(1, ...(hotspots.data?.map((h) => h.commits) ?? [1]));

  return (
    <div className="grid atlas">
      <div className="panel flush">
        <div className="panel-head">
          <h2>History atlas</h2>
          <form
            className="row"
            onSubmit={(e) => {
              e.preventDefault();
              setAppliedPath(path.trim());
              setPages(1);
            }}
          >
            <input data-search placeholder="Filter by path prefix, e.g. src/auth" value={path} onChange={(e) => setPath(e.target.value)} aria-label="Path filter" />
            <button>Filter</button>
            {appliedPath && (
              <button type="button" onClick={() => { setPath(""); setAppliedPath(""); }}>
                Clear
              </button>
            )}
          </form>
          <span className="muted small">{commits.data ? `${commits.data.commits.length} of ${commits.data.total}` : ""}</span>
        </div>
        {commits.isLoading && <Loading />}
        <ErrorBox error={commits.error} />
        {list && list.length === 0 && <Empty>No indexed commits match.</Empty>}
        {list && list.length > 0 && <DagLanes commits={list} selected={selected} onSelect={setSelected} />}
        {commits.data && commits.data.commits.length < commits.data.total && (
          <div style={{ padding: 8 }}>
            <button onClick={() => setPages((p) => p + 1)}>Load more</button>
          </div>
        )}
      </div>
      <div className="grid">
        <div className="panel">
          {selected && repo !== null ? <CommitPanel repo={repo} sha={selected} /> : <div className="muted">Select a commit (click, or j / k).</div>}
        </div>
        <div className="panel">
          <h3>Hotspots{appliedPath ? ` under ${appliedPath}` : ""}</h3>
          <ul className="list small">
            {hotspots.data?.slice(0, 25).map((h) => (
              <li key={h.path} className="clickable" onClick={() => { setPath(h.path); setAppliedPath(h.path); }}>
                <div className="row" style={{ justifyContent: "space-between" }}>
                  <span className="mono">{h.path}</span>
                  <span className="muted">{h.commits}</span>
                </div>
                <div className="bar" style={{ height: 4 }}>
                  <span style={{ width: `${(h.commits / maxHot) * 100}%`, background: "var(--accent)" }} />
                </div>
              </li>
            ))}
          </ul>
        </div>
        {list && list[0] && (
          <div className="small muted">
            Newest listed: <Sha sha={list[0].sha} /> {when(list[0].committed_at)}
          </div>
        )}
      </div>
    </div>
  );
}
