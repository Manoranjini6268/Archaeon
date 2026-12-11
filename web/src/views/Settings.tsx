import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, isAutoJob, type RepoSettings } from "../api";
import { useApp } from "../state";
import { Badge, Empty, ErrorBox, Loading, when } from "../components/common";
import { BranchPicker } from "../components/BranchPicker";

const LANGS = ["python", "typescript", "tsx", "javascript"];
const DEFAULT_AUTO_MINUTES = 30;
const MIN_AUTO_MINUTES = 5;

/** Finished jobs store their statistics as JSON in the message column. */
function jobSummary(message: string | null): string {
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
    <div className="panel">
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

export function Settings() {
  const app = useApp();
  const qc = useQueryClient();
  const repo = app.repo;
  const ov = useQuery({ queryKey: ["overview", repo], queryFn: () => api.overview(repo!), enabled: repo !== null });
  const auto = useQuery({
    queryKey: ["auto-fetch", repo],
    queryFn: () => api.autoFetch(repo!),
    enabled: repo !== null,
    refetchInterval: 30_000,
  });
  const [s, setS] = useState<RepoSettings>({});
  const [ignores, setIgnores] = useState("");
  const [jobId, setJobId] = useState<number | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);

  useEffect(() => {
    if (ov.data) {
      setS(ov.data.repository.settings ?? {});
      setIgnores((ov.data.repository.settings?.ignore_patterns ?? []).join("\n"));
    }
  }, [ov.data]);

  const settingsBody = (): RepoSettings => ({
    ...s,
    ignore_patterns: ignores.split("\n").map((l) => l.trim()).filter(Boolean),
  });
  const save = useMutation({
    mutationFn: () => api.updateSettings(repo!, settingsBody()),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["overview", repo] });
      qc.invalidateQueries({ queryKey: ["auto-fetch", repo] });
    },
  });
  const revisions = s.revisions ?? ["HEAD"];
  const index = useMutation({
    mutationFn: (rebuild: boolean) => {
      const body = settingsBody();
      return api.updateSettings(repo!, body).then(() =>
        api.index(repo!, {
          max_commits: body.max_commits ?? 500,
          revisions: body.revisions ?? ["HEAD"],
          first_parent: body.first_parent ?? false,
          languages: body.languages ?? LANGS,
          ignore_patterns: body.ignore_patterns,
          rebuild,
        }),
      );
    },
    onSuccess: (r) => setJobId(r.job_id),
  });
  const remove = useMutation({
    mutationFn: () => api.deleteRepo(repo!),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["repositories"] });
      app.navigate({ repo: null, view: "dashboard", symbol: null, rev: null });
    },
  });

  if (repo === null) return <Empty>Select or import a repository first.</Empty>;
  if (ov.isLoading) return <Loading />;
  if (ov.error) return <ErrorBox error={ov.error} />;
  const langs = s.languages ?? LANGS;
  const noBranch = revisions.length === 0;
  const managed = ov.data?.repository.managed ?? false;
  const autoMinutes = s.auto_fetch_minutes ?? 0;
  const autoOn = autoMinutes > 0;
  const autoTooShort = autoOn && autoMinutes < MIN_AUTO_MINUTES;
  const a = auto.data;

  return (
    <div className="grid" style={{ maxWidth: 900 }}>
      <h1>Index settings</h1>
      {jobId !== null && <JobProgress jobId={jobId} />}
      <div className="panel grid">
        <BranchPicker repo={repo} value={revisions} onChange={(next) => setS({ ...s, revisions: next })} />
        <label className="field">
          Maximum commits to index (newest first; older history becomes a boundary)
          <input type="number" min={1} max={20000} value={s.max_commits ?? 500} onChange={(e) => setS({ ...s, max_commits: Number(e.target.value) })} />
        </label>
        <label className="check">
          <input type="checkbox" checked={s.first_parent ?? false} onChange={(e) => setS({ ...s, first_parent: e.target.checked })} /> First-parent history only (skip commits brought in by merges)
        </label>
        <div className="field">
          Languages
          <div className="row">
            {LANGS.map((l) => (
              <label key={l} className="check">
                <input type="checkbox" checked={langs.includes(l)} onChange={(e) => setS({ ...s, languages: e.target.checked ? [...langs, l] : langs.filter((x) => x !== l) })} /> {l}
              </label>
            ))}
          </div>
        </div>
        <label className="field">
          Extra ignore patterns (one glob per line; secrets, vendored and minified files are always ignored)
          <textarea rows={4} className="mono" value={ignores} onChange={(e) => setIgnores(e.target.value)} />
        </label>
        <label className="field">
          Storage cap (MB)
          <input type="number" min={10} value={s.storage_cap_mb ?? ""} placeholder="no cap" onChange={(e) => setS({ ...s, storage_cap_mb: e.target.value ? Number(e.target.value) : undefined })} />
        </label>
        <div className="field">
          <label className="check">
            <input
              type="checkbox"
              checked={autoOn}
              onChange={(e) => setS({ ...s, auto_fetch_minutes: e.target.checked ? DEFAULT_AUTO_MINUTES : 0 })}
            />{" "}
            {managed ? "Fetch and index new commits automatically" : "Index new commits automatically"}
            {autoOn && (
              <>
                {" "}every{" "}
                <input
                  type="number"
                  aria-label="Minutes between automatic runs"
                  min={MIN_AUTO_MINUTES}
                  max={10080}
                  style={{ width: 80 }}
                  value={autoMinutes}
                  onChange={(e) => setS({ ...s, auto_fetch_minutes: Math.max(0, Number(e.target.value)) })}
                />{" "}
                minutes
              </>
            )}
          </label>
          <div className="small muted">
            Runs while Archaeon is open (archaeon serve). Any index run restarts the timer, and a run is skipped while
            another job for this repository is still going.
            {autoTooShort && <span className="error"> The shortest interval is {MIN_AUTO_MINUTES} minutes.</span>}
          </div>
          {a?.enabled && (
            <div className="small" aria-label="Automatic fetch status">
              {a.last_run ? (
                <>
                  Last automatic run: {when(a.last_run.created_at)} <Badge kind={a.last_run.status}>{a.last_run.status}</Badge>
                </>
              ) : (
                "No automatic run yet."
              )}
              {a.next_run && <> · Next: {when(a.next_run)}</>}
              {a.last_error && <div className="error">Last automatic run could not start: {a.last_error}</div>}
            </div>
          )}
          {autoOn && !a?.enabled && !autoTooShort && <div className="small muted">Save settings to start the timer.</div>}
        </div>
        <label className="check">
          <input type="checkbox" checked={s.enable_pr_metadata ?? false} onChange={(e) => setS({ ...s, enable_pr_metadata: e.target.checked })} /> Allow fetching pull-request metadata from GitHub for this repository
        </label>
        <div className="row">
          <button onClick={() => save.mutate()} disabled={save.isPending || noBranch || autoTooShort}>Save settings</button>
          <button className="primary" onClick={() => index.mutate(false)} disabled={index.isPending || noBranch}>{managed ? "Fetch and index new commits" : "Index new commits"}</button>
          <button onClick={() => index.mutate(true)} disabled={index.isPending || noBranch}>Rebuild index</button>
          {save.isSuccess && <span className="muted small">Saved.</span>}
        </div>
        <ErrorBox error={save.error || index.error} />
      </div>
      <div className="panel">
        <h2>Recent jobs</h2>
        <table className="small">
          <thead>
            <tr><th>#</th><th>Status</th><th>Progress</th><th>Started</th><th>Finished</th><th>Message</th></tr>
          </thead>
          <tbody>
            {ov.data!.jobs.map((j) => (
              <tr key={j.id}>
                <td>{j.id}</td>
                <td>
                  <Badge kind={j.status}>{j.status}</Badge>
                  {isAutoJob(j) && <> <Badge>auto</Badge></>}
                </td>
                <td>{j.done}/{j.total}</td>
                <td>{when(j.created_at)}</td>
                <td>{when(j.finished_at)}</td>
                <td>{jobSummary(j.message)}</td>
              </tr>
            ))}
            {ov.data!.jobs.length === 0 && <tr><td colSpan={6} className="muted">No jobs yet.</td></tr>}
          </tbody>
        </table>
      </div>
      <div className="panel">
        <h2>Remove repository</h2>
        <p className="small muted">Deletes Archaeon's index for this repository. The repository itself is not touched.</p>
        {confirmDelete ? (
          <div className="row">
            <span>Delete the index for {ov.data!.repository.name}?</span>
            <button className="primary" onClick={() => remove.mutate()} disabled={remove.isPending}>Delete index</button>
            <button onClick={() => setConfirmDelete(false)}>Cancel</button>
          </div>
        ) : (
          <button onClick={() => setConfirmDelete(true)}>Remove from Archaeon…</button>
        )}
        <ErrorBox error={remove.error} />
      </div>
    </div>
  );
}
