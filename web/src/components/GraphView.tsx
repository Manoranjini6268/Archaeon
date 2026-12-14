import { useEffect, useRef, useState } from "react";
import cytoscape from "cytoscape";
import type { Graph } from "../api";

function cssVar(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || "#888";
}

/** Changes whenever the effective colour theme changes, so canvas colours can be re-read. */
function useThemeVersion(): number {
  const [version, setVersion] = useState(0);
  useEffect(() => {
    const bump = () => setVersion((v) => v + 1);
    const observer = new MutationObserver(bump);
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    media.addEventListener("change", bump);
    return () => {
      observer.disconnect();
      media.removeEventListener("change", bump);
    };
  }, []);
  return version;
}

/** Dependency neighbourhood rendered with Cytoscape (breadth-first layout from the root). */
export function GraphView({ graph, onSelect, tall }: { graph: Graph; onSelect?: (versionId: number) => void; tall?: boolean }) {
  const host = useRef<HTMLDivElement>(null);
  const themeVersion = useThemeVersion();
  useEffect(() => {
    if (!host.current) return;
    const accent = cssVar("--accent");
    const text = cssVar("--text");
    const muted = cssVar("--muted");
    const panel = cssVar("--panel");
    const uncertain = cssVar("--uncertain");
    const moved = cssVar("--moved");
    const cy = cytoscape({
      container: host.current,
      elements: [
        ...graph.nodes.map((n) => ({ data: { id: n.id, label: n.label, type: n.type, vid: n.version_id ?? null, root: n.id === graph.root ? 1 : 0 } })),
        ...graph.edges
          .filter((e) => graph.nodes.some((n) => n.id === e.source) && graph.nodes.some((n) => n.id === e.target))
          .map((e, i) => ({ data: { id: `e${i}`, source: e.source, target: e.target, type: e.type, resolved: e.resolved ? 1 : 0 } })),
      ],
      style: [
        // Rectangular nodes and right-angled links, like a drafting diagram.
        { selector: "node", style: { label: "data(label)", "font-size": 10, "font-family": "IBM Plex Mono, monospace", color: text, shape: "rectangle", "background-color": panel, "border-width": 1.5, "border-color": accent, width: 12, height: 12, "text-valign": "bottom", "text-margin-y": 4 } },
        { selector: "node[type = 'module']", style: { "border-color": muted, "background-color": muted } },
        { selector: "node[type = 'unresolved']", style: { "border-style": "dashed", "border-color": uncertain, "background-color": panel } },
        { selector: "node[root = 1]", style: { width: 18, height: 18, "background-color": accent, "border-color": text, "border-width": 2 } },
        { selector: "edge", style: { width: 1.2, "line-color": muted, "target-arrow-color": muted, "target-arrow-shape": "triangle", "curve-style": "taxi", "taxi-direction": "downward", "taxi-turn": "50%", "arrow-scale": 0.7 } },
        { selector: "edge[resolved = 0]", style: { "line-style": "dashed", "line-color": uncertain, "target-arrow-color": uncertain } },
        { selector: "edge[type = 'imports']", style: { "line-color": moved, "target-arrow-color": moved } },
      ],
      layout: graph.root
        ? { name: "breadthfirst", roots: [graph.root], directed: true, spacingFactor: 1.1, padding: 10 }
        : { name: "cose", animate: false, padding: 10 },
      wheelSensitivity: 0.3,
      minZoom: 0.2,
      maxZoom: 3,
    });
    // fit() zooms a one- or two-node graph until it fills the panel; keep labels readable.
    if (cy.zoom() > 1.2) {
      cy.zoom(1.2);
      cy.center();
    }
    cy.on("tap", "node", (evt) => {
      const vid = evt.target.data("vid");
      if (vid && onSelect) onSelect(Number(vid));
    });
    return () => cy.destroy();
  }, [graph, onSelect, themeVersion]);
  return <div className={`graph-host${tall ? " tall" : ""}`} ref={host} role="img" aria-label="Dependency graph" />;
}
