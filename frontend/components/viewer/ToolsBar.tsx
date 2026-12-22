"use client";

import { useEffect, useRef, useState } from "react";
import Icon, { type IconName } from "@/components/layout/Icon";
import { SCALE_PRESETS } from "@/lib/geometry";
import { getTradeStudioConfig } from "@/lib/trades";
import type { Trade } from "@/lib/types";
import type { Tool } from "./Viewer";

interface ToolButton { id: Tool; label: string; key: string; icon: IconName; hint: string }

const SELECT_TOOLS: ToolButton[] = [
  { id: "select", label: "Select", key: "V", icon: "select", hint: "Click a wall or area to select it. Drag its corners to reshape it." },
  { id: "zoom", label: "Zoom window", key: "Z", icon: "zoom", hint: "Click to zoom in, Alt+click to zoom out" },
  { id: "cutout", label: "Cutout", key: "X", icon: "cutout", hint: "Cut a hole (shaft, column) out of the selected area" },
  { id: "calibrate", label: "Set scale", key: "K", icon: "calibrate", hint: "Click two ends of a known length to set the scale" },
];
const ANNOTATE_TOOLS: ToolButton[] = [
  { id: "note", label: "Note", key: "N", icon: "chat", hint: "Click where the note goes, then type it" },
  { id: "pen", label: "Pen", key: "U", icon: "pen", hint: "Draw a free line on the plan; double-click to finish" },
  { id: "highlight", label: "Highlighter", key: "Y", icon: "highlight", hint: "Highlight a rectangle: click two opposite corners" },
];
const MAIN: (ToolButton | "angle")[] = [
  { id: "pan", label: "Pan", key: "H", icon: "pan", hint: "Drag to move around the sheet (or hold Space)" },
  { id: "measure", label: "Measure", key: "M", icon: "ruler", hint: "Click two points to see the distance. Nothing is saved." },
  { id: "rect", label: "Area", key: "R", icon: "rect", hint: "Click two opposite corners to measure a rectangular area" },
  { id: "count", label: "Count", key: "C", icon: "count", hint: "Click each item to count it (doors, fixtures)" },
  { id: "linear", label: "Length", key: "L", icon: "segment", hint: "Trace a wall corner to corner; double-click to finish. Its length is counted." },
  "angle",
  { id: "segment", label: "Perimeter", key: "G", icon: "perimeter", hint: "Click along an edge, double-click to finish. The length is kept on the plan." },
  { id: "area", label: "Polygon", key: "A", icon: "area", hint: "Click the corners of any area; double-click to close" },
];

type Menu = "select" | "annotate" | "scale" | null;

/**
 * The tools bar under the plan bar: the drawing and measuring tools, the two automatic ones, the drawing aids
 * (snap, grid, straight lines, corner snap), the scale and full screen.
 */
export default function ToolsBar({ trade = "drywall", tool, onChoose, locked, ortho, onOrtho, snapPoints, onSnapPoints, grid, onGrid, snapGrid, onSnapGrid,
  onAutoCount, autoCountDisabled, scaleText, presetValue, onPreset, onVerify, verifyDisabled }: {
  trade?: Trade;
  tool: Tool; onChoose: (t: Tool) => void; locked: boolean;
  ortho: boolean; onOrtho: () => void;
  snapPoints: boolean; onSnapPoints: () => void;
  grid: boolean; onGrid: () => void;
  snapGrid: boolean; onSnapGrid: () => void;
  onAutoCount: () => void; autoCountDisabled: boolean;
  scaleText: string; presetValue: string; onPreset: (label: string) => void; onVerify: () => void; verifyDisabled: boolean;
}) {
  const [open, setOpen] = useState<Menu>(null);
  const [full, setFull] = useState(false);
  const root = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const sync = () => setFull(!!document.fullscreenElement);
    document.addEventListener("fullscreenchange", sync);
    return () => document.removeEventListener("fullscreenchange", sync);
  }, []);

  useEffect(() => {
    if (!open) return;
    const away = (e: PointerEvent) => { if (!root.current?.contains(e.target as Node)) setOpen(null); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(null); };
    window.addEventListener("pointerdown", away);
    window.addEventListener("keydown", esc);
    return () => { window.removeEventListener("pointerdown", away); window.removeEventListener("keydown", esc); };
  }, [open]);

  const pick = (t: Tool) => { setOpen(null); onChoose(t); };
  const toggle = (m: Menu) => setOpen((v) => (v === m ? null : m));
  const overrides = getTradeStudioConfig(trade).toolOverrides;
  const apply = (list: ToolButton[]): ToolButton[] => list.map((t) => (overrides[t.id] ? { ...t, ...overrides[t.id] } : t));
  const selectTools = apply(SELECT_TOOLS);
  const annotateTools = apply(ANNOTATE_TOOLS);
  const mainTools = MAIN.map((t) => (t === "angle" ? t : overrides[t.id] ? { ...t, ...overrides[t.id] } : t));
  const selectTool = selectTools.find((t) => t.id === tool) || selectTools[0];
  const selectOn = selectTools.some((t) => t.id === tool);
  const annotateOn = annotateTools.some((t) => t.id === tool);
  const fullScreen = () => {
    if (document.fullscreenElement) void document.exitFullscreen();
    else void document.documentElement.requestFullscreen?.();
  };

  const menuItems = (list: ToolButton[]) => list.map((t) => (
    <button key={t.id} type="button" role="menuitemradio" aria-checked={tool === t.id} title={t.hint}
      disabled={locked && t.id === "calibrate"} onClick={() => pick(t.id)}>
      <Icon name={t.icon} size={15} /><span>{t.label}</span><kbd>{t.key}</kbd>
    </button>
  ));
  const aid = (label: string, icon: IconName, on: boolean, run: () => void, hint: string) => (
    <button type="button" className={`tb-btn tb-aid ${on ? "aid-on" : ""}`} aria-pressed={on} onClick={run} title={hint}>
      <Icon name={icon} size={15} /><span>{label}</span>
    </button>
  );

  return (
    <div className="tb" ref={root} role="toolbar" aria-label="Tools">
      <div className="tb-menu">
        <button type="button" className={`tb-select ${selectOn ? "on" : ""}`} aria-haspopup="menu" aria-expanded={open === "select"}
          onClick={() => toggle("select")} title={selectTool.hint}>
          <Icon name={selectTool.icon} size={15} /><span>{selectTool.label}</span><i className="mb-chev" aria-hidden="true" />
        </button>
        {open === "select" && <div className="tb-pop" role="menu">{menuItems(selectTools)}</div>}
      </div>

      {mainTools.map((t) => t === "angle" ? (
        <button key="angle" type="button" className={`tb-btn ${tool === "angle" ? "on" : ""}`} aria-pressed={tool === "angle"}
          onClick={() => onChoose("angle")} title={overrides.angle?.hint || "Click the end of one line, the corner, then the end of the other line to read the angle (J)"}>
          <Icon name="angle" size={15} /><span>{overrides.angle?.label || "Angle"}</span>
        </button>
      ) : (
        <button key={t.id} type="button" className={`tb-btn ${tool === t.id ? "on" : ""}`} aria-pressed={tool === t.id}
          onClick={() => onChoose(t.id)} title={`${t.hint} (${t.key})`}>
          <Icon name={t.icon} size={15} /><span>{t.label}</span>
        </button>
      ))}

      <div className="tb-menu">
        <button type="button" className={`tb-btn ${annotateOn ? "on" : ""}`} aria-haspopup="menu" aria-expanded={open === "annotate"}
          onClick={() => toggle("annotate")} title="Notes, pen and highlighter on the plan">
          <Icon name="annotate" size={15} /><span>Annotate</span>
        </button>
        {open === "annotate" && <div className="tb-pop" role="menu">{menuItems(annotateTools)}</div>}
      </div>

      <span className="tb-sep" aria-hidden="true" />
      <button type="button" className={`tb-ai ${tool === "fill" ? "on" : ""}`} aria-pressed={tool === "fill"} onClick={() => onChoose("fill")}
        title={trade === "roofing" ? "Click inside a closed roof boundary to fill and measure roof area (F)" : "Click inside a closed room: its floor is filled and measured (F)"}>
        <Icon name="fill" size={15} /><span>One-Click Area</span><Icon name="sparkle" size={13} className="tb-spark" />
      </button>
      <button type="button" className="tb-ai" disabled={autoCountDisabled} onClick={onAutoCount}
        title={trade === "roofing"
          ? "Detect roof planes, drains/scuppers, slopes, and assemblies with Jev"
          : (autoCountDisabled ? "Verify the scale first, then the wall tags can be found and counted" : "Find and count the printed wall tags of this plan again")}>
        <Icon name="count" size={15} /><span>{trade === "roofing" ? "Auto Detect" : "Auto Count"}</span><Icon name="sparkle" size={13} className="tb-spark" />
      </button>

      <span className="tb-gap" />
      {aid("Snap", "magnet", snapGrid, onSnapGrid, "Snap new points to the grid")}
      {aid("Grid", "grid", grid, onGrid, "Show a grid on the sheet (every 5 ft once the scale is set)")}
      {aid("Ortho", "ortho", ortho, onOrtho, "Straight lines only: every segment is horizontal or vertical (O, or hold Shift)")}
      {aid("OSnap", "osnap", snapPoints, onSnapPoints, "Snap to the corners of what is already drawn")}

      <div className="tb-menu">
        <button type="button" className="tb-scale" aria-haspopup="menu" aria-expanded={open === "scale"} onClick={() => toggle("scale")}
          disabled={locked} title="The scale of this plan">
          <span>Scale: {scaleText}</span><i className="mb-chev" aria-hidden="true" />
        </button>
        {open === "scale" && (
          <div className="tb-pop tb-pop-right tb-scales" role="menu">
            {SCALE_PRESETS.map((p) => (
              <button key={p.label} type="button" role="menuitemradio" aria-checked={presetValue === p.label}
                onClick={() => { setOpen(null); onPreset(p.label); }}>
                <span>{p.label}</span>{presetValue === p.label && <Icon name="check" size={14} />}
              </button>
            ))}
            <hr />
            <button type="button" role="menuitem" onClick={() => pick("calibrate")}><Icon name="calibrate" size={15} /><span>Calibrate (K)</span></button>
            <button type="button" role="menuitem" disabled={verifyDisabled} onClick={() => { setOpen(null); onVerify(); }}>
              <Icon name="check" size={15} /><span>Verify scale</span>
            </button>
          </div>
        )}
      </div>
      <button type="button" className="tb-btn tb-square" onClick={fullScreen} aria-pressed={full}
        title={full ? "Leave full screen" : "Full screen"} aria-label={full ? "Leave full screen" : "Full screen"}>
        <Icon name="expand" size={15} />
      </button>
    </div>
  );
}
