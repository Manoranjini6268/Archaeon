import { useMemo, useRef } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, short, type Commit } from "../api";
import { useApp } from "../state";

const LIMIT = 400;
const HEIGHT = 40;

function day(iso: string) {
  return new Date(iso).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}

/**
 * Repository history as a strip of ticks, oldest on the left. Tick height shows
 * how many files a commit changed. Clicking a tick sets the revision; on the
 * Compare view it sets the head, and shift-click sets the base.
 */
export function StrataRuler() {
  const app = useApp();
  const repo = app.repo;
  const trackRef = useRef<HTMLDivElement>(null);
  const commits = useQuery({
    queryKey: ["commits", repo, "ruler"],
    queryFn: () => api.commits(repo!, { limit: LIMIT }),
    enabled: repo !== null,
  });

  const list: Commit[] = useMemo(() => [...(commits.data?.commits ?? [])].reverse(), [commits.data]);
  const max = useMemo(() => Math.max(1, ...list.map((c) => c.files_changed ?? 1)), [list]);
  if (repo === null || list.length === 0) return null;

  const comparing = app.view === "compare";
  const activeSha = comparing ? app.head : app.rev;
  // With no revision chosen, the newest commit (HEAD) is the active one.
  const activeIndex = activeSha ? list.findIndex((c) => c.sha === activeSha || c.sha.startsWith(activeSha)) : comparing ? -1 : list.length - 1;
  const baseIndex = comparing && app.base ? list.findIndex((c) => c.sha === app.base) : -1;
  const active = activeIndex >= 0 ? list[activeIndex] : null;

  const choose = (c: Commit, asBase: boolean) => {
    if (comparing) app.navigate(asBase ? { base: c.sha } : { head: c.sha });
    else app.navigate({ rev: c.sha === list[list.length - 1].sha ? null : c.sha });
  };

  const onKey = (e: React.KeyboardEvent, i: number) => {
    let next = i;
    if (e.key === "ArrowLeft") next = Math.max(0, i - 1);
    else if (e.key === "ArrowRight") next = Math.min(list.length - 1, i + 1);
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = list.length - 1;
    else return;
    e.preventDefault();
    choose(list[next], false);
    trackRef.current?.querySelectorAll<HTMLButtonElement>(".tick")[next]?.focus();
  };

  const total = commits.data?.total ?? list.length;
  return (
    <div className="ruler">
      <div className="ruler-head">
        <span>
          {total.toLocaleString()} commits{total > list.length ? `, latest ${list.length} shown` : ""}
        </span>
        {active && (
          <span className="current">
            {short(active.sha)} {active.subject}
          </span>
        )}
        <span className="hint">{comparing ? "Click sets head, shift-click sets base" : "Click a commit to travel to it"}</span>
      </div>
      <div className="ruler-track" ref={trackRef} role="group" aria-label="Commit history, oldest to newest">
        {list.map((c, i) => {
          const h = 4 + Math.round(Math.sqrt((c.files_changed ?? 1) / max) * (HEIGHT - 4));
          const cls = [
            "tick",
            (c.parents?.length ?? 0) > 1 ? "merge" : "",
            c.is_boundary ? "boundary" : "",
            i === baseIndex ? "base" : "",
            i === activeIndex ? "active" : "",
          ].join(" ");
          const label = `${short(c.sha)} ${c.subject}, ${day(c.authored_at)}, ${c.files_changed ?? "?"} files changed`;
          return (
            <button
              key={c.sha}
              className={cls}
              style={{ height: h }}
              title={label}
              aria-label={label}
              aria-pressed={i === activeIndex}
              tabIndex={i === (activeIndex >= 0 ? activeIndex : list.length - 1) ? 0 : -1}
              onClick={(e) => choose(c, e.shiftKey)}
              onKeyDown={(e) => onKey(e, i)}
            />
          );
        })}
      </div>
      <div className="ruler-foot" aria-hidden="true">
        <span>{day(list[0].authored_at)}</span>
        <span>{day(list[list.length - 1].authored_at)}</span>
      </div>
    </div>
  );
}
