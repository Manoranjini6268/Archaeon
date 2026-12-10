import { useQuery } from "@tanstack/react-query";
import { api, short } from "../api";

/** Picks HEAD, an indexed ref or a recent commit as the time-travel revision. */
export function RevisionPicker({ repo, value, onChange, label = "Revision" }: { repo: number; value: string | null; onChange: (rev: string | null) => void; label?: string }) {
  const overview = useQuery({ queryKey: ["overview", repo], queryFn: () => api.overview(repo) });
  const commits = useQuery({ queryKey: ["commits", repo, "picker"], queryFn: () => api.commits(repo, { limit: 60 }) });
  const refs = overview.data?.refs.filter((r) => r.indexed) ?? [];
  const known = new Set<string>([...refs.map((r) => r.sha), ...(commits.data?.commits.map((c) => c.sha) ?? [])]);
  return (
    <select aria-label={label} value={value ?? ""} onChange={(e) => onChange(e.target.value || null)} style={{ maxWidth: 320 }}>
      <option value="">HEAD{overview.data?.head ? ` (${short(overview.data.head)})` : ""}</option>
      {value && !known.has(value) && <option value={value}>{short(value)}</option>}
      {refs.length > 0 && (
        <optgroup label="Refs">
          {refs.map((r) => (
            <option key={r.name} value={r.sha}>
              {r.name.replace(/^refs\/(heads|tags|remotes)\//, "")} ({short(r.sha)})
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
