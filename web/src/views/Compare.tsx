import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, type Commit, type CompareResult, type Symbol as Sym } from "../api";
import { useApp } from "../state";
import { RevisionPicker } from "../components/RevisionPicker";
import { SideBySide } from "../components/CodeView";
import { Badge, download, Empty, ErrorBox, Loading, Sha, when } from "../components/common";

type Group = "modified" | "moved" | "added" | "removed";
type Filter = "all" | Group | "files";

interface Item {
  key: string;
  group: Group;
  status: string;
  base: Sym | null;
  head: Sym | null;
}

const MARK: Record<Group, string> = { added: "+", removed: "−", modified: "~", moved: "↦" };
const ORDER: Group[] = ["moved", "modified", "added", "removed"];

function groupOf(status: string): Group {
  return status.startsWith("moved") || status.includes("renamed") ? "moved" : "modified";
}

function items(r: CompareResult): Item[] {
  const out: Item[] = [
    ...r.changed.map((c) => ({ key: `c${c.base.version_id}-${c.head.version_id}`, group: groupOf(c.status), status: c.status, base: c.base, head: c.head })),
    ...r.added.map((s) => ({ key: `a${s.version_id}`, group: "added" as const, status: "added", base: null, head: s })),
    ...r.removed.map((s) => ({ key: `r${s.version_id}`, group: "removed" as const, status: "removed", base: s, head: null })),
  ];
  return out.sort((a, b) => ORDER.indexOf(a.group) - ORDER.indexOf(b.group));
}

function label(s: Sym | null) {
  return s ? `${s.path}::${s.local_name}` : "";
}

function RevHead({ tag, c, picker }: { tag: string; c: Commit | undefined; picker: ReactNode }) {
  return (
    <div className="revhead">
      <span className="revtag" aria-hidden="true">{tag}</span>
      <div className="revbody">
        {picker}
        {c ? (
          <div className="small">
            <Sha sha={c.sha} link={c.permalink} /> <span className="subject">{c.subject}</span>
            <div className="muted">{c.author_name} · {when(c.authored_at)}</div>
          </div>
        ) : (
          <div className="small muted">Choose a revision.</div>
        )}
      </div>
    </div>
  );
}

/** Side-by-side source of the selected symbol at both revisions. */
function SymbolDiff({ repo, item }: { repo: number; item: Item }) {
  const a = useQuery({ queryKey: ["symbol", repo, item.base?.version_id], queryFn: () => api.symbol(repo, item.base!.version_id), enabled: !!item.base });
  const b = useQuery({ queryKey: ["symbol", repo, item.head?.version_id], queryFn: () => api.symbol(repo, item.head!.version_id), enabled: !!item.head });
  if (a.isLoading || b.isLoading) return <Loading />;
  if (a.error || b.error) return <ErrorBox error={a.error || b.error} />;
  return (
    <>
      <div className="diff-caption mono small">
        <span>{item.base ? `A  ${item.base.path}:${item.base.span.start_line}` : "A  (not present)"}</span>
        <span>{item.head ? `B  ${item.head.path}:${item.head.span.start_line}` : "B  (not present)"}</span>
      </div>
      <SideBySide a={a.data?.source ?? ""} b={b.data?.source ?? ""} language={(b.data ?? a.data)?.language} />
    </>
  );
}

export function Compare() {
  const app = useApp();
  const repo = app.repo;
  const [path, setPath] = useState("");
  const [applied, setApplied] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [needle, setNeedle] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const ready = repo !== null && !!app.base && !!app.head;
  const cmp = useQuery({
    queryKey: ["compare", repo, app.base, app.head, applied],
    queryFn: () => api.compare(repo!, app.base!, app.head!, applied || undefined),
    enabled: ready,
  });
  const r = cmp.data;
  const all = useMemo(() => (r ? items(r) : []), [r]);
  const counts = useMemo(() => {
    const c: Record<Group, number> = { modified: 0, moved: 0, added: 0, removed: 0 };
    all.forEach((i) => c[i.group]++);
    return c;
  }, [all]);
  const shown = all.filter((i) => (filter === "all" || filter === i.group) && (!needle || label(i.head ?? i.base).toLowerCase().includes(needle.toLowerCase())));
  const current = all.find((i) => i.key === selected) ?? null;

  // Start on the first changed symbol whenever a new comparison loads.
  useEffect(() => {
    setSelected(all[0]?.key ?? null);
  }, [all]);

  if (repo === null) return <Empty>Select or import a repository first.</Empty>;

  const exportAs = async (format: "json" | "markdown") => {
    const body = await api.exportDossier({ repository_id: repo, kind: "compare", format, base: app.base, head: app.head, path: applied || null });
    const text = typeof body === "string" ? body : JSON.stringify(body, null, 2);
    download(`archaeon-compare-${app.base!.slice(0, 8)}-${app.head!.slice(0, 8)}.${format === "json" ? "json" : "md"}`, text, format === "json" ? "application/json" : "text/markdown");
  };

  const paths = current ? new Set([current.base?.path, current.head?.path].filter(Boolean) as string[]) : new Set<string>();
  const deps = r
    ? [
        ...r.edges_added.filter((e) => paths.has(e.source) || paths.has(e.target)).map((e) => ({ ...e, sign: "+" })),
        ...r.edges_removed.filter((e) => paths.has(e.source) || paths.has(e.target)).map((e) => ({ ...e, sign: "−" })),
      ]
    : [];

  return (
    <div className="ws compare-ws">
      <header className="compare-head">
        <RevHead tag="A" c={r?.base} picker={<RevisionPicker repo={repo} value={app.base} onChange={(base) => app.navigate({ base })} label="Base revision (A)" />} />
        <button className="swap" onClick={() => app.navigate({ base: app.head, head: app.base })} disabled={!ready} title="Swap A and B" aria-label="Swap A and B">⇄</button>
        <RevHead tag="B" c={r?.head} picker={<RevisionPicker repo={repo} value={app.head} onChange={(head) => app.navigate({ head })} label="Head revision (B)" />} />
        <div className="compare-tools">
          <form className="row" onSubmit={(e) => { e.preventDefault(); setApplied(path.trim()); }}>
            <input data-search placeholder="Limit to path prefix" value={path} onChange={(e) => setPath(e.target.value)} aria-label="Path scope" />
            <button>Apply</button>
          </form>
          {r && (
            <div className="row">
              <button onClick={() => exportAs("markdown")}>Export Markdown</button>
              <button onClick={() => exportAs("json")}>Export JSON</button>
            </div>
          )}
        </div>
      </header>

      {!app.base || !app.head ? (
        <div className="ws-note"><Empty>Pick revision A and revision B above, or click a tick on the ruler for B and shift-click one for A.</Empty></div>
      ) : cmp.isLoading ? (
        <div className="ws-note"><Loading what="Comparing" /></div>
      ) : cmp.error ? (
        <div className="ws-note"><ErrorBox error={cmp.error} /></div>
      ) : r && (
        <>
          <div className="compare-summary mono small">
            <span>{r.relation.replace(/_/g, " ")}</span>
            <span>{r.commits_between} commits between</span>
            <span className="c-mod">~ {counts.modified} modified</span>
            <span className="c-moved">↦ {counts.moved} moved</span>
            <span className="c-add">+ {counts.added} added</span>
            <span className="c-del">− {counts.removed} removed</span>
            <span>{r.edges_added.length} / {r.edges_removed.length} dependencies ±</span>
            <span>{r.file_changes.length} files</span>
          </div>
          <div className="compare-body">
            <aside className="pane" aria-label="Changes">
              <div className="chips" role="tablist" aria-label="Show">
                {(["all", "modified", "moved", "added", "removed", "files"] as Filter[]).map((f) => (
                  <button key={f} role="tab" aria-selected={filter === f} className={`chip${filter === f ? " on" : ""}`} onClick={() => setFilter(f)}>
                    {f === "all" ? `All ${all.length}` : f === "files" ? `Files ${r.file_changes.length}` : `${MARK[f]} ${counts[f]}`}
                    <span className="sr-only">{f === "all" || f === "files" ? "" : ` ${f}`}</span>
                  </button>
                ))}
              </div>
              {filter !== "files" && (
                <div className="pane-tools">
                  <input placeholder="Filter symbols" value={needle} onChange={(e) => setNeedle(e.target.value)} aria-label="Filter symbols" />
                </div>
              )}
              <div className="pane-body">
                {filter === "files" ? (
                  <ul className="changes small">
                    {r.file_changes.map((f, i) => {
                      const g: Group = f.status === "A" || f.status === "added" ? "added" : f.status === "D" || f.status === "removed" ? "removed" : f.old_path && f.new_path && f.old_path !== f.new_path ? "moved" : "modified";
                      return (
                        <li key={i} className={`g-${g}`}>
                          <span className="mark" aria-label={g}>{MARK[g]}</span>
                          <span className="mono">
                            {g === "moved" ? <>{f.old_path}<br />→ {f.new_path}</> : f.new_path ?? f.old_path}
                          </span>
                        </li>
                      );
                    })}
                  </ul>
                ) : (
                  <ul className="changes small" role="listbox" aria-label="Changed symbols">
                    {shown.map((i) => (
                      <li key={i.key} role="option" aria-selected={selected === i.key} className={`g-${i.group}${selected === i.key ? " selected" : ""}`} onClick={() => setSelected(i.key)}>
                        <span className="mark" aria-label={i.group}>{MARK[i.group]}</span>
                        <span>
                          <span className="mono name">{(i.head ?? i.base)!.local_name}</span>
                          <span className="muted where">
                            {i.group === "moved" && i.base && i.head && i.base.path !== i.head.path ? `${i.base.path} → ${i.head.path}` : (i.head ?? i.base)!.path}
                          </span>
                        </span>
                      </li>
                    ))}
                    {shown.length === 0 && <li className="muted">Nothing matches.</li>}
                  </ul>
                )}
              </div>
            </aside>
            <section className="pane" aria-label="Selected symbol">
              {current ? (
                <>
                  <div className="pane-head">
                    <Badge kind={current.group}>{current.status.replace(/_/g, " ")}</Badge>
                    <h2 className="mono">
                      {current.base && current.head && label(current.base) !== label(current.head) ? (
                        <>{label(current.base)} <span className="muted">→</span> {label(current.head)}</>
                      ) : (
                        label(current.head ?? current.base)
                      )}
                    </h2>
                    <button
                      className="link small"
                      onClick={() => {
                        const s = current.head ?? current.base!;
                        app.navigate({ view: "symbols", symbol: s.version_id, rev: current.head ? r.head.sha : r.base.sha });
                      }}
                    >
                      Open in explorer
                    </button>
                  </div>
                  <div className="pane-body">
                    <SymbolDiff repo={repo} item={current} />
                  </div>
                  <div className="deps">
                    <h3>Dependency changes for {[...paths].join(" → ")} ({deps.length})</h3>
                    <ul className="list small flat">
                      {deps.map((e, i) => (
                        <li key={i} className={e.sign === "+" ? "g-added" : "g-removed"}>
                          <span className="mark">{e.sign}</span> <span className="mono">{e.source} —{e.type}→ {e.target}</span>
                          {e.unresolved && <span className="muted"> (unresolved)</span>}
                        </li>
                      ))}
                      {deps.length === 0 && <li className="muted">No dependency of this file changed.</li>}
                    </ul>
                  </div>
                </>
              ) : (
                <div className="pane-body"><Empty>{all.length ? "Select a change on the left." : "No symbol changed between these revisions."}</Empty></div>
              )}
            </section>
          </div>
        </>
      )}
    </div>
  );
}
