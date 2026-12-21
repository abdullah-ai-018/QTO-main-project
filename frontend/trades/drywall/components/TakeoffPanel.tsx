"use client";

import { createContext, useContext } from "react";
import Icon from "@/components/layout/Icon";
import type { WallTakeoffNumbers, WallTakeoffRow, WallTakeoffTotals } from "@/lib/types";

type Run = WallTakeoffRow["runs"][number];

/** Opens the dialog that splits a wall into parts with their own heights. It comes through a context so the panel's
 * own parents do not need to pass it down; with no provider the button is not shown. */
export const SplitHeightsContext = createContext<((id: string) => void) | null>(null);

export interface RunActions {
  selectedId: string | null;
  onRemoveRun: (id: string) => void;
  onSelectRun: (id: string) => void;
  onShowMaterials: (id: string) => void;
}

const n = (value: number, digits = 1) => (Math.round(value * 10 ** digits) / 10 ** digits).toLocaleString();
const SIDE_NAME: Record<string, string> = { "Side A": "Side A (inner)", "Side B": "Side B (outer)" };

export function materials(row: WallTakeoffNumbers | WallTakeoffTotals): string {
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
 * One wall type opened on this floor: what it takes (board, studs, track…) and every traced wall of it, each with its
 * length and height, to select, split into heights, see the materials of or remove. A double-traced wall lists its two
 * faces (inner and outer) with their own materials.
 */
export function WallDetail({ row, selectedId, onRemoveRun, onSelectRun, onShowMaterials }: { row: WallTakeoffRow } & RunActions) {
  const onSplitHeights = useContext(SplitHeightsContext);
  return (
    <div className="tt-wall">
      {row.board_applies ? (
        <ul className="tk-mats" aria-label={`Materials for ${row.tag}`}>
          <li><span>Wall area</span><b>{n(row.wall_sqft, 0)} sq ft</b></li>
          {row.legend_sides ? <li className="tk-legend-sides"><span>Legend</span><b>{row.legend_sides}</b></li> : null}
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
        <p className="tk-empty">Concrete or masonry: length and area only.</p>
      )}
      {!!row.material_variants && row.material_variants.length > 1 && (
        <ul className="tk-mats" aria-label={`Material groups for ${row.tag}`}>
          {row.material_variants.map((group, index) => (
            <li key={index}>
              <span>{group.faces.map((f) => `${f.name}: ${f.material || "Unspecified board"} × ${f.layers}`).join(" · ") || "No board"}</span>
              <b>{group.item_count} {group.item_count === 1 ? "wall" : "walls"} · {n(group.wall_sqft, 0)} sq ft</b>
            </li>
          ))}
        </ul>
      )}
      {row.project.item_count > row.item_count && (
        <p className="tk-all">All floors · {n(row.project.quantity)} ft · {n(row.project.wall_sqft, 0)} sq ft{row.board_applies ? ` · ${row.project.board_sheets} sheets` : ""}</p>
      )}
      <ul className="tk-runs">
        {row.runs.map((run, index) => (
          <li key={run.id} className={`tk-run ${selectedId === run.id || selectedId === run.twin_id ? "on" : ""}`}>
            <div className="tk-run-head">
              <button className="tk-pick" onClick={() => onSelectRun(run.id)} aria-label={`Select wall ${index + 1} of ${row.tag}`}>
                Wall {index + 1} · {n(run.length_ft)} ft × {run.parts?.length ? run.height_label || `${run.parts.length} heights` : `${n(run.height_ft ?? 0)} ft${run.height_label ? ` (${run.height_label})` : ""}`}{run.double ? (run.sides_detail.length === 1 ? " · double traced" : " · 2 sides") : ""}
                {run.needs_double ? <span className="tk-warn"> ⚠ double sided</span> : null}
              </button>
              {onSplitHeights && (
                <button className="tk-ib" onClick={() => onSplitHeights(run.id)} title="Split into heights" aria-label={`Split wall ${index + 1} of ${row.tag} into heights`}><Icon name="resize" size={14} /></button>
              )}
              <button className="tk-ib" onClick={() => onShowMaterials(run.id)} title="Materials" aria-label={`Materials of wall ${index + 1} of ${row.tag}`}><Icon name="layers" size={14} /></button>
              <button className="tk-ib tk-del" onClick={() => onRemoveRun(run.id)} title="Remove" aria-label={`Remove wall ${index + 1} of ${row.tag}`}><Icon name="trash" size={14} /></button>
            </div>
            {!run.double && !run.needs_double && run.board_applies && run.sides_detail.length === 2
              && run.sides_detail[0].material === run.sides_detail[1].material && run.sides_detail[0].layers === run.sides_detail[1].layers && (
              <p className="tk-same">Same board on both sides · counted as one wall</p>
            )}
            {run.board_applies && run.sides_detail.length === 1 && (
              <p className="tk-same">One-sided wall · board on one face only</p>
            )}
            {run.parts && run.parts.length > 0 && (
              <ul className="tk-parts" aria-label="Heights of this wall">
                {run.parts.map((p, k) => (
                  <li key={k} className="xs">
                    Part {k + 1}: {n(p.length_ft)} ft × {n(p.height_ft, 2)} ft{p.height_label ? ` (${p.height_label})` : ""}
                    {p.source === "section" ? <span className="muted"> · worked out by the system from the sections, check it</span>
                      : p.source !== "estimator" ? <span className="muted"> · worked out by the system, check it</span> : null}
                  </li>
                ))}
              </ul>
            )}
            {(run.double || row.runs.length > 1) && <SideLines run={run} indent />}
            {run.calc && run.calc.length > 0 && (
              <details className="tk-calc">
                <summary className="xs">How this wall is counted</summary>
                <ul>
                  {run.calc.map((c) => (
                    <li key={c.item}><b>{c.item}</b> <span>{c.formula}</span></li>
                  ))}
                </ul>
              </details>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
