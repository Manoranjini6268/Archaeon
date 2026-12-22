import { lazy, Suspense, useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "./api";
import { useApp, VIEWS } from "./state";
import { Dashboard } from "./views/Dashboard";
import { Loading } from "./components/common";

// Views other than the dashboard load on first visit, so the code editor and graph
// libraries they use stay out of the first page load.
const Atlas = lazy(() => import("./views/Atlas").then((m) => ({ default: m.Atlas })));
const SymbolExplorer = lazy(() => import("./views/SymbolExplorer").then((m) => ({ default: m.SymbolExplorer })));
const Compare = lazy(() => import("./views/Compare").then((m) => ({ default: m.Compare })));
const EvidenceDesk = lazy(() => import("./views/EvidenceDesk").then((m) => ({ default: m.EvidenceDesk })));
const Settings = lazy(() => import("./views/Settings").then((m) => ({ default: m.Settings })));
import { RevisionPicker } from "./components/RevisionPicker";
import { StrataRuler } from "./components/StrataRuler";

type Theme = "system" | "light" | "dark";

function useTheme(): [Theme, (t: Theme) => void] {
  const [theme, setTheme] = useState<Theme>(() => (localStorage.getItem("archaeon.theme") as Theme) || "system");
  useEffect(() => {
    localStorage.setItem("archaeon.theme", theme);
    const root = document.documentElement;
    root.style.colorScheme = theme === "system" ? "light dark" : theme;
    root.dataset.theme = theme;
  }, [theme]);
  return [theme, setTheme];
}

function isTyping(e: KeyboardEvent): boolean {
  const t = e.target as HTMLElement | null;
  if (!t) return false;
  return t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName) || !!t.closest(".cm-editor");
}

export function App() {
  const app = useApp();
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem("archaeon.sidebar") === "collapsed");
  const [help, setHelp] = useState(false);
  const [theme, setTheme] = useTheme();
  const repos = useQuery({ queryKey: ["repositories"], queryFn: api.repositories });
  const overview = useQuery({
    queryKey: ["overview", app.repo],
    queryFn: () => api.overview(app.repo!),
    enabled: app.repo !== null,
    refetchInterval: (q) => (q.state.data?.jobs.some((j) => j.status === "running" || j.status === "queued") ? 1500 : false),
  });

  useEffect(() => {
    localStorage.setItem("archaeon.sidebar", collapsed ? "collapsed" : "open");
  }, [collapsed]);

  // Select the first repository when none is chosen.
  useEffect(() => {
    if (app.repo === null && repos.data && repos.data.length > 0) app.navigate({ repo: repos.data[0].id });
  }, [app, repos.data]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "Escape") setHelp(false);
      if (isTyping(e)) return;
      const view = VIEWS.find((v) => v.key === e.key);
      if (view) {
        app.navigate({ view: view.id });
        e.preventDefault();
      } else if (e.key === "[") setCollapsed((c) => !c);
      else if (e.key === "?") setHelp((h) => !h);
      else if (e.key === "/") {
        const el = document.querySelector<HTMLInputElement>("[data-search]");
        if (el) {
          el.focus();
          e.preventDefault();
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [app]);

  const views = {
    dashboard: <Dashboard />,
    atlas: <Atlas />,
    symbols: <SymbolExplorer />,
    compare: <Compare />,
    evidence: <EvidenceDesk />,
    settings: <Settings />,
  };

  // The import form sits on the dashboard; bring it into view and focus it.
  const showImportForm = () => {
    app.navigate({ view: "dashboard" });
    window.setTimeout(() => {
      const form = document.getElementById("import");
      form?.scrollIntoView({ behavior: "smooth", block: "center" });
      form?.querySelector("input")?.focus({ preventScroll: true });
    }, 150);
  };

  return (
    <div className={`shell${collapsed ? " nav-collapsed" : ""}`}>
      <header className="topbar">
        <span className="brand">Archaeon</span>
        <div className="crumbs">
          <span className="sep" aria-hidden="true">/</span>
          <select
            aria-label="Repository"
            value={app.repo ?? ""}
            onChange={(e) =>
              e.target.value === "add"
                ? showImportForm()
                : app.navigate({ repo: e.target.value ? Number(e.target.value) : null, rev: null, symbol: null })
            }
          >
            {!repos.data?.length && <option value="">No repositories</option>}
            {repos.data?.map((r) => (
              <option key={r.id} value={r.id}>
                {r.name}
              </option>
            ))}
            <option value="add">Add a repository…</option>
          </select>
          {app.repo !== null && (
            <>
              <span className="sep" aria-hidden="true">/</span>
              <RevisionPicker repo={app.repo} value={app.rev} onChange={(rev) => app.navigate({ rev })} />
            </>
          )}
        </div>
        <span className="spacer" />
        <div className="tools">
          <select aria-label="Theme" value={theme} onChange={(e) => setTheme(e.target.value as Theme)}>
            <option value="system">System theme</option>
            <option value="light">Light</option>
            <option value="dark">Dark</option>
          </select>
          <button aria-label="Keyboard shortcuts" title="Keyboard shortcuts (?)" onClick={() => setHelp((h) => !h)}>
            ?
          </button>
        </div>
      </header>
      <nav className="nav" aria-label="Views">
        {VIEWS.map((v) => (
          <button
            key={v.id}
            className={app.view === v.id ? "active" : ""}
            aria-current={app.view === v.id ? "page" : undefined}
            aria-label={collapsed ? v.label : undefined}
            title={`${v.label} (${v.key})`}
            onClick={() => app.navigate({ view: v.id })}
          >
            <span className="label">{v.label}</span>
            <span className="initial" aria-hidden="true">{v.label[0]}</span>
            <kbd aria-hidden="true">{v.key}</kbd>
          </button>
        ))}
        <button className="toggle" aria-label={collapsed ? "Expand navigation" : "Collapse navigation"} title="Collapse or expand ( [ )" onClick={() => setCollapsed((c) => !c)}>
          {collapsed ? "»" : "«"}
        </button>
      </nav>
      <div className="work">
        {app.view !== "settings" && <StrataRuler />}
        {/* Atlas, Symbol explorer and Compare are pane workspaces that fill the area edge to edge. */}
        <main className={`main${["atlas", "symbols", "compare"].includes(app.view) && app.repo !== null ? " workspace" : ""}`}><Suspense fallback={<Loading what="Loading view" />}>{views[app.view]}</Suspense></main>
      </div>
      <footer className="status">
        {overview.data ? (
          <>
            {overview.data.jobs.some((j) => j.status === "running" || j.status === "queued") ? (
              <span className="busy">Indexing</span>
            ) : (
              <span className="ok">Index ready</span>
            )}
            <span>{overview.data.commits.indexed.toLocaleString()} commits</span>
            <span>{overview.data.symbol_versions.toLocaleString()} symbol versions</span>
            <span>{Object.keys(overview.data.languages).join(", ") || "no languages"}</span>
            <span className="spacer" />
            <span>{app.rev ? `at ${app.rev.slice(0, 10)}` : `at HEAD${overview.data.head ? ` ${overview.data.head.slice(0, 10)}` : ""}`}</span>
          </>
        ) : (
          <span>No repository selected</span>
        )}
      </footer>
      {help && (
        <div className="panel kbd-help" role="dialog" aria-label="Keyboard shortcuts">
          <h2>Keyboard shortcuts</h2>
          <table>
            <tbody>
              {VIEWS.map((v) => (
                <tr key={v.id}>
                  <td>
                    <kbd>{v.key}</kbd>
                  </td>
                  <td>{v.label}</td>
                </tr>
              ))}
              <tr>
                <td>
                  <kbd>/</kbd>
                </td>
                <td>Focus search in the current view</td>
              </tr>
              <tr>
                <td>
                  <kbd>j</kbd> / <kbd>k</kbd>
                </td>
                <td>Move through commit and symbol lists</td>
              </tr>
              <tr>
                <td>
                  <kbd>←</kbd> / <kbd>→</kbd>
                </td>
                <td>Step along the strata ruler (when focused)</td>
              </tr>
              <tr>
                <td>
                  <kbd>[</kbd>
                </td>
                <td>Collapse or expand the navigation</td>
              </tr>
              <tr>
                <td>
                  <kbd>Esc</kbd>
                </td>
                <td>Close this panel</td>
              </tr>
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
