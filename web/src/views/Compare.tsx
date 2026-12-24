import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api, short, type Commit, type CompareMode, type CompareResult, type ReviewChecklist, type Symbol as Sym } from "../api";
import { SUMMARIZE_FLAG, useApp } from "../state";
import { RevisionPicker } from "../components/RevisionPicker";
import { SideBySide } from "../components/CodeView";
import { FileDiff } from "../components/FileDiff";
import { JobProgress } from "../components/JobProgress";
import { Badge, download, Empty, ErrorBox, Loading, Sha, when } from "../components/common";

type Group = "modified" | "moved" | "added" | "removed";
type Filter = "all" | Group | "files" | "commits" | "review";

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

const refName = (ref: string) => ref.replace(/^refs\/(heads|remotes)\//, "");

function reviewItems(r: ReviewChecklist): { key: string; text: string; hint?: string }[] {
  return [
    ...r.removed_public.map((s) => ({ key: `rm:${s.qualified_name}`, text: `Public ${s.kind} removed: ${s.qualified_name}`, hint: s.path })),
    ...r.moved_public.map((m) => ({ key: `mv:${m.from}`, text: `Public symbol ${m.status.replace(/_/g, " ")}: ${m.from} → ${m.to}` })),
    ...r.signature_changes.map((c) => ({ key: `sig:${c.qualified_name}`, text: `Signature changed: ${c.qualified_name}`, hint: `${c.before}  →  ${c.after}` })),
    ...r.new_imports.map((e) => ({ key: `imp:${e.source}:${e.target}`, text: `New import of ${e.external ? "external package" : "module"} ${e.target}`, hint: `from ${e.source}` })),
    ...r.hot_files.map((h) => ({ key: `hot:${h.path}`, text: `Hotspot: ${h.path}`, hint: `changed in ${h.commits} of the compared commits` })),
  ];
}

/**
 * Offers to add branches that are not indexed yet to the index settings and index them, or,
 * with `stale`, to index the commits a branch gained since its last index run.
 */
function IndexBranches({ repo, refs, stale = false }: { repo: number; refs: string[]; stale?: boolean }) {
  const overview = useQuery({ queryKey: ["overview", repo], queryFn: () => api.overview(repo) });
  const run = useMutation({
    mutationFn: async () => {
      const r = overview.data!.repository;
      const saved = r.settings.revisions ?? ["HEAD"];
      // "HEAD" alone means the checked-out branch: keep it, by name, alongside the new ones.
      const current = saved.length === 1 && saved[0] === "HEAD" ? [r.head_ref ?? "HEAD"] : saved;
      const revisions = [...new Set([...current, ...refs])];
      await api.updateSettings(repo, { revisions });
      return api.index(repo);
    },
  });
  const names = refs.map(refName).join(" and ");
  return (
    <div className={stale ? "compare-stale" : "ws-note"}>
      <div className="notice index-branches">
        {stale ? (
          <p>
            <strong>{names}</strong> {refs.length > 1 ? "have" : "has"} moved on since the last index run. This comparison uses the last indexed commit.
          </p>
        ) : (
          <p>
            <strong>{names}</strong> {refs.length > 1 ? "are" : "is"} not indexed yet, so {refs.length > 1 ? "they" : "it"} can't be compared.
            Indexing adds {refs.length > 1 ? "them" : "it"} to this repository's index settings, so later index runs keep {refs.length > 1 ? "them" : "it"} up to date.
          </p>
        )}
        {!run.data && (
          <button className="primary" onClick={() => run.mutate()} disabled={run.isPending || !overview.data}>
            {run.isPending ? "Starting…" : `${stale ? "Update" : "Index"} ${names}`}
          </button>
        )}
        <ErrorBox error={run.error} />
        {run.data && <JobProgress jobId={run.data.job_id} />}
      </div>
    </div>
  );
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
function SymbolDiff({ repo, item, baseTag }: { repo: number; item: Item; baseTag: string }) {
  const a = useQuery({ queryKey: ["symbol", repo, item.base?.version_id], queryFn: () => api.symbol(repo, item.base!.version_id), enabled: !!item.base });
  const b = useQuery({ queryKey: ["symbol", repo, item.head?.version_id], queryFn: () => api.symbol(repo, item.head!.version_id), enabled: !!item.head });
  if (a.isLoading || b.isLoading) return <Loading />;
  if (a.error || b.error) return <ErrorBox error={a.error || b.error} />;
  return (
    <>
      <div className="diff-caption mono small">
        <span>{item.base ? `${baseTag}  ${item.base.path}:${item.base.span.start_line}` : `${baseTag}  (not present)`}</span>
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
  const [selectedFile, setSelectedFile] = useState<number | null>(null);
  // Branch changes only (A...B, from the merge base) unless the link asks for a direct diff.
  const mode: CompareMode = app.mode === "direct" ? "direct" : "merge_base";
  const setMode = (m: CompareMode) => app.navigate({ mode: m === "direct" ? "direct" : null });
  const overview = useQuery({ queryKey: ["overview", repo], queryFn: () => api.overview(repo!), enabled: repo !== null });
  const branches = useQuery({ queryKey: ["branches", repo], queryFn: () => api.branches(repo!), enabled: repo !== null });
  const unindexed = new Set((branches.data?.branches ?? []).filter((b) => !b.indexed).map((b) => b.ref));
  const indexedRefs = new Set((overview.data?.refs ?? []).filter((r) => r.indexed).map((r) => r.name));
  // A branch whose tip is not indexed is either new to the index (nothing to compare yet) or
  // has moved on since its last index run, and then still compares at its indexed commit.
  const notCurrent = [app.base, app.head].filter((v): v is string => !!v && !!overview.data && unindexed.has(v));
  const missing = notCurrent.filter((v) => !indexedRefs.has(v));
  const stale = notCurrent.filter((v) => indexedRefs.has(v));
  const ready = repo !== null && !!app.base && !!app.head && missing.length === 0;
  const cmp = useQuery({
    queryKey: ["compare", repo, app.base, app.head, applied, mode],
    queryFn: () => api.compare(repo!, app.base!, app.head!, applied || undefined, mode),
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
    setSelectedFile(r?.file_changes.length ? 0 : null);
  }, [all, r]);

  // Picking B alone compares it with the default branch: fill A in with it.
  const defaultRef = overview.data?.repository.head_ref ?? null;
  const defaultSha = overview.data?.head ?? null;
  useEffect(() => {
    if (!app.head || app.base || !defaultSha) return;
    if (app.head === defaultSha || app.head === defaultRef) return;
    app.navigate({ base: defaultRef ?? defaultSha });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [app.head, app.base, defaultRef, defaultSha]);

  if (repo === null) return <Empty>Select or import a repository first.</Empty>;

  const exportAs = async (format: "json" | "markdown") => {
    const body = await api.exportDossier({ repository_id: repo, kind: "compare", format, base: app.base, head: app.head, path: applied || null, mode });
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
    <div className={`ws compare-ws${stale.length > 0 ? " has-stale" : ""}`}>
      <header className="compare-head">
        <RevHead
          tag="A"
          c={r?.base}
          picker={
            <div className="row">
              <RevisionPicker repo={repo} value={app.base} onChange={(base) => app.navigate({ base })} label="Base revision (A)" includeUnindexed />
              {defaultSha && app.base !== defaultRef && app.base !== defaultSha && (
                <button className="link small" onClick={() => app.navigate({ base: defaultRef ?? defaultSha })} title="Compare B with the default branch">
                  use {defaultRef ? refName(defaultRef) : "HEAD"}
                </button>
              )}
            </div>
          }
        />
        <button className="swap" onClick={() => app.navigate({ base: app.head, head: app.base })} disabled={!ready} title="Swap A and B" aria-label="Swap A and B">⇄</button>
        <RevHead tag="B" c={r?.head} picker={<RevisionPicker repo={repo} value={app.head} onChange={(head) => app.navigate({ head })} label="Head revision (B)" includeUnindexed />} />
        <div className="compare-tools">
          <div className="row mode-toggle" role="radiogroup" aria-label="Compare mode">
            <label className="check" title="Only what B changed since it split from A, like a branch-compare page (A...B)">
              <input type="radio" name="compare-mode" checked={mode === "merge_base"} onChange={() => setMode("merge_base")} />
              Changes on B only
            </label>
            <label className="check" title="Everything that differs between A and B as they are now (A..B)">
              <input type="radio" name="compare-mode" checked={mode === "direct"} onChange={() => setMode("direct")} />
              Direct A ↔ B
            </label>
          </div>
          <form className="row" onSubmit={(e) => { e.preventDefault(); setApplied(path.trim()); }}>
            <input data-search placeholder="Limit to path prefix" value={path} onChange={(e) => setPath(e.target.value)} aria-label="Path scope" />
            <button>Apply</button>
          </form>
          {r && (
            <div className="row">
              <button onClick={() => exportAs("markdown")}>Export Markdown</button>
              <button onClick={() => exportAs("json")}>Export JSON</button>
              <button
                onClick={() => {
                  try {
                    sessionStorage.setItem(SUMMARIZE_FLAG, "1");
                  } catch {
                    /* the desk still opens; the user can press Summarize */
                  }
                  app.navigate({ view: "evidence" });
                }} title="Write up what B changes, with citations and a pull-request description">Summarize B</button>
            </div>
          )}
        </div>
      </header>

      {!app.base || !app.head ? (
        <div className="ws-note"><Empty>Pick a branch or revision for B; A fills in with the default branch. You can also click a tick on the ruler for B and shift-click one for A.</Empty></div>
      ) : missing.length > 0 ? (
        <IndexBranches repo={repo} refs={missing} />
      ) : cmp.isLoading ? (
        <div className="ws-note"><Loading what="Comparing" /></div>
      ) : cmp.error ? (
        <div className="ws-note"><ErrorBox error={cmp.error} /></div>
      ) : r && (
        <>
          {stale.length > 0 && <IndexBranches repo={repo} refs={stale} stale />}
          <div className="compare-summary mono small">
            <span>{r.relation.replace(/_/g, " ")}</span>
            <span title="Commits on B that are not on A">{r.ahead} ahead</span>
            <span title="Commits on A that are not on B">{r.behind} behind</span>
            {r.merge_base ? (
              <span title={r.diff_base.subject}>since merge base <Sha sha={r.diff_base.sha} link={r.diff_base.permalink} /></span>
            ) : (
              <span>{r.commits_between} commits between</span>
            )}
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
                {(["all", "modified", "moved", "added", "removed", "files", "commits", "review"] as Filter[]).map((f) => (
                  <button key={f} role="tab" aria-selected={filter === f} className={`chip${filter === f ? " on" : ""}`} onClick={() => setFilter(f)}>
                    {f === "all" ? `All ${all.length}` : f === "files" ? `Files ${r.file_changes.length}` : f === "commits" ? `Commits ${r.commits_between}` : f === "review" ? `Review ${reviewItems(r.review).length}` : `${MARK[f]} ${counts[f]}`}
                    <span className="sr-only">{f === "all" || f === "files" || f === "commits" || f === "review" ? "" : ` ${f}`}</span>
                  </button>
                ))}
              </div>
              {filter !== "files" && filter !== "commits" && filter !== "review" && (
                <div className="pane-tools">
                  <input placeholder="Filter symbols" value={needle} onChange={(e) => setNeedle(e.target.value)} aria-label="Filter symbols" />
                </div>
              )}
              <div className="pane-body">
                {filter === "review" ? (
                  <ul className="commit-list small" aria-label="Review checklist">
                    {reviewItems(r.review).map((i) => (
                      <li key={i.key}>
                        <div>{i.text}</div>
                        {i.hint && <div className="muted mono">{i.hint}</div>}
                      </li>
                    ))}
                    {reviewItems(r.review).length === 0 && <li className="muted">No removed or moved public API, changed signatures, new imports or hotspots.</li>}
                  </ul>
                ) : filter === "commits" ? (
                  <ul className="commit-list small" aria-label="Commits">
                    {r.commits.map((c) => (
                      <li key={c.sha}>
                        <button className="link" onClick={() => app.navigate({ view: "atlas", rev: c.sha })} title="Open this commit in the history atlas">
                          <span className="mono">{short(c.sha)}</span> <span className="subject">{c.subject}</span>
                        </button>
                        <div className="muted">{c.author_name} · {when(c.authored_at)}</div>
                      </li>
                    ))}
                    {r.commits_truncated && <li className="muted">Only the newest {r.commits.length} are listed.</li>}
                    {r.commits.length === 0 && <li className="muted">{r.mode === "merge_base" ? "B has no commits that A does not have." : "No commits between these revisions."}</li>}
                  </ul>
                ) : filter === "files" ? (
                  <ul className="changes small" role="listbox" aria-label="Changed files">
                    {r.file_changes.map((f, i) => {
                      const g: Group = f.status === "A" || f.status === "added" ? "added" : f.status === "D" || f.status === "removed" ? "removed" : f.old_path && f.new_path && f.old_path !== f.new_path ? "moved" : "modified";
                      return (
                        <li key={i} role="option" aria-selected={selectedFile === i} className={`g-${g} clickable${selectedFile === i ? " selected" : ""}`} onClick={() => setSelectedFile(i)}>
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
            <section className="pane" aria-label={filter === "files" ? "Selected file" : "Selected symbol"}>
              {filter === "files" ? (
                selectedFile !== null && r.file_changes[selectedFile] ? (
                  <div className="pane-body">
                    <FileDiff
                      repo={repo}
                      base={r.diff_base.sha}
                      head={r.head.sha}
                      oldPath={r.file_changes[selectedFile].old_path}
                      newPath={r.file_changes[selectedFile].new_path}
                      baseTag={r.merge_base ? "Merge base" : "A"}
                    />
                  </div>
                ) : (
                  <div className="pane-body"><Empty>{r.file_changes.length ? "Select a file on the left." : "No file changed."}</Empty></div>
                )
              ) : current ? (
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
                        app.navigate({ view: "symbols", symbol: s.version_id, rev: current.head ? r.head.sha : r.diff_base.sha });
                      }}
                    >
                      Open in explorer
                    </button>
                    <button
                      className="link small"
                      onClick={() => {
                        const s = current.head ?? current.base!;
                        const i = r.file_changes.findIndex((f) => f.new_path === s.path || f.old_path === s.path);
                        setFilter("files");
                        setSelectedFile(i >= 0 ? i : null);
                      }}
                    >
                      Whole file
                    </button>
                  </div>
                  <div className="pane-body">
                    <SymbolDiff repo={repo} item={current} baseTag={r.merge_base ? "Merge base" : "A"} />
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
