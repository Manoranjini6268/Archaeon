import { useEffect, type ReactNode } from "react";
import { short, type Commit } from "../api";

export function ErrorBox({ error }: { error: unknown }) {
  if (!error) return null;
  return <div className="error">{error instanceof Error ? error.message : String(error)}</div>;
}

export function Loading({ what = "Loading" }: { what?: string }) {
  return <div className="empty">{what}…</div>;
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

export function Badge({ kind, children }: { kind?: string; children: ReactNode }) {
  return <span className={`badge ${kind ?? ""}`}>{children}</span>;
}

export function Sha({ sha, link }: { sha: string; link?: string | null }) {
  return link ? (
    <a className="mono" href={link} target="_blank" rel="noreferrer noopener" title={sha}>
      {short(sha)}
    </a>
  ) : (
    <span className="mono" title={sha}>
      {short(sha)}
    </span>
  );
}

export function when(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export function CommitLine({ c }: { c: Commit }) {
  return (
    <span>
      <Sha sha={c.sha} link={c.permalink} /> {c.subject} <span className="muted small">— {c.author_name}, {when(c.authored_at)}</span>
    </span>
  );
}

/** j/k list navigation for a selectable list. */
export function useListKeys<T>(items: T[] | undefined, selected: number, select: (index: number) => void) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName) || t.closest(".cm-editor")) return;
      if (!items?.length || e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "j") select(Math.min(items.length - 1, selected + 1));
      else if (e.key === "k") select(Math.max(0, selected - 1));
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [items, selected, select]);
}

/** Renders a unified diff with add/delete colouring. */
export function UnifiedDiff({ text }: { text: string }) {
  if (!text) return <Empty>No textual difference.</Empty>;
  return (
    <div className="diff" role="region" aria-label="Diff">
      {text.split("\n").map((line, i) => {
        const cls = line.startsWith("+++") || line.startsWith("---") || line.startsWith("@@") ? "meta" : line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : "";
        return (
          <div key={i} className={cls}>
            {line || " "}
          </div>
        );
      })}
    </div>
  );
}

export function download(filename: string, content: string, type: string) {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}
