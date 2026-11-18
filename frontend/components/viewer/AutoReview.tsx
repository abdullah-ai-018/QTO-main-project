"use client";

import type { Classification, Point } from "@/lib/types";

export interface FoundRoom {
  points: Point[];
  area_sqft: number;
  name: string;
}

export interface FoundDoor {
  at: Point;
  width_in: number;
  kind: "single" | "double";
  leaf_line: boolean;
  classification_id: string | null;
}

export type AutoReviewState =
  | { kind: "rooms"; runId: string; rooms: FoundRoom[]; excluded: boolean[]; classId: string | null; notes?: string }
  | { kind: "doors"; runId: string; doors: FoundDoor[]; excluded: boolean[]; assign: Record<number, string | null>; notes?: string };

export const ftIn = (inches: number) => `${Math.floor(inches / 12)}'-${Math.round(inches % 12)}"`;

/** Sidebar review for detected rooms (ceiling areas) or doors, before they become takeoff. */
export default function AutoReview({ state, classes, busy, onChange, onAccept, onDiscard, onCreateDoorType }: {
  state: AutoReviewState;
  classes: Classification[];
  busy: boolean;
  onChange: (s: AutoReviewState) => void;
  onAccept: () => void;
  onDiscard: () => void;
  onCreateDoorType: (widthIn: number) => void;
}) {
  const toggleAll = (v: boolean) => onChange({ ...state, excluded: state.excluded.map(() => v) } as AutoReviewState);

  if (state.kind === "rooms") {
    const areas = classes.filter((c) => c.kind === "area");
    const kept = state.rooms.filter((_, i) => !state.excluded[i]);
    const sqft = kept.reduce((s, r) => s + r.area_sqft, 0);
    return (
      <div>
        <h3 style={{ marginTop: 0 }}>Detected rooms</h3>
        <div className="card" style={{ padding: 10, marginBottom: 10 }}>
          <div><strong>{kept.length}</strong> rooms · <strong>{Math.round(sqft).toLocaleString()}</strong> sq ft</div>
          <div className="small muted">Outline = inside face of the walls (door openings closed). Click a room on the drawing to skip it.</div>
          {state.notes && <div className="small" style={{ color: "#b45309" }}>{state.notes}</div>}
        </div>
        <label className="field">
          Ceiling / area condition
          <select value={state.classId || ""} onChange={(e) => onChange({ ...state, classId: e.target.value || null })}>
            <option value="">Pick a ceiling condition...</option>
            {areas.map((c) => <option key={c.id} value={c.id}>{c.name.slice(0, 60)}</option>)}
          </select>
        </label>
        <div style={{ maxHeight: 320, overflowY: "auto", margin: "8px 0" }}>
          {state.rooms.map((r, i) => (
            <label key={i} className="row small" style={{ gap: 6, padding: "3px 0" }}>
              <input type="checkbox" checked={!state.excluded[i]}
                onChange={(e) => onChange({ ...state, excluded: state.excluded.map((x, j) => (j === i ? !e.target.checked : x)) })} />
              <span style={{ flex: 1 }}>{r.name || `Room ${i + 1}`}</span>
              <span className="muted">{Math.round(r.area_sqft)} sf</span>
            </label>
          ))}
        </div>
        <div className="row" style={{ flexWrap: "wrap" }}>
          <button className="primary" disabled={!kept.length || !state.classId || busy} onClick={onAccept}>
            {busy ? "Saving..." : `Add ${kept.length} rooms`}
          </button>
          <button onClick={() => toggleAll(false)}>Keep all</button>
          <button className="ghost danger" onClick={onDiscard}>Discard</button>
        </div>
        {!areas.length && <p className="small error">Add a ceiling (area) condition in the project&apos;s Wall types tab first.</p>}
      </div>
    );
  }

  const counts = classes.filter((c) => c.kind === "count");
  const groups = new Map<number, number[]>();
  state.doors.forEach((d, i) => groups.set(d.width_in, [...(groups.get(d.width_in) || []), i]));
  const keptIdx = state.doors.map((_, i) => i).filter((i) => !state.excluded[i]);
  const missing = keptIdx.some((i) => !state.assign[state.doors[i].width_in]);
  return (
    <div>
      <h3 style={{ marginTop: 0 }}>Detected doors</h3>
      <div className="card" style={{ padding: 10, marginBottom: 10 }}>
        <div><strong>{keptIdx.length}</strong> doors</div>
        <div className="small muted">Found by their swing arcs. Click a dot on the drawing to skip it.</div>
        {state.notes && <div className="small" style={{ color: "#b45309" }}>{state.notes}</div>}
      </div>
      {[...groups.entries()].sort((a, b) => a[0] - b[0]).map(([w, idx]) => {
        const kept = idx.filter((i) => !state.excluded[i]).length;
        const doubles = idx.filter((i) => state.doors[i].kind === "double").length;
        return (
          <div key={w} className="card" style={{ padding: 10, marginBottom: 8 }}>
            <div className="row small">
              <strong style={{ flex: 1 }}>{ftIn(w)} wide{doubles ? ` (${doubles} pairs)` : ""}</strong>
              <span className="muted">{kept} of {idx.length}</span>
            </div>
            <label className="field" style={{ marginTop: 6 }}>
              Count as
              <select value={state.assign[w] || ""}
                onChange={(e) => onChange({ ...state, assign: { ...state.assign, [w]: e.target.value || null } })}>
                <option value="">Pick a door condition...</option>
                {counts.map((c) => <option key={c.id} value={c.id}>{c.name.slice(0, 60)}</option>)}
              </select>
            </label>
            {!state.assign[w] && (
              <button className="ghost small" onClick={() => onCreateDoorType(w)}>+ New door type {ftIn(w)} x 7&apos;-0&quot;</button>
            )}
          </div>
        );
      })}
      <div className="row" style={{ marginTop: 12, flexWrap: "wrap" }}>
        <button className="primary" disabled={!keptIdx.length || missing || busy} onClick={onAccept}>
          {busy ? "Saving..." : `Add ${keptIdx.length} doors`}
        </button>
        <button onClick={() => toggleAll(false)}>Keep all</button>
        <button className="ghost danger" onClick={onDiscard}>Discard</button>
      </div>
      {missing && <p className="small error">Pick a door condition for every width you keep.</p>}
      <p className="small muted">Door types with a width and height deduct their openings from a wall type (set &quot;Deduct from&quot; in the Wall types tab).</p>
    </div>
  );
}
