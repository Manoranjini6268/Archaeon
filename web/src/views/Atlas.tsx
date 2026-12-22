import { useCallback, useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, short } from "../api";
import { useApp } from "../state";
import { DagLanes } from "../components/DagLanes";
import { FileDiff } from "../components/FileDiff";
import { Badge, Empty, ErrorBox, Loading, Sha, useListKeys, when } from "../components/common";

const PAGE = 200;
const HOTSPOT_FILES = 200; // the most the hotspots endpoint returns

interface TreeNode {
  name: string;
  path: string;
  dir: boolean;
  commits: number;
  children: TreeNode[];
}

/**
 * Folds file paths into a directory tree. Files carry the number of commits that
 * touched them; a folder carries its busiest file's count, since per-file counts
 * cannot be added up without counting shared commits twice.
 */
function buildTree(paths: string[], counts: Map<string, number>): TreeNode {
  const root: TreeNode = { name: "", path: "", dir: true, commits: 0, children: [] };
  for (const p of paths) {
    const parts = p.split("/");
    let node = root;
    const n = counts.get(p) ?? 0;
    root.commits = Math.max(root.commits, n);
    parts.forEach((part, i) => {
      const path = parts.slice(0, i + 1).join("/");
      const dir = i < parts.length - 1;
      let child = node.children.find((c) => c.name === part && c.dir === dir);
      if (!child) {
        child = { name: part, path, dir, commits: 0, children: [] };
        node.children.push(child);
      }
      child.commits = Math.max(child.commits, n);
      node = child;
    });
  }
  const sort = (n: TreeNode) => {
    n.children.sort((a, b) => Number(b.dir) - Number(a.dir) || b.commits - a.commits || a.name.localeCompare(b.name));
    n.children.forEach(sort);
  };
  sort(root);
  return root;
}

function FileTree({ root, max, filter, onFilter }: { root: TreeNode; max: number; filter: string; onFilter: (path: string) => void }) {
  const [open, setOpen] = useState<Set<string>>(() => new Set());
  // Open the folders leading to a newly applied filter once; the toggle decides after that.
  useEffect(() => {
    if (!filter) return;
    const parts = filter.split("/");
    setOpen((s) => {
      const next = new Set(s);
      for (let i = 1; i < parts.length; i++) next.add(parts.slice(0, i).join("/"));
      return next;
    });
  }, [filter]);
  const toggle = (path: string) =>
    setOpen((s) => {
      const next = new Set(s);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  const rows: { node: TreeNode; depth: number }[] = [];
  const walk = (n: TreeNode, depth: number) => {
    for (const c of n.children) {
      rows.push({ node: c, depth });
      if (c.dir && open.has(c.path)) walk(c, depth + 1);
    }
  };
  walk(root, 0);
  return (
    <ul className="ftree" role="tree" aria-label="Files">
      {rows.map(({ node, depth }) => {
        const expanded = node.dir && open.has(node.path);
        return (
          <li key={(node.dir ? "d:" : "f:") + node.path} role="treeitem" aria-expanded={node.dir ? expanded : undefined} aria-selected={filter === node.path}>
            <div className={`frow${filter === node.path ? " selected" : ""}`} style={{ paddingLeft: 8 + depth * 12 }}>
              {node.dir ? (
                <button className="twist" aria-label={expanded ? `Collapse ${node.name}` : `Expand ${node.name}`} onClick={() => toggle(node.path)}>
                  {expanded ? "▾" : "▸"}
                </button>
              ) : (
                <span className="twist" aria-hidden="true" />
              )}
              <button className="fname" title={`Show commits touching ${node.path}`} onClick={() => onFilter(filter === node.path ? "" : node.path)}>
                {node.name}
                {node.dir ? "/" : ""}
              </button>
              <span className="fcount" title={node.dir ? "Commits touching the busiest file below" : "Commits touching this file"}>{node.commits || ""}</span>
            </div>
            {/* hotspot bar aligned under the path: commits touching it, relative to the busiest file */}
            {node.commits > 0 && (
              <div className="hot" style={{ marginLeft: 22 + depth * 12 }}>
                <span style={{ width: `${Math.min(100, (node.commits / max) * 100)}%` }} />
              </div>
            )}
          </li>
        );
      })}
      {rows.length === 0 && <li className="muted small" style={{ padding: 12 }}>No files at this revision.</li>}
    </ul>
  );
}

function CommitPanel({ repo, sha }: { repo: number; sha: string }) {
  const app = useApp();
  const q = useQuery({ queryKey: ["commit", repo, sha], queryFn: () => api.commit(repo, sha) });
  const [openFile, setOpenFile] = useState<number | null>(null);
  useEffect(() => setOpenFile(null), [sha]);
  if (q.isLoading) return <Loading />;
  if (q.error) return <ErrorBox error={q.error} />;
  const c = q.data!;
  const [subject, ...rest] = c.message.split("\n");
  const body = rest.join("\n").trim();
  return (
    <div className="inspector-body">
      <div className="mono muted small">
        <Sha sha={c.sha} link={c.permalink} /> · {when(c.authored_at)}
      </div>
      <h3 className="commit-subject">{subject}</h3>
      <div className="small muted">{c.author_name}</div>
      {body && <pre className="commit-body small">{body}</pre>}
      <dl className="facts small">
        <dt>Parents</dt>
        <dd>
          {c.parents.length ? (
            c.parents.map((p) => (
              <button key={p} className="link mono" style={{ marginRight: 8 }} onClick={() => app.navigate({ rev: p })}>
                {short(p)}
              </button>
            ))
          ) : (
            <span className="muted">none (root)</span>
          )}
          {c.is_boundary && <Badge kind="ambiguous">history boundary</Badge>}
        </dd>
      </dl>
      <div className="row">
        <button onClick={() => app.navigate({ rev: c.sha, view: "symbols" })}>Browse symbols here</button>
        {c.parents[0] && <button onClick={() => app.navigate({ base: c.parents[0], head: c.sha, view: "compare" })}>Compare with parent</button>}
      </div>
      <h3 className="rule">Files ({c.changes.length})</h3>
      <ul className="list small flat">
        {c.changes.map((f, i) => (
          <li key={i} className="file-change">
            <button className="link file-toggle" aria-expanded={openFile === i} onClick={() => setOpenFile(openFile === i ? null : i)} title={openFile === i ? "Hide the diff" : "Show every changed line"}>
              <Badge kind={f.status === "A" ? "added" : f.status === "D" ? "removed" : f.status.startsWith("R") ? "moved" : "modified"}>{f.status}</Badge>{" "}
              <span className="mono">{f.old_path && f.old_path !== f.new_path ? `${f.old_path} → ${f.new_path}` : f.new_path ?? f.old_path}</span>
              {c.parents.length > 1 && f.parent_sha && <span className="muted"> vs {short(f.parent_sha)}</span>}
            </button>
            {openFile === i && (
              <FileDiff repo={repo} base={f.parent_sha} head={c.sha} oldPath={f.old_path} newPath={f.new_path} baseTag="Parent" headTag="Commit" />
            )}
          </li>
        ))}
      </ul>
      <h3 className="rule">Symbol lineage ({c.symbol_changes.length})</h3>
      {c.symbol_changes.length === 0 ? (
        <div className="muted small">No symbol-level changes recorded.</div>
      ) : (
        <ul className="list small flat">
          {c.symbol_changes.map((s, i) => (
            <li key={i} className="clickable" onClick={() => app.navigate({ symbol: s.to_version, view: "symbols", rev: c.sha })}>
              <Badge kind={s.kind === "moved" || s.kind === "renamed" ? s.kind : "kind"}>{s.kind}</Badge> <Badge kind={s.confidence}>{s.confidence}</Badge>
              {s.ambiguous ? <> <Badge kind="ambiguous">ambiguous</Badge></> : null}{" "}
              <span className="mono">{s.from_name === s.to_name ? s.to_name : `${s.from_name} → ${s.to_name}`}</span>
            </li>
          ))}
        </ul>
      )}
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
  // Follow revision changes made elsewhere, such as a click on the strata ruler.
  useEffect(() => {
    if (app.rev) setSelected(app.rev);
  }, [app.rev]);
  const commits = useQuery({
    queryKey: ["commits", repo, appliedPath, app.rev, pages],
    queryFn: () => api.commits(repo!, { limit: PAGE * pages, path: appliedPath || undefined, revision: app.rev ?? undefined }),
    enabled: repo !== null,
  });
  const tree = useQuery({ queryKey: ["tree", repo, app.rev], queryFn: () => api.tree(repo!, app.rev ?? undefined), enabled: repo !== null });
  const hotspots = useQuery({ queryKey: ["hotspots", repo], queryFn: () => api.hotspots(repo!, undefined, HOTSPOT_FILES), enabled: repo !== null });
  const list = commits.data?.commits;
  const index = list?.findIndex((c) => c.sha === selected) ?? -1;
  const select = useCallback((i: number) => list && setSelected(list[i].sha), [list]);
  useListKeys(list, Math.max(0, index), select);

  const counts = useMemo(() => new Map((hotspots.data ?? []).map((h) => [h.path, h.commits])), [hotspots.data]);
  const root = useMemo(() => buildTree((tree.data?.files ?? []).map((f) => f.path), counts), [tree.data, counts]);
  const maxHot = Math.max(1, ...(hotspots.data?.map((h) => h.commits) ?? [1]));
  const applyFilter = (p: string) => {
    setPath(p);
    setAppliedPath(p);
    setPages(1);
  };

  if (repo === null) return <Empty>Select or import a repository first.</Empty>;

  return (
    <div className="ws atlas-ws">
      <aside className="pane" aria-label="Files and path filter">
        <div className="pane-head">
          <h2>Files</h2>
          {appliedPath && <button className="link small" onClick={() => applyFilter("")}>Clear filter</button>}
        </div>
        <form
          className="pane-tools"
          onSubmit={(e) => {
            e.preventDefault();
            applyFilter(path.trim());
          }}
        >
          <input data-search placeholder="Path prefix, e.g. src/auth" value={path} onChange={(e) => setPath(e.target.value)} aria-label="Path filter" />
        </form>
        <div className="pane-body">
          {tree.isLoading ? <Loading /> : tree.error ? <ErrorBox error={tree.error} /> : <FileTree root={root} max={maxHot} filter={appliedPath} onFilter={applyFilter} />}
        </div>
        <div className="pane-foot small muted">Bars: commits per file (busiest {HOTSPOT_FILES}); folders show their busiest file</div>
      </aside>
      <section className="pane" aria-label="Commit history">
        <div className="pane-head">
          <h2>History{appliedPath ? <span className="mono muted"> · {appliedPath}</span> : null}</h2>
          <span className="muted small mono">{commits.data ? `${commits.data.commits.length} of ${commits.data.total}` : ""}</span>
        </div>
        <div className="pane-body">
          {commits.isLoading && <Loading />}
          <ErrorBox error={commits.error} />
          {list && list.length === 0 && <Empty>No indexed commits touch this path.</Empty>}
          {list && list.length > 0 && <DagLanes commits={list} selected={selected} onSelect={setSelected} />}
          {commits.data && commits.data.commits.length < commits.data.total && (
            <div style={{ padding: 10 }}>
              <button onClick={() => setPages((p) => p + 1)}>Load {Math.min(PAGE, commits.data.total - commits.data.commits.length)} more</button>
            </div>
          )}
        </div>
        <div className="pane-foot small muted">
          <kbd>j</kbd> <kbd>k</kbd> move between commits
        </div>
      </section>
      <aside className="pane inspector" aria-label="Selected commit">
        <div className="pane-head">
          <h2>Commit</h2>
        </div>
        <div className="pane-body">{selected ? <CommitPanel repo={repo} sha={selected} /> : <div className="muted small inspector-body">Select a commit to see its message, files and symbol changes.</div>}</div>
      </aside>
    </div>
  );
}
