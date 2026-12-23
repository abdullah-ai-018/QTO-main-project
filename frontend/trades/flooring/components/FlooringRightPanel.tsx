"use client";

import { useMemo } from "react";
import Icon from "@/components/layout/Icon";
import { SCALE_PRESETS } from "@/lib/geometry";
import type { Classification, Sheet, TakeoffItem } from "@/lib/types";
import { billed, netOf, quantityText, unitOf } from "../lib/quantity";
import type { ConditionType } from "../lib/conditionTypes";

export type RightTab = "takeoff" | "floors";

/**
 * The right panel of the flooring screen, laid out like the drywall one. Takeoff: the scale, the automatic room search,
 * this plan's quantities and the conditions. Floors: the floor plans with what is measured on each, and the selected
 * piece.
 */
export default function FlooringRightPanel({ open, tab, onTab, sheet, locked, finding, items, classes, types, hidden, onShow,
  selectedId, onFindRooms, review, onVerifyScale, onPresetScale, onCalibrate, onWaste, onDelete, conditions, floorsTree }: {
  open: boolean;
  tab: RightTab; onTab: (tab: RightTab) => void;
  sheet: Sheet | null; locked: boolean; finding: boolean;
  items: TakeoffItem[]; classes: Classification[]; types: ConditionType[];
  hidden: Set<string>; onShow: (ids: string[], show: boolean) => void;
  selectedId: string | null;
  onFindRooms: () => void;
  /** The proposed rooms waiting for the estimator, when there are any. */
  review?: React.ReactNode;
  onVerifyScale: () => void; onPresetScale: (label: string) => void; onCalibrate: () => void;
  onWaste: (c: Classification, percent: number) => void;
  onDelete: (id: string) => void;
  /** Takeoff section: the flooring conditions, under the quantities. */
  conditions?: React.ReactNode;
  /** Floors section: the floor plans with what is measured on them. */
  floorsTree?: React.ReactNode;
}) {
  const classById = useMemo(() => new Map(classes.map((c) => [c.id, c])), [classes]);
  const has = !!sheet?.pixels_per_foot;
  const verified = !!sheet?.scale_verified && has;

  const quantities = classes.flatMap((c) => {
    const mine = items.filter((i) => i.classification_id === c.id);
    if (!mine.length) return [];
    const measured = mine.filter((i) => i.quantity !== null);
    const total = measured.reduce((sum, i) => sum + billed(c, netOf(c, i)), 0);
    const attic = (total * (types.find((t) => t.key === c.tag)?.attic_pct || 0)) / 100;
    return [{ c, total, attic, unmeasured: mine.length - measured.length }];
  });

  const sel = items.find((i) => i.id === selectedId) || null;
  const selClass = sel ? classById.get(sel.classification_id) : undefined;
  const round = (n: number) => (Math.round(n * 10) / 10).toLocaleString();

  return (
    <aside className={`rp side ${open ? "" : "shut"}`} aria-label="Takeoff panel" aria-hidden={!open}>
      <div className="rp-tabs" role="tablist">
        <button type="button" role="tab" aria-selected={tab === "takeoff"} className={tab === "takeoff" ? "on" : ""} onClick={() => onTab("takeoff")}>Takeoff</button>
        <button type="button" role="tab" aria-selected={tab === "floors"} className={tab === "floors" ? "on" : ""} onClick={() => onTab("floors")}>Floors</button>
      </div>

      <div className="rp-body side-body">
        {tab === "takeoff" && (
          <>
            <section className="rp-card">
              <div className="rp-head">
                <h3>Scale</h3>
                <span className={`rp-badge ${verified ? "ok" : "todo"}`}>{verified ? "Verified" : has ? "Not verified" : "Not set"}</span>
              </div>
              <p className="rp-muted">{has ? sheet?.scale_text || "Custom scale" : "No scale was found on this plan."}</p>
              {has && !verified && (
                <button type="button" className="rp-primary rp-wide" disabled={locked} onClick={onVerifyScale}>Yes, this scale is correct</button>
              )}
              <div className="rp-two">
                <button type="button" className="rp-ghost" disabled={locked} onClick={onCalibrate} title="Click two ends of a known length (K)">
                  <Icon name="calibrate" size={14} />Calibrate (2 Points)
                </button>
                <label className="rp-select">
                  <select aria-label="Pick from scale" value="" disabled={locked} onChange={(e) => e.target.value && onPresetScale(e.target.value)}>
                    <option value="">Pick from Scale</option>
                    {SCALE_PRESETS.map((p) => <option key={p.label} value={p.label}>{p.label}</option>)}
                  </select>
                </label>
              </div>
            </section>

            <section className="rp-card">
              <div className="rp-head">
                <h3><Icon name="sparkle" size={14} /> Auto Measure</h3>
              </div>
              <p className="rp-muted">Rooms, their finishes and wall base are read from the drawings. You check them before anything is added.</p>
              <button type="button" className="rp-primary rp-wide" disabled={locked || finding || !verified} onClick={onFindRooms}
                title={verified ? "Read this plan's rooms and finishes" : "Verify the scale first"}>
                <Icon name="next" size={14} />{finding ? "Reading the drawings…" : "Run Takeoff"}
              </button>
            </section>

            {review}

            <section className="rp-card">
              <h3>Measured Quantities</h3>
              {quantities.length ? (
                <ul className="rp-qty">
                  {quantities.map(({ c, total, unmeasured }) => {
                    const shown = !hidden.has(c.id);
                    return (
                      <li key={c.id} className={shown ? "" : "off"}>
                        <i style={{ background: c.color }} aria-hidden="true" />
                        <span>{c.name}{unmeasured ? ` (${unmeasured} without scale)` : ""}</span>
                        <b>{round(total)} {unitOf(c, types)}</b>
                        <button type="button" onClick={() => onShow([c.id], !shown)} aria-pressed={shown} title={shown ? "Hide on the plan" : "Show on the plan"}
                          aria-label={`${shown ? "Hide" : "Show"} ${c.name}`}><Icon name={shown ? "eye" : "eyeoff"} size={14} /></button>
                      </li>
                    );
                  })}
                </ul>
              ) : <p className="rp-muted">Nothing is measured on this plan yet.</p>}
              {quantities.length > 0 && (
                <>
                  <h3>Material to order</h3>
                  <dl className="rp-props">
                    {quantities.map(({ c, total, attic }) => (
                      <WasteRow key={c.id} c={c} total={total} attic={attic} unit={unitOf(c, types)} onWaste={onWaste} />
                    ))}
                  </dl>
                </>
              )}
            </section>

            {conditions}
          </>
        )}

        {tab === "floors" && (
          <>
            {floorsTree}

            {sel && selClass && (
              <section className="rp-card">
                <div className="rp-head">
                  <h3><i className="rp-swatch" style={{ background: selClass.color }} />{selClass.name}</h3>
                  <span className="rp-badge">{sel.kind === "linear" ? "Line" : sel.kind === "area" ? "Area" : "Count"}</span>
                </div>
                <dl className="rp-props">
                  <dt>Quantity</dt><dd>{quantityText(selClass, sel.quantity === null ? null : netOf(selClass, sel))}</dd>
                  {selClass.tag === "wall_tile" && <><dt>Tile height</dt><dd>{round(selClass.height_ft)} ft</dd></>}
                  <dt>Points</dt><dd>{sel.points.length}</dd>
                  {sel.holes?.length ? <><dt>Cutouts</dt><dd>{sel.holes.length}</dd></> : null}
                  <dt>Drawn</dt><dd>{new Date(sel.created_at).toLocaleString()}</dd>
                </dl>
                <div className="rp-actions">
                  <button type="button" className="rp-ghost rp-danger" onClick={() => onDelete(sel.id)}><Icon name="trash" size={14} />Delete</button>
                </div>
              </section>
            )}
            {!sel && <p className="rp-muted rp-pad">Select a piece on the plan to see its details.</p>}
          </>
        )}
      </div>
    </aside>
  );
}

/** A condition's waste, and the quantity to order with it added. */
function WasteRow({ c, total, attic, unit, onWaste }: {
  c: Classification; total: number; attic: number; unit: string; onWaste: (c: Classification, percent: number) => void;
}) {
  const waste = c.waste_pct || 0;
  const order = unit === "EA" ? total : total * (1 + waste / 100);
  return (
    <>
      <dt>{c.name} waste %</dt>
      <dd>
        <input key={waste} className="fl-waste" type="number" min={0} max={100} defaultValue={waste} aria-label={`Waste percent of ${c.name}`}
          onBlur={(e) => { const v = Number(e.target.value); if (v >= 0 && v <= 100 && v !== waste) onWaste(c, v); }}
          onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); }} />
        {" "}= {(Math.round(order * 10) / 10).toLocaleString()} {unit}
        {attic > 0 && <small className="fl-attic">+ attic stock {(Math.round(attic * 10) / 10).toLocaleString()} {unit}</small>}
      </dd>
    </>
  );
}
