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

/** The drawing and measuring tools of the side rail (the ones the estimator always had). */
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

export interface RailAction {
  id: string;
  label: string;
  key?: string;
  icon: IconName;
  hint: string;
  on?: boolean;
  disabled?: boolean;
  run: () => void;
}

export interface RailGroup {
  name: string;
  actions: RailAction[];
}

/**
 * The side rail: the gallery, the drawing and measuring tools the estimator always had, and the extras (straight
 * lines, double trace, the panel, shortcuts). One column; it scrolls up and down on a short screen.
 */
export default function ToolRail({ tool, onChoose, disabled, galleryOpen, onGallery, after = [] }: {
  tool: Tool; onChoose: (t: Tool) => void; disabled?: Partial<Record<Tool, boolean>>;
  galleryOpen: boolean; onGallery: () => void; after?: RailGroup[];
}) {
  return (
    <nav className="toolrail" aria-label="Tools">
      <div className="rail-group">
        <button type="button" className={`rail-btn ${galleryOpen ? "on" : ""}`} aria-pressed={galleryOpen} onClick={onGallery}
          aria-label="Gallery of all plans" data-tip="Gallery · all plans" title="See all the plans and open one">
          <Icon name="sheets" size={19} />
        </button>
      </div>
      {TOOL_GROUPS.map((g) => (
        <div key={g.name} className="rail-group" role="group" aria-label={g.name}>
          {g.tools.map((t) => (
            <button key={t.id} type="button" className={`rail-btn ${tool === t.id ? "on" : ""}`} aria-pressed={tool === t.id}
              disabled={disabled?.[t.id]} onClick={() => onChoose(t.id)} aria-label={`${t.label} (${t.key.toUpperCase()})`}
              data-tip={`${t.label}  ·  ${t.key.toUpperCase()}`} title={t.hint}>
              <Icon name={t.icon} size={19} />
            </button>
          ))}
        </div>
      ))}
      {after.map((g) => (
        <div key={g.name} className="rail-group" role="group" aria-label={g.name}>
          {g.actions.map((a) => (
            <button key={a.id} type="button" className={`rail-btn ${a.on ? "on" : ""}`} aria-pressed={a.on === undefined ? undefined : a.on}
              disabled={a.disabled} onClick={a.run} aria-label={a.key ? `${a.label} (${a.key})` : a.label}
              data-tip={a.key ? `${a.label}  ·  ${a.key}` : a.label} title={a.hint}>
              <Icon name={a.icon} size={19} />
            </button>
          ))}
        </div>
      ))}
    </nav>
  );
}
