import { useQuery } from "@tanstack/react-query";
import { api, short } from "../api";
import { SideBySide } from "./CodeView";
import { ErrorBox, Loading } from "./common";

/**
 * Every line of one file at two revisions, side by side. Either side may be missing
 * (added or deleted file); `base` may be null for a root commit.
 */
export function FileDiff({
  repo,
  base,
  head,
  oldPath,
  newPath,
  baseTag = "A",
  headTag = "B",
}: {
  repo: number;
  base: string | null;
  head: string;
  oldPath: string | null;
  newPath: string | null;
  baseTag?: string;
  headTag?: string;
}) {
  const diff = useQuery({
    queryKey: ["file-diff", repo, base, head, oldPath, newPath],
    queryFn: () => api.fileDiff(repo, base, head, oldPath, newPath),
  });
  if (diff.isLoading) return <Loading what="Loading file" />;
  if (diff.error) return <ErrorBox error={diff.error} />;
  const d = diff.data!;
  if (d.a?.binary || d.b?.binary) return <div className="muted small">Binary file; no line diff is shown.</div>;
  const side = (tag: string, s: typeof d.a, rev: string | null) =>
    s ? (
      <span>
        {tag} {s.permalink ? <a href={s.permalink} target="_blank" rel="noreferrer noopener">{s.path}</a> : s.path} @ {short(rev)}
        {s.truncated && " (truncated)"}
      </span>
    ) : (
      <span>{tag} (not present)</span>
    );
  return (
    <div className="file-diff">
      <div className="diff-caption mono small">
        {side(baseTag, d.a, d.base)}
        {side(headTag, d.b, d.head)}
      </div>
      <SideBySide a={d.a?.content ?? ""} b={d.b?.content ?? ""} language={(d.b ?? d.a)?.language} />
    </div>
  );
}
