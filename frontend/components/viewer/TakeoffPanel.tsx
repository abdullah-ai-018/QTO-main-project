"use client";

import type { WallTakeoff, WallTakeoffNumbers, WallTakeoffRow, WallTakeoffTotals } from "@/lib/types";

type Run = WallTakeoffRow["runs"][number];

interface Props {
  takeoff: WallTakeoff | null;
  hasHeight: boolean;
  floorName: string;
  selectedId: string | null;
  onRemoveRun: (id: string) => void;
  onSelectRun: (id: string) => void;
  onShowMaterials: (id: string) => void;
}

const n = (value: number, digits = 1) => (Math.round(value * 10 ** digits) / 10 ** digits).toLocaleString();
const SIDE_NAME: Record<string, string> = { "Side A": "Side A (inner)", "Side B": "Side B (outer)" };

function materials(row: WallTakeoffNumbers | WallTakeoffTotals): string {
  const parts = [
    `${n(row.board_sqft, 0)} sq ft board`,
    "board_sheets" in row ? `${row.board_sheets} sheets${"board_size" in row && row.board_size ? ` (${row.board_size} ft)` : ""}` : "",
    `${row.studs} studs`, `${n(row.track_lf)} ft track`, `${row.screws} screws`, `${n(row.tape_lf)} ft tape`, `${n(row.mud_buckets)} buckets mud`,
  ];
  return parts.filter(Boolean).join(" · ");
}

/** What a run's sides carry: one line per face, with its material, layers and square feet of board. */
function SideLines({ run, indent }: { run: Run; indent?: boolean }) {
  if (!run.board_applies || !run.sides_detail.length) return null;
  return (
    <ul className="tk-sides" style={indent ? { marginLeft: 14 } : undefined}>
      {run.sides_detail.map((d) => (
        <li key={`${d.side}-${d.material}-${d.layers}`} className="xs">
          <b>{SIDE_NAME[d.side] || d.side}</b>: {d.material || "board (material not chosen)"}, {d.layers} {d.layers === 1 ? "layer" : "layers"} = {n(d.sqft, 0)} sq ft
        </li>
      ))}
    </ul>
  );
}

/**
 * The running takeoff of this floor as a folder: one entry per wall type (with its colour and totals), and inside it
 * every traced wall. A double-traced wall lists its two faces (inner and outer) with their own materials.
 */
export default function TakeoffPanel({ takeoff, hasHeight, floorName, selectedId, onRemoveRun, onSelectRun, onShowMaterials }: Props) {
  const rows = takeoff?.rows || [];
  const runs = rows.reduce((sum, r) => sum + r.runs.length, 0);
  return (
    <section className={`hp-step ${hasHeight ? "" : "hp-off"}`}>
      <details className="tk-folder" open>
        <summary>
          <h3 style={{ display: "inline" }}>📁 {floorName || "This floor"}</h3>
          <span className="xs muted"> · {runs} {runs === 1 ? "wall" : "walls"} traced{rows.length ? ` · ${rows.length} wall ${rows.length === 1 ? "type" : "types"}` : ""}</span>
        </summary>
        {rows.length === 0 ? (
          <p className="xs muted" style={{ margin: "6px 0 0" }}>
            {hasHeight
              ? "Pick the Wall tool, click along a wall (corner to corner), then double-click or press Enter. You choose the colour and which legend wall type it is; the length, area and materials are counted for you."
              : "Save the floor's wall height first. Then trace walls and they are counted here."}
          </p>
        ) : (
          <>
            <ul className="tk-rows">
              {rows.map((row) => (
                <li key={row.classification_id} className="tk-row">
                  <details className="tk-type">
                    <summary className="tk-head">
                      <span className="tk-chev" aria-hidden="true">▸</span>
                      <span className="swatch" style={{ background: row.color }} />
                      <b>{row.tag}</b>
                      <span className="muted xs">{row.item_count} {row.item_count === 1 ? "wall" : "walls"}</span>
                      <span className="spacer" />
                      <span className="qty">{n(row.quantity)} ft · {n(row.wall_sqft, 0)} sq ft</span>
                    </summary>
                    <p className="xs muted" style={{ margin: "4px 0" }}>
                      {n(row.quantity)} ft × {row.height_ft ? `${n(row.height_ft)} ft high` : "mixed heights"} = {n(row.wall_sqft, 0)} sq ft of wall
                    </p>
                    {row.board_applies ? (
                      <ul className="tk-mats" aria-label={`Materials for ${row.tag}`}>
                        <li><span>Board</span><b>{n(row.board_sqft, 0)} sq ft · {row.board_sheets} sheets ({row.board_size} ft)</b></li>
                        <li><span>Studs</span><b>{row.studs}</b></li>
                        <li><span>Track</span><b>{n(row.track_lf)} ft</b></li>
                        <li><span>Screws</span><b>{row.screws}</b></li>
                        <li><span>Tape</span><b>{n(row.tape_lf)} ft</b></li>
                        <li><span>Mud</span><b>{n(row.mud_buckets)} buckets</b></li>
                        {row.sides_detail.map((d) => (
                          <li key={`${d.side}-${d.material}-${d.layers}`} className="tk-side-li">
                            <span>{SIDE_NAME[d.side] || d.side}</span>
                            <b>{d.material || "board (material not chosen)"} × {d.layers} {d.layers === 1 ? "layer" : "layers"} = {n(d.sqft, 0)} sq ft</b>
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p className="xs muted" style={{ margin: "2px 0" }}>Concrete or masonry wall: length and area only, no drywall board counted.</p>
                    )}
                    {row.project.item_count > row.item_count && (
                      <p className="xs muted" style={{ margin: "2px 0" }}>
                        All floors: {n(row.project.quantity)} ft · {n(row.project.wall_sqft, 0)} sq ft{row.board_applies ? ` · ${row.project.board_sheets} sheets` : ""}
                      </p>
                    )}
                    <ul className="tk-runs">
                      {row.runs.map((run, index) => (
                        <li key={run.id} className={`tk-run ${selectedId === run.id || selectedId === run.twin_id ? "on" : ""}`}>
                          <div className="xs tk-run-head">
                            <button className="ghost small tk-pick" onClick={() => onSelectRun(run.id)} aria-label={`Select wall ${index + 1} of ${row.tag}`}>
                              Wall {index + 1}{run.double ? " · double" : ""}{run.needs_double ? " · ⚠ double sided" : ""}: {n(run.length_ft)} ft · {n(run.wall_sqft, 0)} sq ft
                            </button>
                            <span className="spacer" />
                            <button className="ghost small" onClick={() => onShowMaterials(run.id)}>Materials</button>
                            <button className="ghost small" onClick={() => onRemoveRun(run.id)} aria-label={`Remove wall ${index + 1} of ${row.tag}`}>Remove</button>
                          </div>
                          {(run.double || row.runs.length > 1) && <SideLines run={run} indent />}
                        </li>
                      ))}
                    </ul>
                  </details>
                </li>
              ))}
            </ul>
            {takeoff && (
              <p className="xs" style={{ margin: "8px 0 0", paddingTop: 8, borderTop: "1px solid var(--rule)" }}>
                <b>This floor:</b> {materials(takeoff.totals.floor)}
              </p>
            )}
          </>
        )}
      </details>
    </section>
  );
}
