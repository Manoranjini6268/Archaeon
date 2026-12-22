import { Fragment } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, short } from "../api";
import { useApp } from "../state";
import { Badge, Empty, ErrorBox, Loading, when } from "../components/common";
import { JobProgress } from "../components/JobProgress";
import { ImportForm } from "../components/ImportForm";

function Metric({ value, label }: { value: React.ReactNode; label: string }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>{value}</dd>
    </div>
  );
}

export function Dashboard() {
  const app = useApp();
  const ov = useQuery({
    queryKey: ["overview", app.repo],
    queryFn: () => api.overview(app.repo!),
    enabled: app.repo !== null,
    refetchInterval: (q) => (q.state.data?.jobs.some((j) => j.status === "running" || j.status === "queued") ? 1500 : false),
  });
  const recent = useQuery({
    queryKey: ["commits", app.repo, "recent"],
    queryFn: () => api.commits(app.repo!, { limit: 8 }),
    enabled: app.repo !== null,
  });

  if (app.repo === null)
    return (
      <div className="grid">
        <h1>Welcome to Archaeon</h1>
        <p className="muted">Add a Git repository, from a local folder or a URL, to reconstruct its history: symbols, lineage across renames and moves, dependencies and the evidence behind changes.</p>
        <ImportForm />
      </div>
    );
  if (ov.isLoading) return <Loading />;
  if (ov.error) return <ErrorBox error={ov.error} />;
  const o = ov.data!;
  const active = o.jobs.find((j) => j.status === "running" || j.status === "queued");
  const langTotal = Object.values(o.languages).reduce((a, b) => a + b, 0) || 1;
  const colours = ["var(--accent)", "var(--moved)", "var(--add)", "var(--uncertain)", "var(--del)", "var(--muted)"];

  return (
    <div className="grid">
      <header className="record-head">
        <h1>{o.repository.name}</h1>
        <div className="where">
          {o.repository.managed ? (
            <>
              <span>{o.repository.source_url}</span>
              <span>downloaded copy</span>
            </>
          ) : (
            <>
              <span>{o.repository.path}</span>
              {o.repository.origin && <span>origin {o.repository.origin}</span>}
            </>
          )}
          {o.head && <span>HEAD {short(o.head)}</span>}
        </div>
      </header>
      {active && <JobProgress jobId={active.id} />}
      {o.coverage_notes.length > 0 && !(active && o.commits.indexed === 0) && (
        <div className="notice">
          {o.coverage_notes.map((n) => (
            <div key={n}>{n}</div>
          ))}
        </div>
      )}
      {o.commits.indexed === 0 && !active && <Empty>This repository has not been indexed yet. Start indexing from Index settings.</Empty>}
      <dl className="metrics">
        <Metric value={o.commits.indexed.toLocaleString()} label={o.commits.boundary ? `Commits indexed (${o.commits.boundary} at the boundary)` : "Commits indexed"} />
        <Metric value={o.symbol_versions.toLocaleString()} label="Symbol versions" />
        <Metric value={o.lineage_edges.toLocaleString()} label={`Lineage links (${o.high_confidence_edges.toLocaleString()} high confidence)`} />
        <Metric value={o.ambiguous_edges.toLocaleString()} label="Ambiguous links" />
      </dl>
      <div className="record">
        <section>
          <h3>Revision coverage</h3>
          <dl className="facts">
            <dt>First commit</dt>
            <dd>{when(o.commits.first_authored)}</dd>
            <dt>Latest commit</dt>
            <dd>{when(o.commits.last_authored)}</dd>
            <dt>Coverage</dt>
            <dd>{o.coverage_complete ? <Badge kind="high">complete</Badge> : <Badge kind="medium">{o.commits.indexed ? "partial" : "not indexed"}</Badge>}</dd>
          </dl>
        </section>
        <section>
          <h3>Languages at HEAD</h3>
          <div className="bar" aria-hidden>
            {Object.entries(o.languages).map(([l, n], i) => (
              <span key={l} style={{ width: `${(n / langTotal) * 100}%`, background: colours[i % colours.length] }} />
            ))}
          </div>
          <dl className="facts" style={{ marginTop: 10 }}>
            {Object.entries(o.languages).map(([l, n], i) => (
              <Fragment key={l}>
                <dt>
                  <span aria-hidden style={{ display: "inline-block", width: 8, height: 8, marginRight: 6, background: colours[i % colours.length] }} />
                  {l}
                </dt>
                <dd>{n} files</dd>
              </Fragment>
            ))}
          </dl>
          {Object.keys(o.languages).length === 0 && <div className="muted small">No supported source files.</div>}
        </section>
        <section>
          <h3>Indexing integrity</h3>
          <dl className="facts">
            {Object.entries(o.parse_status).map(([s, n]) => (
              <Fragment key={s}>
                <dt>
                  <Badge kind={s === "ok" ? "high" : s === "partial" ? "medium" : "low"}>{s}</Badge>
                </dt>
                <dd>{n} files parsed</dd>
              </Fragment>
            ))}
          </dl>
          <h3 style={{ marginTop: 14 }}>Skipped paths</h3>
          {o.skipped_paths.length === 0 ? (
            <div className="muted small">None.</div>
          ) : (
            <ul className="list small scroll" style={{ maxHeight: 160 }}>
              {o.skipped_paths.map((s) => (
                <li key={s.path} style={{ paddingLeft: 0 }}>
                  <span className="mono">{s.path}</span> <span className="muted">{s.reason}</span>
                </li>
              ))}
            </ul>
          )}
        </section>
        <section>
          <h3>Refs</h3>
          <ul className="list small scroll" style={{ maxHeight: 220 }}>
            {o.refs.map((r) => (
              <li key={r.name} className="clickable" style={{ paddingLeft: 0 }} onClick={() => app.navigate({ rev: r.sha, view: "atlas" })}>
                <span className="mono">{r.name}</span> {r.indexed ? <Badge kind="high">indexed</Badge> : <Badge>not indexed</Badge>}
              </li>
            ))}
          </ul>
        </section>
      </div>
      {recent.data && recent.data.commits.length > 0 && (
        <section className="table-scroll">
          <h2>Recent commits</h2>
          <table>
            <thead>
              <tr>
                <th>Commit</th>
                <th>Message</th>
                <th>Author</th>
                <th>Date</th>
                <th style={{ textAlign: "right" }}>Files</th>
              </tr>
            </thead>
            <tbody>
              {recent.data.commits.map((c) => (
                <tr key={c.sha}>
                  <td>
                    <button className="link mono" onClick={() => app.navigate({ rev: c.sha, view: "atlas" })}>
                      {short(c.sha)}
                    </button>
                  </td>
                  <td>{c.subject}</td>
                  <td className="muted">{c.author_name}</td>
                  <td className="muted mono small">{when(c.authored_at)}</td>
                  <td className="mono small" style={{ textAlign: "right" }}>{c.files_changed ?? ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
      <ImportForm />
    </div>
  );
}
