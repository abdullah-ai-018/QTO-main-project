import type { IconName } from "@/components/layout/Icon";
import type { Tool } from "./Viewer";

export interface ToolDef {
  id: Tool;
  label: string;
  key: string;
  icon: IconName;
  hint: string;
}

/** Every drawing and measuring tool, with its key (the tools bar shows them; the shortcuts and the help list read this). */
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
    { id: "angle", label: "Angle", key: "j", icon: "angle", hint: "Click the end of one line, the corner, then the end of the other line to read the angle" },
    { id: "calibrate", label: "Set scale", key: "k", icon: "calibrate", hint: "Click two ends of a known length to set the scale" },
  ] },
  { name: "View", tools: [
    { id: "pan", label: "Hand", key: "h", icon: "pan", hint: "Drag to move around the sheet (or hold Space)" },
    { id: "zoom", label: "Zoom", key: "z", icon: "zoom", hint: "Click to zoom in, Alt+click to zoom out" },
  ] },
];

export const ALL_TOOLS: ToolDef[] = TOOL_GROUPS.flatMap((g) => g.tools);
