"use client";

import Icon, { type IconName } from "@/components/layout/Icon";
import type { Tool } from "./Viewer";

export interface ToolDef {
  id: Tool;
  label: string;
  key: string;
  icon: IconName;
  hint: string;
}

/** Every drawing and measuring tool, with its key. The dock shows the everyday ones; the measuring ones are in the top bar. */
export const TOOL_GROUPS: { name: string; tools: ToolDef[] }[] = [
  { name: "Select", tools: [
    { id: "select", label: "Select", key: "v", icon: "select", hint: "Click a wall or area to select it. Drag its corners to resize or reshape." },
  ] },
  { name: "Shapes", tools: [
    { id: "rect", label: "Rectangle area", key: "r", icon: "rect", hint: "Click two opposite corners to measure a rectangular area" },
    { id: "area", label: "Polygon area", key: "a", icon: "area", hint: "Click the corners of any area; double-click to close" },
    { id: "fill", label: "Fill floor", key: "f", icon: "fill", hint: "Click inside a closed room to fill and measure its floor" },
  ] },
  { name: "Draw", tools: [
    { id: "linear", label: "Wall", key: "l", icon: "wall", hint: "Trace a wall corner to corner; double-click to finish" },
    { id: "count", label: "Count", key: "c", icon: "count", hint: "Click each item to count it (doors, fixtures)" },
  ] },
  { name: "Modify", tools: [
    { id: "cutout", label: "Cutout", key: "x", icon: "cutout", hint: "Cut a hole (shaft, column) out of the selected area" },
  ] },
  { name: "Measure", tools: [
    { id: "measure", label: "Ruler", key: "m", icon: "measure", hint: "Click two points to see the distance; nothing is saved" },
    { id: "calibrate", label: "Set scale", key: "k", icon: "calibrate", hint: "Click two ends of a known length to set the scale" },
  ] },
  { name: "View", tools: [
    { id: "pan", label: "Hand", key: "h", icon: "pan", hint: "Drag to move around the sheet (or hold Space)" },
    { id: "zoom", label: "Zoom", key: "z", icon: "zoom", hint: "Click to zoom in, Alt+click to zoom out" },
  ] },
];

export const ALL_TOOLS: ToolDef[] = TOOL_GROUPS.flatMap((g) => g.tools);

/** A measured line that is saved with the plan (its key is handled by the page, with the markup keys). */
const SEGMENT: ToolDef = { id: "segment", label: "Measure length", key: "g", icon: "segment", hint: "Measure a line and keep it: click corner to corner, double-click to finish" };
const DOCK: Tool[][] = [["select", "pan"], ["linear", "rect", "area", "fill", "count", "cutout"], ["measure", "segment", "calibrate"], ["zoom"]];

/**
 * The floating glass dock on the left of the plan: the gallery on top, then only the tools used all the time. While the
 * gallery is open the dock slides away and the gallery takes its place.
 */
export default function ToolRail({ tool, onChoose, locked, away, onGallery, onZoom }: {
  tool: Tool; onChoose: (t: Tool) => void; locked: boolean; away: boolean; onGallery: () => void; onZoom: (factor: number) => void;
}) {
  let order = 0;
  const at = () => ({ "--i": order++ }) as React.CSSProperties;
  return (
    <nav className={`toolrail ${away ? "away" : ""}`} aria-label="Tools">
      <div className="rail-group">
        <button type="button" className="rail-btn rail-gallery" style={at()} onClick={onGallery}
          aria-label="Gallery of all plans" data-tip="Gallery · all plans" title="See all the plans and open one">
          <Icon name="sheets" size={19} />
        </button>
      </div>
      {DOCK.map((group, g) => (
        <div key={g} className="rail-group" role="group">
          {group.map((id) => {
            const t = id === "segment" ? SEGMENT : ALL_TOOLS.find((x) => x.id === id)!;
            return (
              <button key={t.id} type="button" className={`rail-btn ${tool === t.id ? "on" : ""}`} style={at()} aria-pressed={tool === t.id}
                disabled={locked && t.id === "calibrate"} onClick={() => onChoose(t.id)} aria-label={`${t.label} (${t.key.toUpperCase()})`}
                data-tip={`${t.label}  ·  ${t.key.toUpperCase()}`} title={t.hint}>
                <Icon name={t.icon} size={19} />
              </button>
            );
          })}
          {g === DOCK.length - 1 && ([["plus", "Zoom in", "+", 1.25], ["minus", "Zoom out", "-", 0.8]] as const).map(([icon, label, key, factor]) => (
            <button key={label} type="button" className="rail-btn" style={at()} onClick={() => onZoom(factor)}
              aria-label={`${label} (${key})`} data-tip={`${label}  ·  ${key}`} title={label}>
              <Icon name={icon} size={19} />
            </button>
          ))}
        </div>
      ))}
    </nav>
  );
}

/** The small bar at the bottom right of the plan: zoom window, gallery, zoom in, fit, zoom out. */
export function ZoomBar({ zooming, onZoomTool, onGallery, onZoom, onFit }: {
  zooming: boolean; onZoomTool: () => void; onGallery: () => void; onZoom: (factor: number) => void; onFit: () => void;
}) {
  const button = (icon: IconName, label: string, run: () => void, on?: boolean) => (
    <button type="button" className={on ? "on" : ""} onClick={run} title={label} aria-label={label}><Icon name={icon} size={17} /></button>
  );
  return (
    <div className="zoombar" role="group" aria-label="View">
      {button("zoom", "Zoom tool", onZoomTool, zooming)}
      {button("sheets", "All plans", onGallery)}
      {button("plus", "Zoom in", () => onZoom(1.25))}
      {button("fit", "Fit the sheet", onFit)}
      {button("minus", "Zoom out", () => onZoom(0.8))}
    </div>
  );
}
