"use client";

import { useEffect, useState } from "react";
import Icon from "@/components/layout/Icon";
import type { Classification, Sheet, SheetSummary, TakeoffItem } from "@/lib/types";
import { netOf, quantityText } from "../lib/quantity";

const COLOURS = ["#ef4444", "#f97316", "#fce011", "#22c55e", "#06b6d4", "#3b82f6", "#a855f7", "#ec4899"];
const n = (value: number) => (Math.round(value * 10) / 10).toLocaleString();

/**
 * One list for the whole project, like the drywall floor tree: every floor plan as a folder, each with its flooring
 * conditions in their colours. The plan on screen opens down to its single pieces.
 */
export default function FlooringTree({ sheets, floors, classes, currentId, items, hidden, onShow, onColor, onDraw, onOpenPlan,
  open, onToggle, selectedId, onSelectPiece, onRemovePiece }: {
  sheets: Sheet[]; floors: SheetSummary[] | null; classes: Classification[]; currentId: string; items: TakeoffItem[];
  hidden: Set<string>; onShow: (ids: string[], show: boolean) => void;
  onColor: (id: string, color: string) => void;
  onDraw: (c: Classification) => void;
  onOpenPlan: (sheetId: string) => void;
  open: Record<string, boolean>; onToggle: (key: string, open: boolean) => void;
  selectedId: string | null; onSelectPiece: (id: string) => void; onRemovePiece: (id: string) => void;
}) {
  const [picking, setPicking] = useState<string | null>(null);
  const byId = new Map(classes.map((c) => [c.id, c]));
  const quantities = new Map((floors || []).map((f) => [f.sheet_id, f.rows]));
  const plans = sheets.filter((s) => s.id === currentId || quantities.has(s.id) || s.sheet_type === "floor_plan");
  const used = new Set((floors || []).flatMap((f) => f.rows.map((r) => r.classification_id)));
  const allShown = [...used].every((id) => !hidden.has(id));
  const rootOpen = open.root ?? true;

  // A piece selected on the plan opens its condition here.
  const selectedCondition = items.find((x) => x.id === selectedId)?.classification_id;
  useEffect(() => {
    if (selectedCondition) onToggle(`${currentId}:${selectedCondition}`, true);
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

  return (
    <div className="tt" role="tree" aria-label="Floor plans and their floors">
      <div className="tt-row tt-root">
        <button type="button" className="tt-name" aria-expanded={rootOpen} onClick={() => onToggle("root", !rootOpen)}>
          <i className="tt-chev" aria-hidden="true" /><Icon name="folder" size={15} /><span>Floor plans</span>
        </button>
        <em>{plans.length}</em>
        {used.size > 0 && (
          <button type="button" className={`tt-ib ${allShown ? "" : "off"}`} onClick={() => onShow([...used], !allShown)}
            title={allShown ? "Hide every condition" : "Show every condition"} aria-label={allShown ? "Hide every condition" : "Show every condition"}>
            <Icon name="eye" size={14} />
          </button>
        )}
      </div>
      {rootOpen && plans.map((s) => {
        const rows = quantities.get(s.id) || [];
        const here = s.id === currentId;
        const isOpen = open[s.id] ?? (here || rows.length > 0);
        const name = `${s.number} ${s.title && s.title !== s.number ? s.title : ""}`.trim();
        return (
          <div key={s.id} className="tt-plan" role="treeitem" aria-expanded={isOpen} aria-selected={here}>
            <div className={`tt-row ${here ? "here" : ""}`}>
              <button type="button" className="tt-name" aria-expanded={isOpen} onClick={() => onToggle(s.id, !isOpen)} title={name}>
                <i className="tt-chev" aria-hidden="true" /><Icon name="folder" size={14} /><span>{name}</span>
              </button>
              <em title="Items on this plan">{rows.reduce((sum, r) => sum + r.item_count, 0)}</em>
              {eye(rows.map((r) => r.classification_id), "this plan's conditions")}
              {!here && (
                <button type="button" className="tt-ib" onClick={() => onOpenPlan(s.id)} title="Open this plan" aria-label={`Open ${name}`}>
                  <Icon name="next" size={14} />
                </button>
              )}
            </div>
            {isOpen && (
              <div role="group" className="tt-types">
                {rows.length === 0 && (
                  <p className="tt-empty">{!floors ? "Reading quantities…" : here ? "Nothing measured yet. Add a condition and draw it." : "Nothing measured on this plan yet."}</p>
                )}
                {rows.map((r) => {
                  const c = byId.get(r.classification_id);
                  const color = c?.color || r.color;
                  const key = `${s.id}:${r.classification_id}`;
                  const isOff = hidden.has(r.classification_id);
                  const own = here ? items.filter((x) => x.classification_id === r.classification_id) : [];
                  return (
                    <div key={r.classification_id} className={`tt-type ${isOff ? "off" : ""}`}>
                      <div className="tt-row">
                        <button type="button" className="tt-name" aria-expanded={!!open[key]} onClick={() => onToggle(key, !open[key])} title={r.name}>
                          <i className="tt-chev" aria-hidden="true" /><span>{r.name}</span>
                          <small>{n(r.quantity)} {r.unit}</small>
                        </button>
                        <em>{r.item_count}</em>
                        <button type="button" className="tt-dot" style={{ background: color }} onClick={() => setPicking((v) => (v === key ? null : key))}
                          title="Change colour (on every plan)" aria-label={`Colour of ${r.name}`} aria-expanded={picking === key} />
                        {eye([r.classification_id], r.name)}
                        {here && c && (
                          <button type="button" className="tt-ib tt-add" onClick={() => onDraw(c)} title={`Draw more ${r.name}`} aria-label={`Draw more ${r.name}`}>
                            <Icon name="plus" size={13} />
                          </button>
                        )}
                      </div>
                      {picking === key && (
                        <div className="tt-colors" role="group" aria-label={`Colours for ${r.name}`}>
                          {COLOURS.map((hex) => (
                            <button key={hex} type="button" className={hex.toLowerCase() === color.toLowerCase() ? "on" : ""} style={{ background: hex }}
                              aria-label={`Use ${hex}`} onClick={() => { setPicking(null); onColor(r.classification_id, hex); }} />
                          ))}
                          <label title="Any other colour">+
                            <input type="color" defaultValue={color} aria-label={`Pick another colour for ${r.name}`}
                              onBlur={(e) => { if (e.target.value.toLowerCase() !== color.toLowerCase()) onColor(r.classification_id, e.target.value); setPicking(null); }} />
                          </label>
                        </div>
                      )}
                      {open[key] && c && own.length > 0 && (
                        <ul className="tk-runs">
                          {own.map((it, i) => (
                            <li key={it.id} className={`tk-run ${it.id === selectedId ? "on" : ""}`}>
                              <div className="tk-run-head">
                                <button type="button" className="tk-pick" onClick={() => onSelectPiece(it.id)}>
                                  {it.kind === "area" ? "Area" : it.kind === "linear" ? "Line" : "Count"} {i + 1} · {quantityText(c, it.quantity === null ? null : netOf(c, it))}
                                </button>
                                <button type="button" className="tk-ib tk-del" onClick={() => onRemovePiece(it.id)} title="Delete this piece" aria-label="Delete this piece">
                                  <Icon name="trash" size={13} />
                                </button>
                              </div>
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
