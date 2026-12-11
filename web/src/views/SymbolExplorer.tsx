import { useCallback, useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, type LineageEdge, type LineageNode } from "../api";
import { useApp } from "../state";
import { CodeView, SideBySide } from "../components/CodeView";
import { GraphView } from "../components/GraphView";
import { Badge, Empty, ErrorBox, Loading, Sha, useListKeys, when } from "../components/common";

function useDebounced<T>(value: T, ms = 250): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

function Timeline({ nodes, edges, current, onPick, onDiff }: { nodes: LineageNode[]; edges: LineageEdge[]; current: number; onPick: (vid: number) => void; onDiff: (e: LineageEdge) => void }) {
  const byId = new Map(nodes.map((n) => [n.version_id, n]));
  const sorted = [...edges].sort((a, b) => b.commit.generation - a.commit.generation);
  const origins = nodes.filter((n) => n.origin);
  return (
    <ul className="timeline small">
      {sorted.map((e) => {
        const from = byId.get(e.from_version);
        const to = byId.get(e.to_version);
        return (
          <li key={e.id}>
            <div className="row">
              <Badge kind="kind">{e.kind}</Badge>
              <Badge kind={e.confidence}>{e.confidence}</Badge>
              {e.ambiguous && <Badge kind="ambiguous">ambiguous</Badge>}
              <span className="muted">score {e.score.toFixed(2)}</span>
            </div>
            <div>
              <Sha sha={e.commit.sha} link={e.commit.permalink} /> {e.commit.subject}
            </div>
            <div className="muted">
              {when(e.commit.authored_at)} · {e.commit.author_name}
            </div>
            {from && to && (
              <div className="mono">
                <button className="link" onClick={() => onPick(from.version_id)}>{from.path}::{from.local_name}</button> →{" "}
                <button className="link" style={{ fontWeight: to.version_id === current ? 600 : 400 }} onClick={() => onPick(to.version_id)}>
                  {to.path}::{to.local_name}
                </button>
              </div>
            )}
            <button className="link" onClick={() => onDiff(e)}>Show diff</button>
          </li>
        );
      })}
      {origins.map((n) => (
        <li key={`o${n.version_id}`} className={n.origin === "truncated" ? "truncated" : "origin"}>
          <div className="row">
            <Badge kind={n.origin === "truncated" ? "medium" : "high"}>{n.origin === "truncated" ? "history truncated" : "introduced"}</Badge>
          </div>
          <div>
            <Sha sha={n.first_commit_info.sha} link={n.first_commit_info.permalink} /> {n.first_commit_info.subject}
          </div>
          <div className="muted">{when(n.first_commit_info.authored_at)} · {n.first_commit_info.author_name}</div>
          <div className="mono">
            <button className="link" onClick={() => onPick(n.version_id)}>{n.path}::{n.local_name}</button>
          </div>
          {n.origin === "truncated" && <div className="muted">Earlier history is outside the indexed range.</div>}
        </li>
      ))}
      {edges.length === 0 && origins.length === 0 && <li className="muted">No lineage recorded.</li>}
    </ul>
  );
}

function EdgeDiff({ repo, edge }: { repo: number; edge: LineageEdge }) {
  const a = useQuery({ queryKey: ["symbol", repo, edge.from_version], queryFn: () => api.symbol(repo, edge.from_version) });
  const b = useQuery({ queryKey: ["symbol", repo, edge.to_version], queryFn: () => api.symbol(repo, edge.to_version) });
  if (a.isLoading || b.isLoading) return <Loading />;
  if (a.error || b.error) return <ErrorBox error={a.error || b.error} />;
  return (
    <div>
      <div className="small muted" style={{ padding: "6px 12px" }}>
        {a.data!.path}::{a.data!.local_name} → {b.data!.path}::{b.data!.local_name} in <Sha sha={edge.commit.sha} link={edge.commit.permalink} />
      </div>
      <SideBySide a={a.data!.source ?? ""} b={b.data!.source ?? ""} language={b.data!.language} />
    </div>
  );
}

export function SymbolExplorer() {
  const app = useApp();
  const repo = app.repo;
  const [q, setQ] = useState("");
  const [kind, setKind] = useState("");
  const [diffEdge, setDiffEdge] = useState<LineageEdge | null>(null);
  const [showIdentical, setShowIdentical] = useState(false);
  const [depth, setDepth] = useState(1);
  const dq = useDebounced(q);

  const list = useQuery({
    queryKey: ["symbols", repo, app.rev, dq, kind],
    queryFn: () => api.symbols(repo!, { revision: app.rev ?? undefined, q: dq || undefined, kind: kind || undefined, limit: 300 }),
    enabled: repo !== null,
  });
  const sym = useQuery({ queryKey: ["symbol", repo, app.symbol], queryFn: () => api.symbol(repo!, app.symbol!), enabled: repo !== null && app.symbol !== null });
  const lineage = useQuery({ queryKey: ["lineage", repo, app.symbol, showIdentical], queryFn: () => api.lineage(repo!, app.symbol!, showIdentical), enabled: repo !== null && app.symbol !== null });
  const graph = useQuery({
    queryKey: ["graph", repo, app.rev, app.symbol, depth],
    queryFn: () => api.graph(repo!, { revision: app.rev ?? undefined, root: `v:${app.symbol}`, depth, max_nodes: 80 }),
    enabled: repo !== null && !!sym.data,
    retry: false,
  });
  const symbols = list.data?.symbols;
  const index = symbols?.findIndex((s) => s.version_id === app.symbol) ?? -1;
  const select = useCallback((i: number) => symbols && app.navigate({ symbol: symbols[i].version_id }), [symbols, app]);
  useListKeys(symbols, Math.max(0, index), select);
  const pick = useCallback((vid: number) => { setDiffEdge(null); app.navigate({ symbol: vid }); }, [app]);

  if (repo === null) return <Empty>Select or import a repository first.</Empty>;

  return (
    <div className="explorer">
      <div className="col">
        <div className="panel flush" style={{ flex: 1 }}>
          <div className="panel-head" style={{ flexDirection: "column", alignItems: "stretch" }}>
            <h2>Symbols {list.data && <span className="muted small">({list.data.total})</span>}</h2>
            <input data-search placeholder="Search names (/)" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Symbol filter" />
            <select value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Kind filter">
              <option value="">All kinds</option>
              {["function", "method", "class", "route", "interface", "type"].map((k) => <option key={k}>{k}</option>)}
            </select>
          </div>
          <div className="scroll" style={{ flex: 1 }}>
            {list.isLoading && <Loading />}
            <ErrorBox error={list.error} />
            <ul className="list small">
              {symbols?.map((s) => (
                <li key={s.version_id} className={`clickable${s.version_id === app.symbol ? " selected" : ""}`} onClick={() => pick(s.version_id)}>
                  <div className="mono">{s.local_name}</div>
                  <div className="muted">{s.kind} · {s.path}</div>
                </li>
              ))}
            </ul>
            {symbols && symbols.length === 0 && <Empty>No symbols at this revision.</Empty>}
          </div>
        </div>
      </div>
      <div className="col">
        {app.symbol === null ? (
          <div className="panel"><Empty>Select a symbol to see its code, lineage and dependencies.</Empty></div>
        ) : sym.isLoading ? (
          <Loading />
        ) : sym.error ? (
          <ErrorBox error={sym.error} />
        ) : (
          <>
            <div className="panel">
              <div className="row">
                <h2 className="mono" style={{ margin: 0 }}>{sym.data!.qualified_name}</h2>
                <Badge kind="kind">{sym.data!.kind}</Badge>
                {sym.data!.has_error && <Badge kind="medium">parse errors</Badge>}
              </div>
              <div className="small muted">
                {sym.data!.path}:{sym.data!.span.start_line}–{sym.data!.span.end_line} · version first seen in <Sha sha={sym.data!.first_commit} />
                {sym.data!.permalink && <> · <a href={sym.data!.permalink} target="_blank" rel="noreferrer noopener">permalink</a></>}
              </div>
              {sym.data!.docstring && <p className="small">{sym.data!.docstring}</p>}
            </div>
            <div className="panel flush" style={{ flex: 1 }}>
              <div className="panel-head">
                <h2>{diffEdge ? `Diff: ${diffEdge.kind}` : "Source"}</h2>
                {diffEdge && <button onClick={() => setDiffEdge(null)}>Back to source</button>}
                <button onClick={() => app.navigate({ view: "evidence" })}>Ask why…</button>
              </div>
              <div className="scroll" style={{ flex: 1 }}>
                {diffEdge ? <EdgeDiff repo={repo} edge={diffEdge} /> : <CodeView code={sym.data!.source ?? ""} language={sym.data!.language} firstLine={sym.data!.span.start_line} />}
              </div>
            </div>
          </>
        )}
      </div>
      <div className="col right">
        <div className="panel" style={{ flex: 3 }}>
          <div className="row">
            <h2 style={{ flex: 1, margin: 0 }}>Lineage</h2>
            <label className="check small"><input type="checkbox" checked={showIdentical} onChange={(e) => setShowIdentical(e.target.checked)} /> identical hops</label>
          </div>
          <div className="scroll" style={{ flex: 1, marginTop: 8 }}>
            {app.symbol === null ? <div className="muted small">—</div> : lineage.isLoading ? <Loading /> : lineage.error ? <ErrorBox error={lineage.error} /> : (
              <Timeline nodes={lineage.data!.nodes} edges={lineage.data!.edges} current={app.symbol} onPick={pick} onDiff={setDiffEdge} />
            )}
          </div>
        </div>
        <div className="panel" style={{ flex: 2 }}>
          <div className="row">
            <h2 style={{ flex: 1, margin: 0 }}>Dependencies</h2>
            <select value={depth} onChange={(e) => setDepth(Number(e.target.value))} aria-label="Depth">
              {[1, 2, 3].map((d) => <option key={d} value={d}>depth {d}</option>)}
            </select>
          </div>
          {app.symbol === null ? null : graph.isLoading ? <Loading /> : graph.error ? <div className="muted small">Not in the dependency graph at this revision.</div> : graph.data && (
            <>
              <GraphView graph={graph.data} onSelect={pick} />
              <div className="small muted">
                {graph.data.nodes.length} nodes · {graph.data.edges.filter((e) => !e.resolved).length} unresolved (dashed){graph.data.truncated ? " · truncated" : ""}
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
