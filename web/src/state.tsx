import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

export type View = "dashboard" | "atlas" | "symbols" | "compare" | "evidence" | "settings";

export const VIEWS: { id: View; label: string; key: string }[] = [
  { id: "dashboard", label: "Repository", key: "1" },
  { id: "atlas", label: "History atlas", key: "2" },
  { id: "symbols", label: "Symbol explorer", key: "3" },
  { id: "compare", label: "Compare", key: "4" },
  { id: "evidence", label: "Evidence desk", key: "5" },
  { id: "settings", label: "Index settings", key: "6" },
];

/** Set by Compare's "Summarize B" so the Evidence desk runs the branch summary on arrival. */
export const SUMMARIZE_FLAG = "archaeon.summarize";

interface Route {
  view: View;
  repo: number | null;
  rev: string | null; // null = HEAD
  symbol: number | null;
  base: string | null;
  head: string | null;
  /** Compare mode; null means the default, changes on B since the merge base. */
  mode: "direct" | null;
}

interface AppState extends Route {
  navigate: (patch: Partial<Route>) => void;
}

const Ctx = createContext<AppState | null>(null);

function parseHash(): Route {
  const hash = window.location.hash.replace(/^#\/?/, "");
  const [view, query = ""] = hash.split("?");
  const p = new URLSearchParams(query);
  const num = (k: string) => (p.get(k) ? Number(p.get(k)) : null);
  const valid = VIEWS.some((v) => v.id === view);
  return {
    view: (valid ? view : "dashboard") as View,
    repo: num("repo"),
    rev: p.get("rev"),
    symbol: num("symbol"),
    base: p.get("base"),
    head: p.get("head"),
    mode: p.get("mode") === "direct" ? "direct" : null,
  };
}

function toHash(r: Route): string {
  const p = new URLSearchParams();
  if (r.repo !== null) p.set("repo", String(r.repo));
  if (r.rev) p.set("rev", r.rev);
  if (r.symbol !== null) p.set("symbol", String(r.symbol));
  if (r.base) p.set("base", r.base);
  if (r.head) p.set("head", r.head);
  if (r.mode) p.set("mode", r.mode);
  const q = p.toString();
  return `#/${r.view}${q ? `?${q}` : ""}`;
}

export function AppStateProvider({ children }: { children: ReactNode }) {
  const [route, setRoute] = useState<Route>(parseHash);

  useEffect(() => {
    const onHash = () => setRoute(parseHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const navigate = useCallback((patch: Partial<Route>) => {
    setRoute((prev) => {
      // Revisions and symbols belong to one repository; drop them when switching
      // to another unless the caller sets them explicitly.
      const switching = patch.repo !== undefined && prev.repo !== null && patch.repo !== prev.repo;
      const reset: Partial<Route> = switching ? { rev: null, symbol: null, base: null, head: null } : {};
      const next = { ...prev, ...reset, ...patch };
      const hash = toHash(next);
      if (hash !== window.location.hash) window.history.pushState(null, "", hash);
      return next;
    });
  }, []);

  const value = useMemo(() => ({ ...route, navigate }), [route, navigate]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useApp(): AppState {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useApp outside provider");
  return ctx;
}
