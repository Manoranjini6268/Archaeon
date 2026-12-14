import { useMemo } from "react";
import { short, type Commit } from "../api";

const ROW = 28;
const LANE = 14;
// Lane colours follow the theme: the first lane is the integration line in ochre.
const PALETTE = ["var(--accent)", "var(--moved)", "var(--add)", "var(--uncertain)", "var(--del)", "var(--muted)"];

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

function shortDate(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { month: "short", day: "numeric", year: "numeric", hour: "2-digit", minute: "2-digit" });
}

/**
 * Commit table with the lane graph drawn in its first column: one row per commit with
 * graph node, short SHA, message, date and number of changed files.
 */
export function DagLanes({ commits, selected, onSelect }: { commits: Commit[]; selected: string | null; onSelect: (sha: string) => void }) {
  const { rows, width } = useMemo(() => layoutLanes(commits), [commits]);
  const x = (lane: number) => LANE / 2 + lane * LANE + 4;
  const graphW = Math.max(width + 8, 36);
  const cols = { gridTemplateColumns: `${graphW}px 96px minmax(0, 1fr) 150px 52px` };
  return (
    <div className="ctable" role="listbox" aria-label="Commits">
      <div className="ctable-head" style={cols} aria-hidden="true">
        <span>Graph</span>
        <span>Commit</span>
        <span>Message</span>
        <span>Date</span>
        <span className="num">Files</span>
      </div>
      <div className="ctable-body">
        <svg className="lanes" width={graphW} height={rows.length * ROW} aria-hidden="true">
          {rows.map((r, i) => {
            const y = i * ROW + ROW / 2;
            const color = PALETTE[r.lane % PALETTE.length];
            const merge = (r.commit.parents?.length ?? 0) > 1;
            return (
              <g key={r.commit.sha}>
                {r.edges.map((e, j) => (
                  <path key={j} d={`M ${x(e.fromLane)} ${y} C ${x(e.fromLane)} ${y + ROW / 2}, ${x(e.toLane)} ${y + ROW / 2}, ${x(e.toLane)} ${y + ROW}`} style={{ stroke: e.color }} strokeWidth={1.5} fill="none" />
                ))}
                {/* square nodes; merges hollow, history boundaries dashed */}
                <rect
                  x={x(r.lane) - 4}
                  y={y - 4}
                  width={8}
                  height={8}
                  style={{ fill: merge || r.commit.is_boundary ? "var(--panel)" : color, stroke: color }}
                  strokeWidth={1.5}
                  strokeDasharray={r.commit.is_boundary ? "2 2" : undefined}
                />
              </g>
            );
          })}
        </svg>
        {rows.map((r) => (
          <div
            key={r.commit.sha}
            role="option"
            aria-selected={selected === r.commit.sha}
            className={`crow${selected === r.commit.sha ? " selected" : ""}`}
            style={{ ...cols, height: ROW }}
            onClick={() => onSelect(r.commit.sha)}
          >
            <span />
            <span className="mono sha">{short(r.commit.sha)}</span>
            <span className="subject" title={r.commit.subject}>
              {r.commit.subject}
              {r.commit.is_boundary && <span className="muted"> · history boundary</span>}
            </span>
            <span className="mono muted">{shortDate(r.commit.authored_at)}</span>
            <span className="mono num">{r.commit.files_changed ?? ""}</span>
          </div>
        ))}
      </div>
    </div>
  );
}
