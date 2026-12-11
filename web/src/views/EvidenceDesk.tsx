import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api, type Answer, type ModelOptions, type SearchResult } from "../api";
import { useApp } from "../state";
import { Badge, download, Empty, ErrorBox, Sha, when } from "../components/common";

const STATUS_TEXT: Record<Answer["status"], string> = {
  documented: "Documented reason found",
  undocumented: "Motivation undocumented",
  no_evidence: "No evidence",
};

function AnswerView({ a }: { a: Answer }) {
  const [flash, setFlash] = useState<string | null>(null);
  const jump = (label: string) => {
    document.getElementById(`ev-${label}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
    setFlash(label);
    setTimeout(() => setFlash(null), 1200);
  };
  return (
    <div className="grid cols-2" style={{ alignItems: "start" }}>
      <div className="panel">
        <div className="row">
          <Badge kind={a.status}>{STATUS_TEXT[a.status]}</Badge>
          <span className="muted small">
            at <Sha sha={a.revision.sha} link={a.revision.permalink} /> · {a.synthesizer.type === "deterministic" ? "deterministic answer" : `synthesized by ${a.synthesizer.type}${a.synthesizer.model ? ` (${a.synthesizer.model})` : ""}`}
          </span>
        </div>
        {a.subject && (
          <div className="small" style={{ marginTop: 6 }}>
            Subject: <span className="mono">{a.subject.qualified_name}</span>
          </div>
        )}
        <h3 style={{ marginTop: 12 }}>Claims</h3>
        <ul className="claims small">
          {a.claims.map((c, i) => (
            <li key={i}>
              <Badge kind={c.kind === "documented" ? "documented" : c.kind === "inferred" ? "medium" : "kind"}>{c.kind}</Badge> {c.text}
              {c.evidence.map((l) => (
                <button key={l} className="cite" onClick={() => jump(l)} title="Jump to evidence">
                  {l}
                </button>
              ))}
            </li>
          ))}
          {a.claims.length === 0 && <li className="muted">No claims could be supported by evidence.</li>}
        </ul>
        {a.uncertainty.length > 0 && (
          <>
            <h3 style={{ marginTop: 12 }}>Uncertainty</h3>
            <ul className="small">
              {a.uncertainty.map((u, i) => <li key={i}>{u}</li>)}
            </ul>
          </>
        )}
        {a.synthesizer.fallback_reason && <div className="notice small">Model unavailable, showing the deterministic answer: {a.synthesizer.fallback_reason}</div>}
        {a.synthesizer.validation && a.synthesizer.validation.length > 0 && (
          <div className="notice small">Removed unsupported model claims: {a.synthesizer.validation.join("; ")}</div>
        )}
      </div>
      <div className="panel">
        <h3>Evidence ({a.evidence.length})</h3>
        {a.evidence.map((e) => (
          <div key={e.label} id={`ev-${e.label}`} className={`evidence-card${flash === e.label ? " flash" : ""}`}>
            <div className="row small">
              <span className="cite">{e.label}</span>
              <Badge kind="kind">{e.kind}</Badge>
              {e.commit_sha && <Sha sha={e.commit_sha} link={e.kind === "commit" ? e.permalink : null} />}
              {e.path && (
                <span className="mono">
                  {e.permalink && e.kind !== "commit" ? <a href={e.permalink} target="_blank" rel="noreferrer noopener">{e.path}</a> : e.path}
                  {e.span ? `:${e.span.start_line}-${e.span.end_line}` : ""}
                </span>
              )}
              {e.authored_at && <span className="muted">{when(e.authored_at)}</span>}
            </div>
            <div className="muted small">Retrieved because: {e.retrieved_because}</div>
            <pre>{e.excerpt}</pre>
          </div>
        ))}
      </div>
    </div>
  );
}

function SearchResults({ results, onOpen }: { results: SearchResult[]; onOpen: (r: SearchResult) => void }) {
  return (
    <ul className="list small">
      {results.map((r) => (
        <li key={`${r.kind}:${r.id}`} className="clickable" onClick={() => onOpen(r)}>
          <div className="row">
            <Badge kind="kind">{r.kind}</Badge>
            <span className="mono">{r.title}</span>
            <span className="muted">
              <Sha sha={r.commit_sha} /> · score {r.score.toFixed(2)}
            </span>
          </div>
          <div className="muted" style={{ whiteSpace: "pre-wrap" }}>{r.snippet}</div>
        </li>
      ))}
      {results.length === 0 && <li className="muted">No matches.</li>}
    </ul>
  );
}

export function EvidenceDesk() {
  const app = useApp();
  const repo = app.repo;
  const [question, setQuestion] = useState("");
  const [scoped, setScoped] = useState(true);
  const [usePr, setUsePr] = useState(false);
  const [model, setModel] = useState<ModelOptions>(() => {
    try {
      const saved = JSON.parse(localStorage.getItem("archaeon.model") ?? "{}");
      // Older versions saved other providers and their model names; keep only the switches.
      const sameProvider = saved.provider === "openai";
      return { enabled: !!saved.enabled, allow_remote: sameProvider && !!saved.allow_remote, model: sameProvider ? saved.model : undefined, provider: "openai" };
    } catch {
      return { enabled: false, provider: "openai", allow_remote: false };
    }
  });
  const [searchText, setSearchText] = useState("");
  const updateModel = (m: ModelOptions) => {
    setModel(m);
    localStorage.setItem("archaeon.model", JSON.stringify(m));
  };
  const modelStatus = useQuery({ queryKey: ["model-status"], queryFn: api.modelStatus, staleTime: 60_000 });
  const subject = useQuery({ queryKey: ["symbol", repo, app.symbol], queryFn: () => api.symbol(repo!, app.symbol!), enabled: repo !== null && app.symbol !== null });
  const ask = useMutation({
    mutationFn: (q: string) => api.ask(repo!, q, app.rev ?? undefined, scoped && app.symbol !== null ? app.symbol : undefined, model, usePr),
  });
  const search = useMutation({ mutationFn: (q: string) => api.search(repo!, q, app.rev ?? undefined) });

  if (repo === null) return <Empty>Select or import a repository first.</Empty>;

  const exportAs = async (format: "json" | "markdown") => {
    const body = await api.exportDossier({
      repository_id: repo,
      kind: "question",
      format,
      question: ask.variables,
      revision: app.rev,
      version_id: scoped && app.symbol !== null ? app.symbol : null,
      model,
    });
    const text = typeof body === "string" ? body : JSON.stringify(body, null, 2);
    download(`archaeon-dossier.${format === "json" ? "json" : "md"}`, text, format === "json" ? "application/json" : "text/markdown");
  };

  return (
    <div className="grid">
      <form
        className="panel grid"
        onSubmit={(e) => {
          e.preventDefault();
          if (question.trim()) ask.mutate(question.trim());
        }}
      >
        <h2>Evidence desk</h2>
        <p className="muted small" style={{ margin: 0 }}>
          Answers cite indexed commits, diffs and symbols. When no commit states a reason, the answer says the motivation is undocumented rather than guessing.
        </p>
        <textarea data-search rows={2} placeholder="Why was strict validation added to validate_token?" value={question} onChange={(e) => setQuestion(e.target.value)} aria-label="Question" onKeyDown={(e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); if (question.trim()) ask.mutate(question.trim()); } }} />
        <div className="row small">
          {app.symbol !== null && (
            <label className="check">
              <input type="checkbox" checked={scoped} onChange={(e) => setScoped(e.target.checked)} /> About <span className="mono">{subject.data?.qualified_name ?? `symbol ${app.symbol}`}</span>
            </label>
          )}
          <label className="check"><input type="checkbox" checked={usePr} onChange={(e) => setUsePr(e.target.checked)} /> Pull-request metadata (GitHub, cached)</label>
          <label className="check"><input type="checkbox" checked={model.enabled} onChange={(e) => updateModel({ ...model, enabled: e.target.checked })} /> Synthesize with a model</label>
          {model.enabled && (
            <>
              <span className="muted">OpenAI</span>
              <input placeholder={modelStatus.data?.default_model ?? "gpt-6-luna"} value={model.model ?? ""} onChange={(e) => updateModel({ ...model, model: e.target.value.trim() || undefined })} aria-label="OpenAI model" style={{ width: 160 }} />
              <label className="check"><input type="checkbox" checked={model.allow_remote} onChange={(e) => updateModel({ ...model, allow_remote: e.target.checked })} /> Send evidence excerpts to OpenAI</label>
            </>
          )}
          <span className="spacer" style={{ flex: 1 }} />
          <button className="primary" disabled={!question.trim() || ask.isPending}>{ask.isPending ? "Gathering evidence…" : "Ask (Ctrl+Enter)"}</button>
        </div>
        {model.enabled && modelStatus.data && !modelStatus.data.configured && (
          <div className="notice small">No OpenAI key is configured. Start the server with <span className="mono">--env-file path/to/.env</span> or set <span className="mono">OPENAI_API_KEY</span>; until then the deterministic answer is used.</div>
        )}
        {model.enabled && modelStatus.data?.configured && !model.allow_remote && (
          <div className="notice small">Model synthesis is off until you allow sending evidence excerpts to OpenAI; the deterministic answer is used instead.</div>
        )}
      </form>
      <ErrorBox error={ask.error} />
      {ask.data && (
        <>
          <div className="row">
            <button onClick={() => exportAs("markdown")}>Export dossier (Markdown)</button>
            <button onClick={() => exportAs("json")}>Export dossier (JSON)</button>
          </div>
          <AnswerView a={ask.data} />
        </>
      )}
      <form className="panel grid" onSubmit={(e) => { e.preventDefault(); if (searchText.trim()) search.mutate(searchText.trim()); }}>
        <div className="row">
          <h2 style={{ margin: 0 }}>Search history</h2>
          <input style={{ flex: 1 }} placeholder="Symbols, commit messages and diff hunks" value={searchText} onChange={(e) => setSearchText(e.target.value)} aria-label="Search" />
          <button disabled={search.isPending}>Search</button>
        </div>
        <ErrorBox error={search.error} />
        {search.data && (
          <SearchResults
            results={search.data.results}
            onOpen={(r) => (r.kind === "symbol" && r.version_id ? app.navigate({ view: "symbols", symbol: r.version_id }) : app.navigate({ view: "atlas", rev: r.commit_sha }))}
          />
        )}
      </form>
    </div>
  );
}
