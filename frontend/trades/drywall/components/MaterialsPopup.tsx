"use client";

import Icon from "@/components/layout/Icon";
import { usePopup } from "@/lib/popup";
import type { WallTakeoffRow } from "@/lib/types";

type Run = WallTakeoffRow["runs"][number];

interface Props {
  tag: string;
  color: string;
  run: Run;
  onEdit: () => void;
  onClose: () => void;
}

const n = (value: number, digits = 1) => (Math.round(value * 10 ** digits) / 10 ** digits).toLocaleString();
const SIDE_NAME: Record<string, string> = { "Side A": "Side A (inner)", "Side B": "Side B (outer)" };

/** The materials the app counted for one traced wall (read only). "Change materials" opens the editor. */
export default function MaterialsPopup({ tag, color, run, onEdit, onClose }: Props) {
  const box = usePopup<HTMLDivElement>(onClose);
  return (
    <div ref={box} className="tp" role="dialog" aria-label={`Materials of this ${tag} wall`} tabIndex={-1}>
      <button type="button" className="ghost icon small popup-x" onClick={onClose} aria-label="Close" title="Close (Esc)">
        <Icon name="close" size={14} />
      </button>
      <div className="tp-head">
        <strong><span className="swatch" style={{ background: color, marginRight: 6 }} />{tag} wall{run.double ? " · double traced" : ""} — materials</strong>
        <span className="xs muted">{n(run.length_ft)} ft · {n(run.wall_sqft, 0)} sq ft of wall</span>
      </div>
      {run.flag ? (
        <p className="xs warn" role="note" style={{ margin: "0 0 6px" }}>
          <b>{run.flag}:</b> {(run.input_needed || []).join("; ")}. Change materials to choose the boards.
        </p>
      ) : null}
      {!run.board_applies ? (
        <p className="xs muted" style={{ margin: 0 }}>No drywall board is counted on this wall (concrete or masonry, or no layers chosen).</p>
      ) : (
        <>
          <ul className="tk-sides">
            {run.sides_detail.map((d) => (
              <li key={`${d.side}-${d.material}-${d.layers}`} className="xs">
                <b>{SIDE_NAME[d.side] || d.side}</b>: {d.material || "board (material not chosen)"}, {d.layers} {d.layers === 1 ? "layer" : "layers"} = {n(d.sqft, 0)} sq ft
              </li>
            ))}
          </ul>
          <table className="list small">
            <tbody>
              <tr><td>Board</td><td className="num">{n(run.board_sqft, 0)} sq ft</td></tr>
              <tr><td>Sheets ({run.board_size} ft)</td><td className="num">{run.board_sheets}</td></tr>
              <tr><td>Studs</td><td className="num">{run.studs}</td></tr>
              <tr><td>Track</td><td className="num">{n(run.track_lf)} ft</td></tr>
              <tr><td>Screws</td><td className="num">{run.screws}</td></tr>
              <tr><td>Tape</td><td className="num">{n(run.tape_lf)} ft</td></tr>
              <tr><td>Mud</td><td className="num">{n(run.mud_buckets)} buckets</td></tr>
            </tbody>
          </table>
        </>
      )}
      <div className="tp-actions">
        <button className="small" type="button" onClick={onClose}>Close</button>
        <button className="small primary" type="button" onClick={onEdit}>Change materials</button>
      </div>
    </div>
  );
}
