"use client";

import { useEffect, useState } from "react";
import Icon from "@/components/layout/Icon";
import { formatQty } from "@/lib/geometry";
import type { Classification, Sheet, SheetSummary, TakeoffItem, WallTakeoff, WallTakeoffTag } from "@/lib/types";
import { materials, WallDetail, type RunActions } from "./TakeoffPanel";

interface Props extends RunActions {
  /** "floors": the floor plans with their traced walls and totals. "legend": only the legend wall types. Default: both. */
  part?: "floors" | "legend";
  sheets: Sheet[];
  floors: SheetSummary[] | null;
  classes: Classification[];
  currentId: string;
  /** The plan on screen: its walls, the legend wall types and everything drawn on it. */
  takeoff: WallTakeoff | null;
  items: TakeoffItem[];
  scaleVerified: boolean;
  hidden: Set<string>;
  /** Show or hide these wall types, on every floor plan. */
  onShow: (ids: string[], show: boolean) => void;
  onColor: (id: string, color: string) => void;
  /** Draw more of this wall type or area on the plan on screen. */
  onDraw: (c: Classification) => void;
  /** Trace a wall type of the legend that has no wall on this plan yet. */
  onTraceTag: (tag: string) => void;
  /** Look for the printed wall tags on this plan again. */
  onRescan: () => void;
  rescanning: boolean;
  onOpenPlan: (sheetId: string) => void;
  /** The folders that are open, kept by the page so they stay as they were on every plan. */
  open: Record<string, boolean>;
  onToggle: (key: string, open: boolean) => void;
}

const n = (value: number, digits = 1) => (Math.round(value * 10 ** digits) / 10 ** digits).toLocaleString();
const FALLBACK = ["#ef4444", "#f97316", "#fce011", "#22c55e", "#06b6d4", "#3b82f6", "#a855f7", "#ec4899"];

/**
 * One list for the whole project: every floor plan as a folder, each with its wall types in their colours. The plan on
 * screen opens down to its single walls, and shows the legend wall types still to trace. The eye and the colour belong
 * to the wall type, so a change made here is the same on every floor plan.
 */
export default function TakeoffTree(props: Props) {
  const { sheets, floors, classes, currentId, takeoff, items, scaleVerified, hidden, onShow, onColor, onDraw, onTraceTag,
    onRescan, rescanning, onOpenPlan, open, onToggle, selectedId, part } = props;
  const [picking, setPicking] = useState<string | null>(null); // "sheet:type" whose colours are showing
  const byId = new Map(classes.map((c) => [c.id, c]));
  const quantities = new Map((floors || []).map((f) => [f.sheet_id, f.rows]));
  const plans = sheets.filter((s) => s.id === currentId || quantities.has(s.id) || /floor.?plan/i.test(s.sheet_type || ""));
  const used = new Set((floors || []).flatMap((f) => f.rows.map((r) => r.classification_id)));
  const allShown = [...used].every((id) => !hidden.has(id));
  const rootOpen = open.root ?? true;
  const palette = takeoff?.palette.length ? takeoff.palette : FALLBACK;

  // A wall selected on the plan opens its wall type here, so its details are on screen.
  const selectedType = items.find((x) => x.id === selectedId)?.classification_id;
  useEffect(() => {
    if (selectedType) onToggle(`${currentId}:${selectedType}`, true);
    // Only a new selection opens the folder; closing it again by hand must stick.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedId]);

  const eye = (ids: string[], label: string) => {
    const show = ids.length > 0 && ids.every((id) => hidden.has(id));
    return (
      <button type="button" className={`tt-ib ${show ? "off" : ""}`} disabled={!ids.length} onClick={() => onShow(ids, show)}
        aria-pressed={!show} title={show ? `Show ${label} on every plan` : `Hide ${label} on every plan`} aria-label={show ? `Show ${label}` : `Hide ${label}`}>
        <Icon name="eye" size={14} />
      </button>
    );
  };

  /** The legend wall types with no wall on this plan yet. */
  const toTrace = (rows: SheetSummary["rows"]): WallTakeoffTag[] => {
    const traced = new Set(rows.map((r) => r.tag.toLowerCase()));
    return (takeoff?.tags || []).filter((t) => !traced.has(t.tag.toLowerCase()));
  };

  /** The legend wall types still to trace on the open plan, with the search that reads the wall tags again. */
  const legendBlock = (sheetId: string, legend: WallTakeoffTag[]) => {
    const legendOpen = open[`${sheetId}:legend`] ?? true;
    return (
      <div className="tt-legend">
  <div className="tt-row">
    <button type="button" className="tt-name" aria-expanded={legendOpen} onClick={() => onToggle(`${sheetId}:legend`, !legendOpen)}>
      <i className="tt-chev" aria-hidden="true" /><span>Legend wall types</span>
    </button>
    {scaleVerified && <em>{legend.length}</em>}
    <button type="button" className="tt-ib" disabled={!scaleVerified || rescanning} onClick={onRescan}
      title={scaleVerified ? "Search this plan for its wall tags again" : "Verify the scale first"} aria-label="Search for wall tags again">
      <Icon name="search" size={13} />
    </button>
  </div>
  {legendOpen && (!scaleVerified ? (
    <p className="tt-empty">Verify the scale above. The wall tags then show on the plan and here.</p>
  ) : !takeoff ? (
    <p className="tt-empty">Reading the legend…</p>
  ) : takeoff.tags.length === 0 ? (
    <p className="tt-empty">No wall types were read from the legend yet.</p>
  ) : (
    <ul>
      {legend.map((t) => (
        <li key={t.tag}>
          <i style={{ background: t.color || "transparent" }} aria-hidden="true" />
          <span title={t.description || t.tag}><b>{t.tag}</b> {t.description}</span>
          <button type="button" className="tt-ib tt-add" onClick={() => onTraceTag(t.tag)} title={`Trace ${t.tag}`} aria-label={`Trace a ${t.tag} wall`}>
            <Icon name="plus" size={13} />
          </button>
        </li>
      ))}
    </ul>
  ))}
</div>
    );
  };

  // Only the legend wall types: the Takeoff section shows them, the Walls section shows the floor plans with their traced walls.
  if (part === "legend") {
    const rows = quantities.get(currentId) || [];
    return <div className="tt" role="tree" aria-label="Legend wall types">{legendBlock(currentId, toTrace(rows))}</div>;
  }

  return (
    <div className="tt" role="tree" aria-label="Floor plans and their walls">
      <div className="tt-row tt-root">
        <button type="button" className="tt-name" aria-expanded={rootOpen} onClick={() => onToggle("root", !rootOpen)}>
          <i className="tt-chev" aria-hidden="true" /><Icon name="folder" size={15} /><span>Floor plans</span>
        </button>
        <em>{plans.length}</em>
        {used.size > 0 && (
          <button type="button" className={`tt-ib ${allShown ? "" : "off"}`} onClick={() => onShow([...used], !allShown)}
            title={allShown ? "Hide every wall type" : "Show every wall type"} aria-label={allShown ? "Hide every wall type" : "Show every wall type"}>
            <Icon name="eye" size={14} />
          </button>
        )}
      </div>
      {rootOpen && plans.map((s) => {
        const rows = quantities.get(s.id) || [];
        const here = s.id === currentId;
        const isOpen = open[s.id] ?? (here || rows.length > 0);
        const name = `${s.number} ${s.title && s.title !== s.number ? s.title : ""}`.trim();
        const legend = here ? toTrace(rows) : [];
        return (
          <div key={s.id} className="tt-plan" role="treeitem" aria-expanded={isOpen} aria-selected={here}>
            <div className={`tt-row ${here ? "here" : ""}`}>
              <button type="button" className="tt-name" aria-expanded={isOpen} onClick={() => onToggle(s.id, !isOpen)} title={name}>
                <i className="tt-chev" aria-hidden="true" /><Icon name="folder" size={14} /><span>{name}</span>
              </button>
              <em title="Items on this plan">{rows.reduce((sum, r) => sum + r.item_count, 0)}</em>
              {eye(rows.map((r) => r.classification_id), "this plan's wall types")}
              {!here && (
                <button type="button" className="tt-ib" onClick={() => onOpenPlan(s.id)} title="Open this plan" aria-label={`Open ${name}`}>
                  <Icon name="next" size={14} />
                </button>
              )}
            </div>
            {isOpen && (
              <div role="group" className="tt-types">
                {rows.length === 0 && (
                  <p className="tt-empty">{!floors ? "Reading quantities…" : here ? "Nothing traced yet. Pick the Wall tool and trace a wall." : "Nothing traced on this plan yet."}</p>
                )}
                {rows.map((r) => {
                  const c = byId.get(r.classification_id);
                  const color = c?.color || r.color;
                  const key = `${s.id}:${r.classification_id}`;
                  const label = r.tag || r.name;
                  const isOff = hidden.has(r.classification_id);
                  const wall = here ? takeoff?.rows.find((x) => x.classification_id === r.classification_id) : undefined;
                  const own = here ? items.filter((x) => x.classification_id === r.classification_id) : [];
                  return (
                    <div key={r.classification_id} className={`tt-type ${isOff ? "off" : ""}`}>
                      <div className="tt-row">
                        <button type="button" className="tt-name" aria-expanded={!!open[key]} onClick={() => onToggle(key, !open[key])} title={r.name}>
                          <i className="tt-chev" aria-hidden="true" /><span>{label}</span>
                          <small>{n(r.quantity)} {r.unit}</small>
                        </button>
                        <em>{r.item_count}</em>
                        <button type="button" className="tt-dot" style={{ background: color }} onClick={() => setPicking((v) => (v === key ? null : key))}
                          title="Change colour (on every plan)" aria-label={`Colour of ${label}`} aria-expanded={picking === key} />
                        {eye([r.classification_id], label)}
                        {here && c && (
                          <button type="button" className="tt-ib tt-add" onClick={() => onDraw(c)} title={`Draw more ${label}`} aria-label={`Draw more ${label}`}>
                            <Icon name="plus" size={13} />
                          </button>
                        )}
                      </div>
                      {picking === key && (
                        <div className="tt-colors" role="group" aria-label={`Colours for ${label}`}>
                          {palette.map((hex) => (
                            <button key={hex} type="button" className={hex.toLowerCase() === color.toLowerCase() ? "on" : ""} style={{ background: hex }}
                              aria-label={`Use ${hex}`} onClick={() => { setPicking(null); onColor(r.classification_id, hex); }} />
                          ))}
                          <label title="Any other colour">+
                            <input type="color" defaultValue={color} aria-label={`Pick another colour for ${label}`}
                              onBlur={(e) => { if (e.target.value.toLowerCase() !== color.toLowerCase()) onColor(r.classification_id, e.target.value); setPicking(null); }} />
                          </label>
                        </div>
                      )}
                      {open[key] && (wall ? (
                        <WallDetail row={wall} selectedId={selectedId} onRemoveRun={props.onRemoveRun} onSelectRun={props.onSelectRun} onShowMaterials={props.onShowMaterials} />
                      ) : own.length ? (
                        <ul className="tk-runs">
                          {own.map((it, index) => (
                            <li key={it.id} className={`tk-run ${selectedId === it.id ? "on" : ""}`}>
                              <div className="tk-run-head">
                                <button className="tk-pick" onClick={() => props.onSelectRun(it.id)}>
                                  {index + 1}. {it.quantity === null ? "set the scale to measure" : formatQty(it.kind, it.quantity)}
                                </button>
                                <button className="tk-ib tk-del" onClick={() => props.onRemoveRun(it.id)} title="Remove" aria-label={`Remove ${label} ${index + 1}`}><Icon name="trash" size={14} /></button>
                              </div>
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <dl className="tt-more">
                          <dt>Quantity</dt><dd>{n(r.quantity)} {r.unit}</dd>
                          {r.board_sqft > 0 && <><dt>Board</dt><dd>{n(r.board_sqft, 0)} sq ft · {r.board_sheets} sheets</dd></>}
                          {r.studs > 0 && <><dt>Studs</dt><dd>{r.studs}</dd></>}
                        </dl>
                      ))}
                    </div>
                  );
                })}
                {here && takeoff && takeoff.rows.length > 0 && (
                  <p className="tk-total"><b>Floor total</b>{materials(takeoff.totals.floor)}</p>
                )}
                {here && part !== "floors" && legendBlock(s.id, legend)}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
