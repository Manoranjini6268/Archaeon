import { useMemo } from "react";
import { short, type Commit } from "../api";

const ROW = 26;
const LANE = 14;
const PALETTE = ["#2f5d8a", "#b3402e", "#2e7d4f", "#9a6a00", "#6b4fa1", "#1f7a7a", "#a14f7a"];

interface Row {
  commit: Commit;
  lane: number;
  edges: { fromLane: number; toLane: number; color: string }[];
}

/**
 * Assigns lanes to commits listed newest-first (each commit before its parents), the way
 * `git log --graph` does: a lane is reserved for the next expected commit on that line.
 */
export function layoutLanes(commits: Commit[]): { rows: Row[]; width: number } {
  const lanes: (string | null)[] = [];
  const rows: Row[] = [];
  let maxLanes = 1;
  for (const c of commits) {
    let lane = lanes.indexOf(c.sha);
    if (lane === -1) {
      lane = lanes.indexOf(null);
      if (lane === -1) lane = lanes.push(null) - 1;
    }
    // Other lanes waiting for the same commit merge into this one.
    for (let i = 0; i < lanes.length; i++) if (i !== lane && lanes[i] === c.sha) lanes[i] = null;
    const before = [...lanes];
    const parents = c.parents ?? [];
    lanes[lane] = parents[0] ?? null;
    for (const p of parents.slice(1)) {
      if (!lanes.includes(p)) {
        const free = lanes.indexOf(null);
        if (free === -1) lanes.push(p);
        else lanes[free] = p;
      }
    }
    const edges: Row["edges"] = [];
    // Pass-through lines for lanes not involving this commit.
    before.forEach((sha, i) => {
      if (sha && i !== lane && sha !== c.sha) edges.push({ fromLane: i, toLane: lanes.indexOf(sha) === -1 ? i : lanes.indexOf(sha), color: PALETTE[i % PALETTE.length] });
    });
    for (const p of parents) {
      const to = lanes.indexOf(p);
      if (to !== -1) edges.push({ fromLane: lane, toLane: to, color: PALETTE[to % PALETTE.length] });
    }
    while (lanes.length && lanes[lanes.length - 1] === null) lanes.pop();
    maxLanes = Math.max(maxLanes, lanes.length, lane + 1);
    rows.push({ commit: c, lane, edges });
  }
  return { rows, width: maxLanes * LANE + LANE };
}

/** Commit DAG with lanes, one row per commit (custom SVG renderer). */
export function DagLanes({ commits, selected, onSelect }: { commits: Commit[]; selected: string | null; onSelect: (sha: string) => void }) {
  const { rows, width } = useMemo(() => layoutLanes(commits), [commits]);
  const x = (lane: number) => LANE / 2 + lane * LANE + 4;
  return (
    <div className="dag scroll" role="listbox" aria-label="Commit graph">
      <svg width="100%" height={rows.length * ROW} style={{ minWidth: width + 400 }}>
        {rows.map((r, i) => {
          const y = i * ROW + ROW / 2;
          return (
            <g key={r.commit.sha} className={`row-hit${selected === r.commit.sha ? " selected" : ""}`} onClick={() => onSelect(r.commit.sha)} role="option" aria-selected={selected === r.commit.sha}>
              <rect className="bg" x={0} y={i * ROW} width="100%" height={ROW} fill="transparent" />
              {r.edges.map((e, j) => (
                <path key={j} d={`M ${x(e.fromLane)} ${y} C ${x(e.fromLane)} ${y + ROW / 2}, ${x(e.toLane)} ${y + ROW / 2}, ${x(e.toLane)} ${y + ROW}`} stroke={e.color} strokeWidth={1.6} fill="none" />
              ))}
              <circle cx={x(r.lane)} cy={y} r={r.commit.parents && r.commit.parents.length > 1 ? 5 : 4} fill={r.commit.is_boundary ? "var(--panel)" : PALETTE[r.lane % PALETTE.length]} stroke={PALETTE[r.lane % PALETTE.length]} strokeWidth={1.5} strokeDasharray={r.commit.is_boundary ? "2 2" : undefined} />
              <text x={width + 8} y={y + 4} fontSize={12} fill="var(--muted)" fontFamily="var(--mono)">
                {short(r.commit.sha)}
              </text>
              <text x={width + 96} y={y + 4} fontSize={12.5} fill="var(--text)">
                {r.commit.subject.length > 90 ? r.commit.subject.slice(0, 89) + "…" : r.commit.subject}
                {r.commit.is_boundary ? "  (history boundary)" : ""}
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}
