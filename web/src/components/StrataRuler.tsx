import { useMemo, useRef, useState, type KeyboardEvent as KeyEvent, type PointerEvent as PtrEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, short, type Commit } from "../api";
import { useApp } from "../state";

const LIMIT = 400;
const HEIGHT = 40; // main lane
const BRANCH = 16; // lane for commits that reached the line through a merge

function day(iso: string) {
  return new Date(iso).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}

function stamp(iso: string) {
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

/** SHAs on the first-parent line from the newest commit: the integration line. */
function firstParentLine(newestFirst: Commit[]): Set<string> {
  const bySha = new Map(newestFirst.map((c) => [c.sha, c]));
  const line = new Set<string>();
  let c: Commit | undefined = newestFirst[0];
  while (c && !line.has(c.sha)) {
    line.add(c.sha);
    c = c.parents?.[0] ? bySha.get(c.parents[0]) : undefined;
  }
  return line;
}

/**
 * Repository history as a strip of ticks, oldest on the left. Tick height shows how
 * many files a commit changed; commits that joined through a merge hang in a lower
 * lane. Click a tick to travel to it (on Compare: click sets B, shift-click sets A),
 * drag across ticks to compare that range, hover or focus a tick for its details.
 */
export function StrataRuler() {
  const app = useApp();
  const repo = app.repo;
  const trackRef = useRef<HTMLDivElement>(null);
  const [hover, setHover] = useState<number | null>(null);
  const [drag, setDrag] = useState<{ from: number; to: number } | null>(null);
  const commits = useQuery({
    queryKey: ["commits", repo, "ruler"],
    queryFn: () => api.commits(repo!, { limit: LIMIT }),
    enabled: repo !== null,
  });

  const list: Commit[] = useMemo(() => [...(commits.data?.commits ?? [])].reverse(), [commits.data]);
  const mainLine = useMemo(() => firstParentLine(commits.data?.commits ?? []), [commits.data]);
  const max = useMemo(() => Math.max(1, ...list.map((c) => c.files_changed ?? 1)), [list]);
  const hasBranches = list.some((c) => !mainLine.has(c.sha));
  if (repo === null || list.length === 0) return null;

  const comparing = app.view === "compare";
  const activeSha = comparing ? app.head : app.rev;
  // With no revision chosen, the newest commit (HEAD) is the active one.
  const activeIndex = activeSha ? list.findIndex((c) => c.sha === activeSha || c.sha.startsWith(activeSha)) : comparing ? -1 : list.length - 1;
  const baseIndex = comparing && app.base ? list.findIndex((c) => c.sha === app.base || c.sha.startsWith(app.base!)) : -1;
  const active = activeIndex >= 0 ? list[activeIndex] : null;
  const lo = drag ? Math.min(drag.from, drag.to) : comparing && baseIndex >= 0 && activeIndex >= 0 ? Math.min(baseIndex, activeIndex) : -1;
  const hi = drag ? Math.max(drag.from, drag.to) : comparing && baseIndex >= 0 && activeIndex >= 0 ? Math.max(baseIndex, activeIndex) : -1;

  const choose = (c: Commit, asBase: boolean) => {
    if (comparing) app.navigate(asBase ? { base: c.sha } : { head: c.sha });
    else app.navigate({ rev: c.sha === list[list.length - 1].sha ? null : c.sha });
  };

  /** Index of the tick nearest to a pointer x position. */
  const indexAt = (clientX: number): number => {
    const ticks = trackRef.current?.querySelectorAll<HTMLElement>(".tick");
    if (!ticks?.length) return 0;
    let best = 0;
    let dist = Infinity;
    ticks.forEach((t, i) => {
      const r = t.getBoundingClientRect();
      const d = Math.abs(r.left + r.width / 2 - clientX);
      if (d < dist) {
        dist = d;
        best = i;
      }
    });
    return best;
  };

  const onDown = (e: PtrEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    const i = indexAt(e.clientX);
    e.currentTarget.setPointerCapture(e.pointerId);
    setDrag({ from: i, to: i });
  };
  const onMove = (e: PtrEvent<HTMLDivElement>) => {
    const i = indexAt(e.clientX);
    setHover(i);
    if (drag && i !== drag.to) setDrag({ ...drag, to: i });
  };
  const onUp = (e: PtrEvent<HTMLDivElement>) => {
    if (!drag) return;
    const { from, to } = drag;
    setDrag(null);
    if (from === to) {
      choose(list[from], e.shiftKey);
      return;
    }
    // A dragged range compares its older end (A) with its newer end (B).
    app.navigate({ view: "compare", base: list[Math.min(from, to)].sha, head: list[Math.max(from, to)].sha });
  };

  const onKey = (e: KeyEvent, i: number) => {
    let next = i;
    if (e.key === "ArrowLeft") next = Math.max(0, i - 1);
    else if (e.key === "ArrowRight") next = Math.min(list.length - 1, i + 1);
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = list.length - 1;
    else if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      choose(list[i], e.shiftKey);
      return;
    } else return;
    e.preventDefault();
    choose(list[next], false);
    setHover(next);
    trackRef.current?.querySelectorAll<HTMLButtonElement>(".tick")[next]?.focus();
  };

  const total = commits.data?.total ?? list.length;
  const shown = hover !== null ? list[hover] : null;
  // Place the card at the hovered tick's real centre; ticks are spread with space-between.
  let tipLeft = 0;
  const track = trackRef.current;
  const tick = hover !== null ? track?.querySelectorAll<HTMLElement>(".tick")[hover] : undefined;
  if (track && tick) {
    const t = track.getBoundingClientRect();
    const r = tick.getBoundingClientRect();
    tipLeft = t.width ? ((r.left + r.width / 2 - t.left) / t.width) * 100 : 0;
  }
  return (
    <div className={`ruler${hasBranches ? " lanes" : ""}`}>
      <div className="ruler-head">
        <span>
          {total.toLocaleString()} commits{total > list.length ? `, latest ${list.length} shown` : ""}
        </span>
        {active && (
          <span className="current">
            {short(active.sha)} {active.subject}
          </span>
        )}
        <span className="hint">
          {drag && drag.from !== drag.to
            ? `Release to compare ${hi - lo} commits`
            : comparing
              ? "Click sets B, shift-click sets A, drag sets both"
              : "Click to travel, drag across to compare"}
        </span>
      </div>
      <div className="ruler-frame">
        <div
          className={`ruler-track${drag ? " dragging" : ""}`}
          ref={trackRef}
          role="group"
          aria-label="Commit history, oldest to newest. Drag across ticks to compare a range."
          style={{ height: HEIGHT + (hasBranches ? BRANCH + 4 : 0) }}
          onPointerDown={onDown}
          onPointerMove={onMove}
          onPointerUp={onUp}
          onPointerCancel={() => setDrag(null)}
          onPointerLeave={() => !drag && setHover(null)}
        >
          {list.map((c, i) => {
            const side = !mainLine.has(c.sha);
            const scale = Math.sqrt((c.files_changed ?? 1) / max);
            const h = side ? 3 + Math.round(scale * (BRANCH - 3)) : 4 + Math.round(scale * (HEIGHT - 4));
            const cls = [
              "tick",
              side ? "side" : "",
              (c.parents?.length ?? 0) > 1 ? "merge" : "",
              c.is_boundary ? "boundary" : "",
              i === baseIndex ? "base" : "",
              i === activeIndex ? "active" : "",
              i >= lo && i <= hi && lo !== hi ? "inrange" : "",
            ].join(" ");
            const label = `${short(c.sha)} ${c.subject}, ${day(c.authored_at)}, ${c.files_changed ?? "?"} files changed${side ? ", on a merged branch" : ""}`;
            return (
              <button
                key={c.sha}
                className={cls}
                aria-label={label}
                aria-pressed={i === activeIndex}
                tabIndex={i === (activeIndex >= 0 ? activeIndex : list.length - 1) ? 0 : -1}
                onKeyDown={(e) => onKey(e, i)}
                onFocus={() => setHover(i)}
                onBlur={() => setHover(null)}
              >
                <span className="bar" style={{ height: h }} />
              </button>
            );
          })}
        </div>
        {shown && !(drag && drag.from !== drag.to) && (
          <div className={`ruler-tip${tipLeft > 70 ? " flip" : tipLeft < 15 ? " start" : ""}`} style={{ left: `${tipLeft}%` }} role="tooltip">
            <div className="mono">
              <span className="sha">{short(shown.sha)}</span> · {stamp(shown.authored_at)}
            </div>
            <div className="tip-subject">{shown.subject}</div>
            <div className="mono muted">
              {shown.files_changed ?? "?"} files changed
              {(shown.parents?.length ?? 0) > 1 ? " · merge" : ""}
              {!mainLine.has(shown.sha) ? " · merged branch" : ""}
              {shown.is_boundary ? " · history boundary" : ""}
            </div>
            {shown.author_name && <div className="muted">{shown.author_name}</div>}
          </div>
        )}
      </div>
      <div className="ruler-foot" aria-hidden="true">
        <span>{day(list[0].authored_at)}</span>
        {hasBranches && <span className="lane-key">upper lane: first-parent line · lower lane: merged branches</span>}
        <span>{day(list[list.length - 1].authored_at)}</span>
      </div>
    </div>
  );
}
