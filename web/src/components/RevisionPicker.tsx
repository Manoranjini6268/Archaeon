import { useQuery } from "@tanstack/react-query";
import { api, short } from "../api";

/**
 * Picks HEAD, an indexed ref or a recent commit as the time-travel revision. With
 * `includeUnindexed`, branches that are not indexed yet are offered too (by full ref
 * name), so the caller can offer to index them.
 */
export function RevisionPicker({
  repo,
  value,
  onChange,
  label = "Revision",
  includeUnindexed = false,
}: {
  repo: number;
  value: string | null;
  onChange: (rev: string | null) => void;
  label?: string;
  includeUnindexed?: boolean;
}) {
  const overview = useQuery({ queryKey: ["overview", repo], queryFn: () => api.overview(repo) });
  const commits = useQuery({ queryKey: ["commits", repo, "picker"], queryFn: () => api.commits(repo, { limit: 60 }) });
  const branches = useQuery({ queryKey: ["branches", repo], queryFn: () => api.branches(repo), enabled: includeUnindexed });
  const refs = overview.data?.refs.filter((r) => r.indexed) ?? [];
  // A branch that only moved on since its last index run is already listed under Refs.
  const indexedNames = new Set(refs.map((r) => r.name));
  const unindexed = includeUnindexed ? (branches.data?.branches ?? []).filter((b) => !b.indexed && !indexedNames.has(b.ref)) : [];
  const known = new Set<string>([...refs.map((r) => r.sha), ...unindexed.map((b) => b.ref), ...(commits.data?.commits.map((c) => c.sha) ?? [])]);
  return (
    <select aria-label={label} value={value ?? ""} onChange={(e) => onChange(e.target.value || null)} style={{ maxWidth: 320 }}>
      <option value="">HEAD{overview.data?.head ? ` (${short(overview.data.head)})` : ""}</option>
      {value && !known.has(value) && <option value={value}>{value.startsWith("refs/") ? value.replace(/^refs\/(heads|remotes)\//, "") : short(value)}</option>}
      {refs.length > 0 && (
        <optgroup label="Refs">
          {refs.map((r) => (
            <option key={r.name} value={r.sha}>
              {r.name.replace(/^refs\/(heads|tags|remotes)\//, "")} ({short(r.sha)})
            </option>
          ))}
        </optgroup>
      )}
      {unindexed.length > 0 && (
        <optgroup label="Not indexed yet">
          {unindexed.map((b) => (
            <option key={b.ref} value={b.ref}>
              {b.name} (not indexed)
            </option>
          ))}
        </optgroup>
      )}
      {commits.data && (
        <optgroup label="Recent commits">
          {commits.data.commits.map((c) => (
            <option key={c.sha} value={c.sha}>
              {short(c.sha)} {c.subject.slice(0, 60)}
            </option>
          ))}
        </optgroup>
      )}
    </select>
  );
}
