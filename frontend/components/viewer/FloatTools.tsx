"use client";

import Icon, { type IconName } from "@/components/layout/Icon";
import type { Tool } from "./Viewer";

interface Item { id: string; label: string; icon: IconName; on?: boolean; disabled?: boolean; hint: string; run: () => void }

/**
 * The strip of tools floating at the right edge of the plan: layers, overlay, markup colour, fit the sheet, zoom window,
 * pen and highlighter. Each one is a shortcut to something the app already does.
 */
export default function FloatTools({ tool, onTool, layersOpen, onLayers, overlayOn, onOverlay, colour, onColour, onFit }: {
  tool: Tool; onTool: (t: Tool) => void;
  layersOpen: boolean; onLayers: () => void;
  overlayOn: boolean; onOverlay: () => void;
  colour: string; onColour: () => void;
  onFit: () => void;
}) {
  const items: Item[] = [
    { id: "layers", label: "Layers", icon: "layers", on: layersOpen, run: onLayers, hint: "Show or hide the list of layers" },
    { id: "overlay", label: "Overlay", icon: "record", on: overlayOn, run: onOverlay, hint: "Draw another plan under this one. Only shown here; nothing is changed." },
    { id: "colour", label: "Markup colour", icon: "paint", run: onColour, hint: "Colour of the pen, highlighter and notes: click for the next one" },
    { id: "fit", label: "Fit the sheet", icon: "expand", run: onFit, hint: "Show the whole sheet" },
    { id: "zoom", label: "Zoom window", icon: "fill", on: tool === "zoom", run: () => onTool(tool === "zoom" ? "select" : "zoom"), hint: "Click to zoom in, Alt+click to zoom out (Z)" },
    { id: "pen", label: "Pen", icon: "pen", on: tool === "pen", run: () => onTool(tool === "pen" ? "select" : "pen"), hint: "Draw a free line on the plan (U)" },
    { id: "highlight", label: "Highlighter", icon: "highlight", on: tool === "highlight", run: () => onTool(tool === "highlight" ? "select" : "highlight"), hint: "Highlight a rectangle of the plan (Y)" },
  ];
  return (
    <div className="ft" role="toolbar" aria-label="Plan tools" aria-orientation="vertical">
      {items.map((it) => (
        <button key={it.id} type="button" className={it.on ? "on" : ""} aria-pressed={it.on} disabled={it.disabled} onClick={it.run} title={it.hint} aria-label={it.label}>
          {it.id === "colour" ? <i className="ft-swatch" style={{ background: colour }} /> : <Icon name={it.icon} size={18} />}
        </button>
      ))}
    </div>
  );
}
