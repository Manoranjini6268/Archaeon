import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import { Badge, ErrorBox, Loading } from "./common";

const HEAD = ["HEAD"];

/**
 * Chooses which history an index job walks: the checked-out branch, or a set of
 * local and remote branches. `value` holds revisions (full ref names for branches).
 */
export function BranchPicker({ repo, value, onChange }: { repo: number; value: string[]; onChange: (next: string[]) => void }) {
  const branches = useQuery({ queryKey: ["branches", repo], queryFn: () => api.branches(repo) });
  const [filter, setFilter] = useState("");
  const [showRemote, setShowRemote] = useState(false);
  const headOnly = value.length === 1 && value[0] === "HEAD";

  const list = branches.data?.branches ?? [];
  const known = useMemo(() => new Set(list.map((b) => b.ref)), [list]);
  // Saved revisions that are not branches any more (deleted branch, or an expression from the CLI).
  const others = value.filter((r) => r !== "HEAD" && !known.has(r));
  const hasRemote = list.some((b) => b.kind === "remote");
  const visible = list.filter(
    (b) =>
      (showRemote || b.kind === "branch" || value.includes(b.ref)) &&
      b.name.toLowerCase().includes(filter.trim().toLowerCase()),
  );
  const selected = new Set(value);

  const toggle = (ref: string, on: boolean) => {
    const base = headOnly ? [] : value;
    const next = on ? [...base.filter((r) => r !== ref), ref] : base.filter((r) => r !== ref);
    onChange(next);
  };
  const choose = () => {
    const current = list.find((b) => b.current);
    onChange(current ? [current.ref] : []);
  };

  return (
    <fieldset className="branch-picker">
      <legend>Branches to index</legend>
      <label className="check">
        <input type="radio" name="branch-mode" checked={headOnly} onChange={() => onChange(HEAD)} />
        {branches.data?.remote ? "Default branch only" : "Checked-out branch only"}
        {branches.data?.head && <span className="muted small mono">({branches.data.head.replace(/^refs\/heads\//, "")})</span>}
      </label>
      <label className="check">
        <input type="radio" name="branch-mode" checked={!headOnly} onChange={() => headOnly && choose()} />
        Choose branches
      </label>

      {branches.data?.remote && (
        <div className="small muted">Branches are listed from the remote. Chosen branches that are not downloaded yet are fetched before indexing.</div>
      )}
      {branches.data?.warning && <div className="notice small">{branches.data.warning}</div>}
      {!headOnly && (
        <div className="branch-list">
          {branches.isLoading && <Loading />}
          <ErrorBox error={branches.error} />
          {branches.data && (
            <>
              <div className="row">
                <input
                  aria-label="Filter branches"
                  placeholder="Filter branches"
                  value={filter}
                  onChange={(e) => setFilter(e.target.value)}
                  style={{ flex: 1, minWidth: 160 }}
                />
                <button type="button" onClick={() => onChange(list.filter((b) => b.kind === "branch").map((b) => b.ref))}>{branches.data?.remote ? "All" : "All local"}</button>
                <button type="button" onClick={() => onChange([])}>None</button>
                {hasRemote && (
                  <label className="check small">
                    <input type="checkbox" checked={showRemote} onChange={(e) => setShowRemote(e.target.checked)} /> Show remote branches
                  </label>
                )}
              </div>
              <ul className="branch-items" role="listbox" aria-multiselectable aria-label="Branches">
                {visible.map((b) => (
                  <li key={b.ref}>
                    <label className="check">
                      <input type="checkbox" checked={selected.has(b.ref)} onChange={(e) => toggle(b.ref, e.target.checked)} />
                      <span className="mono">{b.name}</span>
                      <span className="muted small mono">{b.sha.slice(0, 10)}</span>
                      {b.current && <Badge kind="kind">{branches.data?.remote ? "default" : "checked out"}</Badge>}
                      {b.kind === "remote" && <Badge>remote</Badge>}
                      {b.indexed ? <Badge kind="done">indexed</Badge> : <Badge kind="medium">new commits</Badge>}
                    </label>
                  </li>
                ))}
                {visible.length === 0 && <li className="muted small">No branches match.</li>}
              </ul>
              {others.length > 0 && (
                <div className="row small">
                  <span className="muted">Also saved:</span>
                  {others.map((r) => (
                    <span key={r} className="badge medium">
                      <span className="mono">{r}</span>{" "}
                      <button type="button" className="link" aria-label={`Remove ${r}`} onClick={() => toggle(r, false)}>×</button>
                    </span>
                  ))}
                  <span className="muted">(not a current branch; indexing fails until removed)</span>
                </div>
              )}
              <div className="small muted">
                {value.length === 0
                  ? "Select at least one branch."
                  : `${value.length} selected. History reachable from any of them is indexed; commits shared between branches are indexed once.`}
              </div>
            </>
          )}
        </div>
      )}
    </fieldset>
  );
}
