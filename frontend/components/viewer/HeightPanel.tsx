"use client";

import { useState } from "react";
import { SCALE_PRESETS } from "@/lib/geometry";
import type { Sheet, WallTakeoff, WallWorkflow, WorkflowWall } from "@/lib/types";
import TakeoffPanel from "./TakeoffPanel";

interface Props {
  projectId: string;
  sheet: Sheet;
  workflow: WallWorkflow | null;
  busy: boolean;
  onVerifyScale: () => void;
  /** Change scale, at any time: a preset from the list, or a line drawn over a known length. */
  onPresetScale: (preset: { label: string; inchesPerFoot: number }) => void;
  onDrawScale: () => void;
  onSaveHeight: (feet: number | null, note: string | null) => Promise<boolean>;
  onLocate: (wall: WorkflowWall) => void;
  takeoff: WallTakeoff | null;
  onRemoveRun: (id: string) => void;
  floorName: string;
  selectedId: string | null;
  onSelectRun: (id: string) => void;
  onShowMaterials: (id: string) => void;
}

/**
 * The right panel: the scale of this floor and the walls traced on it with their materials. There is no floor height
 * to type here: each wall gets its own height when it is traced (ceiling, deck or floor to floor), chosen from the
 * heights the drawings print for the floor.
 */
export default function HeightPanel({ sheet, busy, onVerifyScale, onPresetScale, onDrawScale, takeoff, onRemoveRun, floorName, selectedId, onSelectRun, onShowMaterials }: Props) {
  const scaleOk = sheet.scale_verified && !!sheet.pixels_per_foot;
  const [changing, setChanging] = useState(false);
  return (
    <div className="hp">
      <section className="hp-step">
        <h3>Scale</h3>
        {sheet.pixels_per_foot ? (
          <p className="xs" style={{ margin: "0 0 8px" }}>
            <b>{sheet.scale_text || "Custom scale"}</b>{" "}
            <span className={scaleOk ? "" : "warn"}>({scaleOk ? "verified" : "not verified yet"})</span>
          </p>
        ) : (
          <p className="xs muted" style={{ margin: "0 0 8px" }}>
            No scale was found on this plan. Set it with Set scale in the ribbon, or verify it with the Verify scale button.
          </p>
        )}
        <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
          {!scaleOk && sheet.pixels_per_foot ? (
            <button className="small primary" disabled={busy} onClick={onVerifyScale}>Yes, this scale is correct</button>
          ) : null}
          {sheet.pixels_per_foot ? (
            <button className="small" disabled={busy} aria-expanded={changing} onClick={() => setChanging((v) => !v)}>Change scale</button>
          ) : null}
        </div>
        {changing && sheet.pixels_per_foot ? (
          <div style={{ display: "grid", gap: 6, marginTop: 8 }}>
            <label className="xs muted">
              Pick a scale{" "}
              <select aria-label="Pick a scale" value="" disabled={busy}
                onChange={(e) => {
                  const p = SCALE_PRESETS.find((x) => x.label === e.target.value);
                  if (p) { onPresetScale(p); setChanging(false); }
                }}>
                <option value="">Choose…</option>
                {SCALE_PRESETS.map((p) => <option key={p.label} value={p.label}>{p.label}</option>)}
              </select>
            </label>
            <button className="small" disabled={busy} onClick={() => { onDrawScale(); setChanging(false); }}>
              Draw a known length instead
            </button>
          </div>
        ) : null}
      </section>

      <TakeoffPanel takeoff={takeoff} hasHeight={true} floorName={floorName} selectedId={selectedId}
        onRemoveRun={onRemoveRun} onSelectRun={onSelectRun} onShowMaterials={onShowMaterials} />
    </div>
  );
}
