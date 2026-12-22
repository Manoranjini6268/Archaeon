import { useEffect } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import { Badge } from "./common";

/** Finished jobs store their statistics as JSON in the message column. */
export function jobSummary(message: string | null): string {
  if (!message || !message.startsWith("{")) return message ?? "";
  try {
    const s = JSON.parse(message);
    return `${s.commits_indexed} new commits, ${s.blobs_parsed} files parsed, ${s.symbol_versions} symbol versions, ${s.lineage_edges} lineage links${s.rebuild ? " (rebuild)" : ""}`;
  } catch {
    return message;
  }
}

export function JobProgress({ jobId }: { jobId: number }) {
  const qc = useQueryClient();
  const job = useQuery({
    queryKey: ["job", jobId],
    queryFn: () => api.job(jobId),
    refetchInterval: (q) => (q.state.data && ["done", "failed", "cancelled"].includes(q.state.data.status) ? false : 1000),
  });
  const cancel = useMutation({ mutationFn: () => api.cancelJob(jobId) });
  const status = job.data?.status;
  useEffect(() => {
    if (status === "done" || status === "failed" || status === "cancelled") qc.invalidateQueries();
  }, [status, qc]);
  if (!job.data) return null;
  const j = job.data;
  const pct = j.total ? Math.round((j.done / j.total) * 100) : 0;
  return (
    <div className="job-live">
      <div className="row">
        <strong>Index job #{j.id}</strong>
        <Badge kind={j.status}>{j.status}</Badge>
        <span className="muted small">{jobSummary(j.message)}</span>
        <span style={{ flex: 1 }} />
        {(j.status === "running" || j.status === "queued") && (
          <button onClick={() => cancel.mutate()} disabled={cancel.isPending}>Cancel</button>
        )}
      </div>
      <div className="progress" style={{ marginTop: 8 }} role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
        <div style={{ width: `${j.status === "done" ? 100 : pct}%` }} />
      </div>
      <div className="small muted">
        {j.status === "done" && !j.total
          ? "Already up to date"
          : j.message?.startsWith("download")
            ? `${pct}% downloaded`
            : `${j.done} / ${j.total || "?"} commits`}
      </div>
    </div>
  );
}
