import { useCallback, useEffect, useRef, useState, type KeyboardEvent as KeyEvent, type PointerEvent as PtrEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, type Graph, type LineageEdge, type LineageNode } from "../api";
import { useApp } from "../state";
import { CodeView, SideBySide } from "../components/CodeView";
import { GraphView } from "../components/GraphView";
import { Badge, Empty, ErrorBox, Loading, Sha, useListKeys, when } from "../components/common";

const KIND_MARK: Record<string, string> = { function: "ƒ", method: "ƒ", class: "◇", interface: "◈", type: "τ", route: "⇢" };
const SPLIT_KEY = "archaeon.explorer.split";

function useDebounced<T>(value: T, ms = 250): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

/** Lineage laid out left to right, oldest first, so it reads like the strata ruler above. */
function Timeline({ nodes, edges, current, onPick, onDiff, diffId }: { nodes: LineageNode[]; edges: LineageEdge[]; current: number; onPick: (vid: number) => void; onDiff: (e: LineageEdge) => void; diffId: number | null }) {
  const byId = new Map(nodes.map((n) => [n.version_id, n]));
  const hops = [...edges].sort((a, b) => a.commit.generation - b.commit.generation);
  const origins = nodes.filter((n) => n.origin);
  if (hops.length === 0 && origins.length === 0) return <div className="muted small" style={{ padding: 12 }}>No lineage recorded.</div>;
  return (
    <ol className="htimeline small">
      {origins.map((n) => (
        <li key={`o${n.version_id}`} className={`hop ${n.origin === "truncated" ? "truncated" : "origin"}${n.version_id === current ? " current" : ""}`}>
          <div className="row">
            <Badge kind={n.origin === "truncated" ? "ambiguous" : "added"}>{n.origin === "truncated" ? "history truncated" : "introduced"}</Badge>
          </div>
          <div className="mono muted">
            <Sha sha={n.first_commit_info.sha} link={n.first_commit_info.permalink} /> · {when(n.first_commit_info.authored_at)}
          </div>
          <div className="hop-subject" title={n.first_commit_info.subject}>{n.first_commit_info.subject}</div>
          <button className="link mono hop-name" onClick={() => onPick(n.version_id)}>{n.local_name}</button>
          {n.origin === "truncated" && <div className="muted">Earlier history is outside the indexed range.</div>}
        </li>
      ))}
      {hops.map((e) => {
        const from = byId.get(e.from_version);
        const to = byId.get(e.to_version);
        const moved = from && to && from.path !== to.path;
        return (
          <li key={e.id} className={`hop${e.ambiguous ? " uncertain" : ""}${e.to_version === current ? " current" : ""}${diffId === e.id ? " diffing" : ""}`}>
            <div className="row">
              <Badge kind={e.kind === "moved" || e.kind === "renamed" ? e.kind : e.kind === "modified" ? "modified" : "kind"}>{e.kind}</Badge>
              <Badge kind={e.confidence}>{e.confidence}</Badge>
              {e.ambiguous && <Badge kind="ambiguous">ambiguous</Badge>}
            </div>
            <div className="mono muted">
              <Sha sha={e.commit.sha} link={e.commit.permalink} /> · {when(e.commit.authored_at)}
            </div>
            <div className="hop-subject" title={e.commit.subject}>{e.commit.subject}</div>
            {from && to && (
              <div className="mono hop-name">
                {from.local_name !== to.local_name && <><button className="link" onClick={() => onPick(from.version_id)}>{from.local_name}</button> → </>}
                <button className="link" onClick={() => onPick(to.version_id)}>{to.local_name}</button>
                {moved && <div className="muted" title={`${from.path} → ${to.path}`}>{from.path} → {to.path}</div>}
              </div>
            )}
            <div className="row">
              <button className="link" onClick={() => onDiff(e)}>Show change</button>
              <span className="muted">score {e.score.toFixed(2)}</span>
            </div>
          </li>
        );
      })}
    </ol>
  );
}

function EdgeDiff({ repo, edge }: { repo: number; edge: LineageEdge }) {
  const a = useQuery({ queryKey: ["symbol", repo, edge.from_version], queryFn: () => api.symbol(repo, edge.from_version) });
  const b = useQuery({ queryKey: ["symbol", repo, edge.to_version], queryFn: () => api.symbol(repo, edge.to_version) });
  if (a.isLoading || b.isLoading) return <Loading />;
  if (a.error || b.error) return <ErrorBox error={a.error || b.error} />;
  return (
    <div>
      <div className="diff-caption mono small">
        <span>{a.data!.path}:{a.data!.span.start_line}</span>
        <span>{b.data!.path}:{b.data!.span.start_line}</span>
      </div>
      <SideBySide a={a.data!.source ?? ""} b={b.data!.source ?? ""} language={b.data!.language} />
    </div>
  );
}

/** Incoming and outgoing references of the root symbol, read from the bounded graph. */
function References({ graph, onPick }: { graph: Graph; onPick: (vid: number) => void }) {
  const byId = new Map(graph.nodes.map((n) => [n.id, n]));
  const incoming = graph.edges.filter((e) => e.target === graph.root).map((e) => ({ e, n: byId.get(e.source) }));
  const outgoing = graph.edges.filter((e) => e.source === graph.root).map((e) => ({ e, n: byId.get(e.target) }));
  const item = ({ e, n }: { e: Graph["edges"][number]; n: Graph["nodes"][number] | undefined }, i: number) => (
    <li key={i} className={n?.version_id ? "clickable" : undefined} onClick={() => n?.version_id && onPick(n.version_id)}>
      <span className="mono">{n?.label ?? (e.source === graph.root ? e.target : e.source)}</span>{" "}
      <span className="muted">{e.type}{e.resolved ? "" : " · unresolved"}</span>
    </li>
  );
  return (
    <>
      <h3 className="rule">Used by ({incoming.length})</h3>
      <ul className="list small flat">{incoming.length ? incoming.map(item) : <li className="muted">Nothing indexed refers to it.</li>}</ul>
      <h3 className="rule">Uses ({outgoing.length})</h3>
      <ul className="list small flat">{outgoing.length ? outgoing.map(item) : <li className="muted">No outgoing references found.</li>}</ul>
    </>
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
  const [split, setSplit] = useState(() => Number(localStorage.getItem(SPLIT_KEY)) || 0.58);
  const center = useRef<HTMLDivElement>(null);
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

  // Drag the divider between the code and the lineage strip.
  const startDrag = (e: PtrEvent) => {
    const box = center.current?.getBoundingClientRect();
    if (!box) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    const move = (ev: PointerEvent) => setSplit(Math.min(0.85, Math.max(0.3, (ev.clientY - box.top) / box.height)));
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      setSplit((s) => {
        localStorage.setItem(SPLIT_KEY, String(s));
        return s;
      });
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };
  const nudge = (e: KeyEvent) => {
    if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
    e.preventDefault();
    setSplit((s) => {
      const next = Math.min(0.85, Math.max(0.3, s + (e.key === "ArrowUp" ? -0.05 : 0.05)));
      localStorage.setItem(SPLIT_KEY, String(next));
      return next;
    });
  };

  if (repo === null) return <Empty>Select or import a repository first.</Empty>;
  const s = sym.data;
  const crumbs = s ? s.path.split("/") : [];

  return (
    <div className="ws explorer-ws">
      <aside className="pane" aria-label="Symbol catalogue">
        <div className="pane-head">
          <h2>Symbols</h2>
          <span className="muted small mono">{list.data?.total ?? ""}</span>
        </div>
        <div className="pane-tools stack">
          <input data-search placeholder="Search names (/)" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Symbol filter" />
          <select value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Kind filter">
            <option value="">All kinds</option>
            {["function", "method", "class", "route", "interface", "type"].map((k) => <option key={k}>{k}</option>)}
          </select>
        </div>
        <div className="pane-body">
          {list.isLoading && <Loading />}
          <ErrorBox error={list.error} />
          <ul className="catalogue small">
            {symbols?.map((x) => (
              <li key={x.version_id} className={x.version_id === app.symbol ? "selected" : undefined} onClick={() => pick(x.version_id)}>
                <span className="mark" aria-hidden="true">{KIND_MARK[x.kind] ?? "·"}</span>
                <span className="mono name">{x.local_name}</span>
                <span className="muted where" title={x.path}>{x.path}</span>
              </li>
            ))}
          </ul>
          {symbols && symbols.length === 0 && <Empty>No symbols match at this revision.</Empty>}
        </div>
      </aside>

      <section className="pane center" ref={center} aria-label="Symbol source and lineage">
        {app.symbol === null ? (
          <div className="pane-body"><Empty>Select a symbol to see its code, lineage and dependencies.</Empty></div>
        ) : sym.isLoading ? (
          <Loading />
        ) : sym.error ? (
          <ErrorBox error={sym.error} />
        ) : s && (
          <>
            <div className="pane-head symbol-head">
              <div className="crumbline mono small">
                {crumbs.map((c, i) => (
                  <span key={i}>{i > 0 && <span className="sep">/</span>}{c}</span>
                ))}
                <span className="sep">:</span>
                <span>{s.span.start_line}–{s.span.end_line}</span>
              </div>
              <div className="row">
                <h2 className="mono symbol-name">{s.qualified_name.split(":").pop()}</h2>
                <Badge kind="kind">{s.kind}</Badge>
                {s.has_error && <Badge kind="medium">parse errors</Badge>}
                <span style={{ flex: 1 }} />
                <span className="muted small">first seen in <Sha sha={s.first_commit} /></span>
                {s.permalink && <a className="small" href={s.permalink} target="_blank" rel="noreferrer noopener">permalink</a>}
                {diffEdge && <button onClick={() => setDiffEdge(null)}>Back to source</button>}
                <button onClick={() => app.navigate({ view: "evidence" })}>Ask why…</button>
              </div>
              {s.docstring && <p className="small muted docstring">{s.docstring}</p>}
            </div>
            <div className="split-top" style={{ flexBasis: `${split * 100}%` }}>
              {diffEdge ? <EdgeDiff repo={repo} edge={diffEdge} /> : <CodeView code={s.source ?? ""} language={s.language} firstLine={s.span.start_line} />}
            </div>
            <div className="divider" role="separator" aria-orientation="horizontal" aria-label="Resize code and lineage" aria-valuenow={Math.round(split * 100)} tabIndex={0} onPointerDown={startDrag} onKeyDown={nudge} />
            <div className="split-bottom">
              <div className="pane-head">
                <h2>Lineage</h2>
                <label className="check small"><input type="checkbox" checked={showIdentical} onChange={(e) => setShowIdentical(e.target.checked)} /> identical hops</label>
              </div>
              <div className="strip">
                {lineage.isLoading ? <Loading /> : lineage.error ? <ErrorBox error={lineage.error} /> : lineage.data && (
                  <Timeline nodes={lineage.data.nodes} edges={lineage.data.edges} current={app.symbol} onPick={pick} onDiff={setDiffEdge} diffId={diffEdge?.id ?? null} />
                )}
              </div>
            </div>
          </>
        )}
      </section>

      <aside className="pane inspector" aria-label="Dependencies">
        <div className="pane-head">
          <h2>Dependencies</h2>
          <select value={depth} onChange={(e) => setDepth(Number(e.target.value))} aria-label="Depth">
            {[1, 2, 3].map((d) => <option key={d} value={d}>depth {d}</option>)}
          </select>
        </div>
        <div className="pane-body">
          {app.symbol === null ? (
            <div className="muted small inspector-body">References appear here for the selected symbol.</div>
          ) : graph.isLoading ? (
            <Loading />
          ) : graph.error ? (
            <div className="muted small inspector-body">Not in the dependency graph at this revision.</div>
          ) : graph.data && (
            <>
              <GraphView graph={graph.data} onSelect={pick} />
              <div className="legend small muted">
                <span><i className="ln solid" /> resolved</span>
                <span><i className="ln dashed" /> unresolved</span>
                <span className="mono">{graph.data.nodes.length} nodes{graph.data.truncated ? " · truncated" : ""}</span>
              </div>
              <div className="inspector-body">
                <References graph={graph.data} onPick={pick} />
              </div>
            </>
          )}
        </div>
      </aside>
    </div>
  );
}
