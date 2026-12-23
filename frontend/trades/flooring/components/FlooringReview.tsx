"use client";

import { Fragment } from "react";
import { polygonArea, polylineLength } from "@/lib/geometry";
import type { Classification, Point, TakeoffItem } from "@/lib/types";

export interface ProposedRoom {
  index: number; number: string; name: string; kind: "restroom" | "locker" | "other"; points: Point[];
  area_sf: number; perimeter_lf: number; door_width_lf: number; door_count: number;
  floor: string; floor_text: string; floor_key: string; floor_source: "plan" | "default" | "none";
  base: string; base_source: "plan" | "default" | "none"; wall: string; confidence: number; flags: string[];
}

export interface Analysis {
  rooms: ProposedRoom[];
  unplaced_labels: string[];
  warnings: string[];
  scheduled_rooms: number;
  /** What each page of the PDF was recognised as (1-based page numbers). */
  finish_pages?: { page: number; kinds: string[]; title: string }[];
}

/** The pages that are finish plans, when the set has some and this page is not one of them; otherwise none. */
export function finishPlanElsewhere(analysis: Analysis, pageIndex: number): number[] {
  const plans = (analysis.finish_pages || []).filter((p) => p.kinds.includes("finish_plan")).map((p) => p.page);
  return plans.includes(pageIndex + 1) ? [] : plans;
}

const PROPOSAL = "flooring-proposal";
const UNSURE = "flooring-proposal-unsure";

export const isProposal = (id: string) => id.startsWith(PROPOSAL);

/** Every proposed room as an outline on the plan: ticked in yellow, not ticked in orange, so none is hidden. */
export function proposalItems(analysis: Analysis | null, picked: Set<number>, sheetId: string): { items: TakeoffItem[]; conditions: Classification[] } {
  const items = (analysis?.rooms || []).map((r) => ({
    id: `${PROPOSAL}-${r.index}`, sheet_id: sheetId, classification_id: picked.has(r.index) ? PROPOSAL : UNSURE, kind: "area",
    points: r.points, quantity: r.area_sf, created_at: "",
  }) as TakeoffItem);
  const conditions = [
    { id: PROPOSAL, name: "Proposed room", tag: "", kind: "area", color: "#fce011" },
    { id: UNSURE, name: "Not ticked", tag: "", kind: "area", color: "#f97316" },
  ] as Classification[];
  return { items, conditions };
}

export const proposalIndex = (id: string) => Number(id.slice(PROPOSAL.length + 1));

/** The analysis with one room's outline redrawn: its area and perimeter follow the new corners. */
export function reshape(analysis: Analysis, index: number, points: Point[], ppf: number): Analysis {
  const area_sf = Math.round((polygonArea(points) / (ppf * ppf)) * 10) / 10;
  const perimeter_lf = Math.round((polylineLength([...points, points[0]]) / ppf) * 10) / 10;
  const door = (r: ProposedRoom) => Math.min(r.door_width_lf, perimeter_lf);
  return { ...analysis, rooms: analysis.rooms.map((r) => (r.index === index ? { ...r, points, area_sf, perimeter_lf, door_width_lf: door(r) } : r)) };
}

const netBase = (r: ProposedRoom) => Math.max(0, r.perimeter_lf - r.door_width_lf);

/** What the ticked rooms would put in the takeoff, material by material (net, before waste). */
function totals(rooms: ProposedRoom[], tileFt: number) {
  const out = new Map<string, { qty: number; unit: string }>();
  const add = (name: string, qty: number, unit: string) => out.set(name, { qty: (out.get(name)?.qty || 0) + qty, unit });
  for (const r of rooms) {
    if (r.floor) add(`Floor ${r.floor}`, r.area_sf, "SF");
    if (r.base) add(`Wall base ${r.base}`, netBase(r), "LF");
    if (r.kind === "restroom" && tileFt) add("Restroom wall tile", netBase(r) * tileFt, "SF");
  }
  return [...out];
}

/** The proposed rooms with their finishes: tick what is right, then add. Nothing is in the takeoff until then. */
export default function FlooringReview({ analysis, picked, onPick, tileHeight, onTileHeight, tileHeights, busy, onAdd, onClose, selected, elsewhere }: {
  /** Finish plan pages of this PDF, when the page being read is not one. */
  elsewhere: number[];
  /** The room whose outline is selected on the plan. */
  selected: number | null;
  analysis: Analysis; picked: Set<number>; onPick: (next: Set<number>) => void;
  tileHeight: string; onTileHeight: (v: string) => void; tileHeights: { ft: number; label: string }[];
  busy: boolean; onAdd: () => void; onClose: () => void;
}) {
  const flip = (i: number) => {
    const next = new Set(picked);
    if (!next.delete(i)) next.add(i);
    onPick(next);
  };
  const restrooms = analysis.rooms.some((r) => r.kind === "restroom" && picked.has(r.index));
  const notes = [...new Set(analysis.warnings)];

  return (
    <section className="rp-card">
      <div className="rp-head">
        <h3>Rooms to check</h3>
        <span className="rp-badge">{picked.size} of {analysis.rooms.length}</span>
      </div>
      {elsewhere.length > 0 && (
        <p className="fl-warn" role="alert">This page is not the finish plan (page {elsewhere.join(", ")}). Adding the same rooms from two pages counts
          the floor twice, so nothing is ticked. Tick rooms only if this floor has no finish plan.</p>
      )}
      <p className="rp-muted">Yellow is ticked, orange is not. Click an outline to adjust it: drag a corner, drag a small middle dot to add a corner, Alt+click a corner to remove it.</p>
      <ul className="fl-rooms">
        {analysis.rooms.map((r) => (
          <li key={r.index} className={r.index === selected ? "on" : ""}>
            <label>
              <input type="checkbox" checked={picked.has(r.index)} disabled={!r.floor_key && !r.base} onChange={() => flip(r.index)} />
              <span><b>{[r.number, r.name].filter(Boolean).join(" ") || "Unnamed outline"}</b>
                {r.floor || "No floor finish"}{r.floor_source === "default" ? " (assumed)" : ""} · {Math.round(r.area_sf)} SF
                {r.base ? ` · base ${r.base} ${Math.round(netBase(r))} LF` : ""}
                <small>{r.floor_text ? `${r.floor_text} · ` : ""}{r.wall ? `wall ${r.wall} · ` : ""}perimeter {Math.round(r.perimeter_lf)} LF
                  {r.door_count ? ` · ${r.door_count} opening${r.door_count > 1 ? "s" : ""} ${Math.round(r.door_width_lf)} LF` : ""}</small></span>
              <em title="How far the outline and finish can be trusted">{Math.round(r.confidence * 100)}%</em>
            </label>
            {r.flags.length > 0 && (
              <details><summary>{r.flags.length} to check</summary>{r.flags.map((f) => <p key={f}>{f}</p>)}</details>
            )}
          </li>
        ))}
      </ul>
      {picked.size > 0 && (
        <dl className="rp-props fl-totals" aria-label="Totals of the ticked rooms">
          {totals(analysis.rooms.filter((r) => picked.has(r.index)), Number(tileHeight) || 0).map(([name, t]) => (
            <Fragment key={name}><dt>{name}</dt><dd>{Math.round(t.qty).toLocaleString()} {t.unit}</dd></Fragment>
          ))}
        </dl>
      )}
      {analysis.unplaced_labels.length > 0 && (
        <p className="rp-muted">No outline found for: {analysis.unplaced_labels.join(", ")}. Measure these by hand.</p>
      )}
      {notes.length > 0 && (
        <details className="fl-notes"><summary>{notes.length} notes from the drawings</summary>{notes.map((w) => <p key={w}>{w}</p>)}</details>
      )}
      {restrooms && (
        <label className="rp-preset">
          <span>Restroom tile:</span>
          <select value={tileHeight} onChange={(e) => onTileHeight(e.target.value)} aria-label="Restroom wall tile height">
            <option value="">Do not add wall tile</option>
            {tileHeights.map((h) => <option key={h.label} value={h.ft}>{h.label}</option>)}
          </select>
        </label>
      )}
      <div className="rp-two">
        <button type="button" className="rp-primary" disabled={busy || !picked.size} onClick={onAdd}>Add {picked.size} rooms</button>
        <button type="button" className="rp-ghost" onClick={onClose}>Discard</button>
      </div>
    </section>
  );
}
