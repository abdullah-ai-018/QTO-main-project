"use client";

import { useMemo, useState } from "react";
import Icon from "@/components/layout/Icon";
import { formatQty, SCALE_PRESETS } from "@/lib/geometry";
import type { Classification, Sheet, TakeoffItem, WallWorkflow } from "@/lib/types";

export type RightTab = "takeoff" | "walls";
type AutoPreset = "walls" | "rooms" | "both";

const AUTO_PRESETS: { id: AutoPreset; label: string; hint: string }[] = [
  { id: "walls", label: "Walls (wall tags)", hint: "Find the printed wall tags of this plan and mark them" },
  { id: "rooms", label: "Rooms (floor areas)", hint: "Find the closed rooms and offer them as floor areas" },
  { id: "both", label: "Walls and rooms", hint: "Both: wall tags first, then the rooms" },
];

/**
 * The right panel of the viewer, in two sections. Takeoff: what the analysis found, the scale, the automatic takeoff and the
 * quantities of this plan, then the wall types list. Walls: the floor plans with every wall traced on them, its materials and
 * the floor total, and the details of the selected wall.
 */
export default function RightPanel({ open, tab, onTab, sheet, workflow, locked, items, classes, hidden, onShow, selectedId,
  onRescan, onFindRooms, onVerifyScale, onPresetScale, onCalibrate, onMaterials, onHeights, onDouble, onDelete, legendTree, floorsTree }: {
  open: boolean;
  tab: RightTab; onTab: (tab: RightTab) => void;
  sheet: Sheet | null; workflow: WallWorkflow | null; locked: boolean;
  items: TakeoffItem[]; classes: Classification[];
  hidden: Set<string>; onShow: (ids: string[], show: boolean) => void;
  selectedId: string | null;
  onRescan: () => void; onFindRooms: () => void;
  onVerifyScale: () => void; onPresetScale: (label: string) => void; onCalibrate: () => void;
  onMaterials: (id: string) => void; onHeights: (id: string) => void; onDouble: (id: string) => void; onDelete: (id: string) => void;
  /** Takeoff section: the legend wall types, under the quantities. */
  legendTree?: React.ReactNode;
  /** Walls section: the floor plans with every traced wall, its materials and the floor total. */
  floorsTree?: React.ReactNode;
}) {
  const [preset, setPreset] = useState<AutoPreset>("walls");
  const classById = useMemo(() => new Map(classes.map((c) => [c.id, c])), [classes]);

  const has = !!sheet?.pixels_per_foot;
  const verified = !!sheet?.scale_verified && has;
  const running = workflow?.status === "queued" || workflow?.status === "running" || workflow?.status === "rendering";
  const found = workflow ? workflow.marks_found ?? workflow.walls.length : 0;

  const analysis = !workflow ? { icon: "alert" as const, cls: "todo", title: "Not analysed yet", text: "The analysis starts when the PDF is processed." }
    : running ? { icon: "refresh" as const, cls: "busy", title: "Analysing the drawing", text: workflow.message || "Looking for the wall tags of this plan…" }
    : workflow.status === "failed" ? { icon: "alert" as const, cls: "bad", title: "The analysis failed", text: workflow.message || "Try Re-analyze." }
    : workflow.status === "waiting_scale" || !workflow.scale_verified ? { icon: "alert" as const, cls: "todo", title: "Waiting for the scale", text: "Verify the scale, then the wall tags are found." }
    : { icon: "check" as const, cls: "ok", title: "Drawing analysed", text: `${found} ${found === 1 ? "element" : "elements"} detected` };

  // Quantities of this plan, from what is drawn on it.
  const quantities = useMemo(() => {
    const rows: { key: string; label: string; color: string; value: string; ids: string[] }[] = [];
    const linear = items.filter((i) => i.kind === "linear");
    if (linear.length) {
      const ids = [...new Set(linear.map((i) => i.classification_id))];
      // A double-traced wall is two items (one per face) over the same physical run: its second face carries
      // evidence.twin_of pointing at the first, so it is skipped here to keep this footprint total from doubling.
      const footprint = linear.filter((i) => !(i.evidence as { twin_of?: string } | null)?.twin_of);
      rows.push({ key: "walls", label: "Walls", color: classById.get(ids[0])?.color || "#3b82f6", ids,
        value: formatQty("linear", footprint.reduce((s, i) => s + (i.quantity || 0), 0)).split("  ")[0] });
    }
    const counts = new Map<string, number>();
    for (const i of items) if (i.kind === "count") counts.set(i.classification_id, (counts.get(i.classification_id) || 0) + (i.quantity || 0));
    for (const [id, n] of counts) {
      const c = classById.get(id);
      rows.push({ key: id, label: c?.name || "Count", color: c?.color || "#888", ids: [id], value: formatQty("count", n).split("  ")[0] });
    }
    const areas = items.filter((i) => i.kind === "area");
    if (areas.length) {
      const ids = [...new Set(areas.map((i) => i.classification_id))];
      rows.push({ key: "areas", label: "Areas", color: classById.get(ids[0])?.color || "#a855f7", ids,
        value: formatQty("area", areas.reduce((s, i) => s + (i.quantity || 0), 0)).split("  ")[0] });
    }
    return rows;
  }, [items, classById]);

  const runTakeoff = () => {
    if (preset !== "rooms") onRescan();
    if (preset !== "walls") onFindRooms();
  };
  const autoBlocked = locked || (preset !== "rooms" && !verified);

  const sel = items.find((i) => i.id === selectedId) || null;
  const selClass = sel ? classById.get(sel.classification_id) : undefined;
  const ev = (sel?.evidence || {}) as { kind?: string; height_ft?: number; height_label?: string; face?: string;
    parts?: { share: number; height_ft: number; height_label?: string }[] };
  const heightLabel = ev.parts?.length
    ? ev.parts.map((part) => part.height_label || `${part.height_ft} ft`).join(" · ")
    : ev.height_label || (ev.height_ft ? `${ev.height_ft} ft` : "Not set");
  const isWall = sel?.kind === "linear" && ev.kind === "wall_run";

  return (
    <aside className={`rp side ${open ? "" : "shut"}`} aria-label="Takeoff panel" aria-hidden={!open}>
      <div className="rp-tabs" role="tablist">
        <button type="button" role="tab" aria-selected={tab === "takeoff"} className={tab === "takeoff" ? "on" : ""} onClick={() => onTab("takeoff")}>Takeoff</button>
        <button type="button" role="tab" aria-selected={tab === "walls"} className={tab === "walls" ? "on" : ""} onClick={() => onTab("walls")}>Walls</button>
      </div>

      <div className="rp-body side-body">
        {tab === "takeoff" && (
          <>
            <section className="rp-card">
              <h3>Drawing Analysis</h3>
              <div className={`rp-status ${analysis.cls}`}>
                <i><Icon name={analysis.icon} size={14} /></i>
                <div><b>{analysis.title}</b><span>{analysis.text}</span></div>
                <button type="button" className="rp-ghost" disabled={locked || !workflow?.scale_verified} onClick={onRescan}
                  title={workflow?.scale_verified ? "Search this plan for its wall tags again" : "Verify the scale first"}>
                  <Icon name="refresh" size={14} />Re-analyze
                </button>
              </div>
            </section>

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
                <h3><Icon name="sparkle" size={14} /> Auto Measure <span className="rp-ai">AI</span></h3>
              </div>
              <label className="rp-preset">
                <span>Preset:</span>
                <select value={preset} onChange={(e) => setPreset(e.target.value as AutoPreset)} aria-label="What to measure">
                  {AUTO_PRESETS.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
                </select>
              </label>
              <button type="button" className="rp-primary rp-wide" disabled={autoBlocked} onClick={runTakeoff}
                title={autoBlocked && !locked ? "Verify the scale first" : AUTO_PRESETS.find((p) => p.id === preset)?.hint}>
                <Icon name="next" size={14} />Run Takeoff
              </button>
            </section>

            <section className="rp-card">
              <h3>Detected Quantities</h3>
              {quantities.length ? (
                <ul className="rp-qty">
                  {quantities.map((r) => {
                    const shown = r.ids.some((id) => !hidden.has(id));
                    return (
                      <li key={r.key} className={shown ? "" : "off"}>
                        <i style={{ background: r.color }} aria-hidden="true" />
                        <span>{r.label}</span>
                        <b>{r.value}</b>
                        <button type="button" onClick={() => onShow(r.ids, !shown)} aria-pressed={shown} title={shown ? "Hide on the plan" : "Show on the plan"}
                          aria-label={`${shown ? "Hide" : "Show"} ${r.label}`}><Icon name={shown ? "eye" : "eyeoff"} size={14} /></button>
                      </li>
                    );
                  })}
                </ul>
              ) : <p className="rp-muted">Nothing is measured on this plan yet.</p>}
            </section>

            {legendTree}
          </>
        )}

        {tab === "walls" && (
          <>
            {floorsTree}

            {sel && (
            <section className="rp-card">
              <div className="rp-head">
                <h3><i className="rp-swatch" style={{ background: selClass?.color || "#888" }} />{selClass?.tag || selClass?.name || "Item"}</h3>
                <span className="rp-badge">{sel.kind === "linear" ? (isWall ? "Wall" : "Line") : sel.kind === "area" ? "Area" : "Count"}</span>
              </div>
              {selClass?.name && selClass.name !== selClass.tag && <p className="rp-muted">{selClass.name}</p>}
              <dl className="rp-props">
                <dt>Quantity</dt><dd>{formatQty(sel.kind, sel.quantity).split("  ")[0]}</dd>
                {sel.kind === "linear" && <><dt>Height</dt><dd>{heightLabel}</dd></>}
                {isWall && <><dt>Trace</dt><dd>{ev.face ? "Double (one per face)" : "Single"}</dd></>}
                <dt>Points</dt><dd>{sel.points.length}</dd>
                {sel.holes?.length ? <><dt>Cutouts</dt><dd>{sel.holes.length}</dd></> : null}
                <dt>Drawn</dt><dd>{new Date(sel.created_at).toLocaleString()}</dd>
              </dl>
              <div className="rp-actions">
                {isWall && <button type="button" className="rp-ghost" onClick={() => onMaterials(sel.id)}><Icon name="layers" size={14} />Materials</button>}
                {isWall && <button type="button" className="rp-ghost" onClick={() => onHeights(sel.id)}><Icon name="resize" size={14} />Split heights</button>}
                {isWall && !ev.face && <button type="button" className="rp-ghost" onClick={() => onDouble(sel.id)}><Icon name="double" size={14} />Double trace</button>}
                <button type="button" className="rp-ghost rp-danger" onClick={() => onDelete(sel.id)}><Icon name="trash" size={14} />Delete</button>
              </div>
            </section>
            )}
            {!sel && <p className="rp-muted rp-pad">Select a wall on the plan to change its materials, split its height or double trace it.</p>}
          </>
        )}
      </div>
    </aside>
  );
}
