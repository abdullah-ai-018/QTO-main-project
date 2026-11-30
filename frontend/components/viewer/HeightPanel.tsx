"use client";

import type { Sheet, WallTakeoff, WallWorkflow, WorkflowWall } from "@/lib/types";
import TakeoffPanel from "./TakeoffPanel";

interface Props {
  projectId: string;
  sheet: Sheet;
  workflow: WallWorkflow | null;
  busy: boolean;
  onVerifyScale: () => void;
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
export default function HeightPanel({ sheet, busy, onVerifyScale, takeoff, onRemoveRun, floorName, selectedId, onSelectRun, onShowMaterials }: Props) {
  const scaleOk = sheet.scale_verified && !!sheet.pixels_per_foot;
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
        {!scaleOk && sheet.pixels_per_foot ? (
          <button className="small primary" disabled={busy} onClick={onVerifyScale}>Yes, this scale is correct</button>
        ) : null}
      </section>

      <TakeoffPanel takeoff={takeoff} hasHeight={true} floorName={floorName} selectedId={selectedId}
        onRemoveRun={onRemoveRun} onSelectRun={onSelectRun} onShowMaterials={onShowMaterials} />
    </div>
  );
}
