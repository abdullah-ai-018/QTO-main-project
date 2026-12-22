"use client";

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
}

const PROPOSAL = "flooring-proposal";

export const isProposal = (id: string) => id.startsWith(PROPOSAL);

/** The ticked rooms as outlines on the plan, so they can be checked against the drawing before they are added. */
export function proposalItems(analysis: Analysis | null, picked: Set<number>, sheetId: string): { items: TakeoffItem[]; condition: Classification } {
  const condition = { id: PROPOSAL, name: "Proposed room", tag: "", kind: "area", color: "#fce011" } as Classification;
  const items = (analysis?.rooms || []).filter((r) => picked.has(r.index)).map((r) => ({
    id: `${PROPOSAL}-${r.index}`, sheet_id: sheetId, classification_id: PROPOSAL, kind: "area", points: r.points,
    quantity: r.area_sf, created_at: "",
  }) as TakeoffItem);
  return { items, condition };
}

/** The proposed rooms with their finishes: tick what is right, then add. Nothing is in the takeoff until then. */
export default function FlooringReview({ analysis, picked, onPick, tileHeight, onTileHeight, tileHeights, busy, onAdd, onClose }: {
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
      <p className="rp-muted">Ticked rooms are outlined on the plan. Check each outline against the drawing.</p>
      <ul className="fl-rooms">
        {analysis.rooms.map((r) => (
          <li key={r.index}>
            <label>
              <input type="checkbox" checked={picked.has(r.index)} disabled={!r.floor_key && !r.base} onChange={() => flip(r.index)} />
              <span><b>{[r.number, r.name].filter(Boolean).join(" ") || "Unnamed outline"}</b>
                {r.floor || "No floor finish"}{r.floor_source === "default" ? " (assumed)" : ""} · {Math.round(r.area_sf)} SF
                {r.base ? ` · base ${Math.max(0, Math.round(r.perimeter_lf - r.door_width_lf))} LF` : ""}</span>
              <em title="How far the outline and finish can be trusted">{Math.round(r.confidence * 100)}%</em>
            </label>
            {r.flags.length > 0 && (
              <details><summary>{r.flags.length} to check</summary>{r.flags.map((f) => <p key={f}>{f}</p>)}</details>
            )}
          </li>
        ))}
      </ul>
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
