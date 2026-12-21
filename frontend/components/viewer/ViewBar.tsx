"use client";

import { useEffect, useRef, useState } from "react";
import Icon from "@/components/layout/Icon";
import type { Tool } from "./Viewer";

const PRESETS = [25, 50, 75, 100, 150, 200, 400];

/**
 * The bar at the bottom middle of the plan: previous and next plan, select, hand, zoom window, the zoom (a list of percents),
 * zoom out and in, fit the sheet, the gallery of all plans, then Comment, Erase and Resize.
 */
export default function ViewBar({ tool, onTool, index, count, onPrev, onNext, percent, onZoomTo, onZoomBy, onFit, onGallery, canAct, onComment, onErase, onResize }: {
  tool: Tool; onTool: (t: Tool) => void;
  index: number; count: number; onPrev: () => void; onNext: () => void;
  percent: number; onZoomTo: (percent: number) => void; onZoomBy: (factor: number) => void;
  onFit: () => void; onGallery: () => void;
  /** Something is selected, so it can be erased or resized. */
  canAct: boolean; onComment: () => void; onErase: () => void; onResize: () => void;
}) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const away = (e: PointerEvent) => { if (!root.current?.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    window.addEventListener("pointerdown", away);
    window.addEventListener("keydown", esc);
    return () => { window.removeEventListener("pointerdown", away); window.removeEventListener("keydown", esc); };
  }, [open]);

  return (
    <div className="vb" role="group" aria-label="View" ref={root}>
      <div className="vb-pager">
        <button type="button" disabled={index <= 0} onClick={onPrev} aria-label="Previous plan" title="Previous plan"><Icon name="back" size={15} /></button>
        <span><b>{index + 1}</b> / {count || 1}</span>
        <button type="button" disabled={index < 0 || index >= count - 1} onClick={onNext} aria-label="Next plan" title="Next plan"><Icon name="next" size={15} /></button>
      </div>
      <button type="button" className={`vb-btn ${tool === "select" ? "on" : ""}`} aria-pressed={tool === "select"} onClick={() => onTool("select")}
        title="Select: click a wall or area to select and edit it (V)" aria-label="Select"><Icon name="select" size={17} /></button>
      <button type="button" className={`vb-btn ${tool === "pan" ? "on" : ""}`} aria-pressed={tool === "pan"} onClick={() => onTool(tool === "pan" ? "select" : "pan")}
        title="Hand: drag to move around the sheet (H, or hold Space)" aria-label="Hand"><Icon name="pan" size={17} /></button>
      <button type="button" className={`vb-btn ${tool === "zoom" ? "on" : ""}`} aria-pressed={tool === "zoom"} onClick={() => onTool(tool === "zoom" ? "select" : "zoom")}
        title="Zoom window: click to zoom in, Alt+click to zoom out (Z)" aria-label="Zoom window"><Icon name="search" size={17} /></button>
      <div className="vb-menu">
        <button type="button" className="vb-pct" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen((v) => !v)} title="Zoom">
          <span>{percent}%</span><i className="mb-chev" aria-hidden="true" />
        </button>
        {open && (
          <div className="vb-pop" role="menu">
            {PRESETS.map((p) => (
              <button key={p} type="button" role="menuitem" onClick={() => { setOpen(false); onZoomTo(p); }}>{p}%</button>
            ))}
            <hr />
            <button type="button" role="menuitem" onClick={() => { setOpen(false); onFit(); }}>Fit the sheet</button>
          </div>
        )}
      </div>
      <button type="button" className="vb-btn" onClick={() => onZoomBy(0.8)} title="Zoom out (-)" aria-label="Zoom out"><Icon name="minus" size={17} /></button>
      <button type="button" className="vb-btn" onClick={() => onZoomBy(1.25)} title="Zoom in (+)" aria-label="Zoom in"><Icon name="plus" size={17} /></button>
      <button type="button" className="vb-btn vb-box" onClick={onFit} title="Fit the sheet (0)" aria-label="Fit the sheet"><Icon name="fit" size={17} /></button>
      <button type="button" className="vb-btn vb-box" onClick={onGallery} title="All plans" aria-label="All plans"><Icon name="sheets" size={17} /></button>
      <span className="vb-sep" aria-hidden="true" />
      <button type="button" className="vb-act" onClick={onComment} title="Put a note on the plan: click where it goes, then type it (N)"><Icon name="chat" size={15} />Comment</button>
      <button type="button" className="vb-act" disabled={!canAct} onClick={onErase}
        title={canAct ? "Delete the selected wall, area or markup (Undo brings it back)" : "Select something on the plan first"}><Icon name="trash" size={15} />Erase</button>
      <button type="button" className="vb-act" disabled={!canAct} onClick={onResize}
        title={canAct ? "Resize the selected wall or area to a percent" : "Select a wall or area first"}><Icon name="resize" size={15} />Resize</button>
    </div>
  );
}
