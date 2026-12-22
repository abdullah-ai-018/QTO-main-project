"use client";

import { useState } from "react";
import Icon from "@/components/layout/Icon";
import type { Classification } from "@/lib/types";
import type { ConditionType } from "../lib/conditionTypes";

/** The flooring conditions of a project, in the right panel: pick the one being drawn, or add one from the estimator's
 *  list. */
export default function FlooringConditions({ types, tileHeights, conditions, activeId, busy, onAdd, onPick, onDelete, onEdit }: {
  types: ConditionType[];
  /** The wall tile heights the estimator chooses from. */
  tileHeights: { ft: number; label: string }[];
  conditions: Classification[];
  activeId: string | null;
  busy: boolean;
  onAdd: (type: ConditionType, name: string, heightFt?: number) => void;
  onPick: (c: Classification) => void;
  onDelete: (condition: Classification) => void;
  onEdit: (condition: Classification, body: { name?: string; height_ft?: number }) => void;
}) {
  const [adding, setAdding] = useState<ConditionType | null>(null);
  const [key, setKey] = useState("");
  const [name, setName] = useState("");
  const [height, setHeight] = useState(""); // wall tile only, and never picked for the estimator

  const active = conditions.find((c) => c.id === activeId) || null;

  const close = () => { setAdding(null); setKey(""); setName(""); setHeight(""); };

  return (
    <section className="rp-card">
      <div className="rp-head">
        <h3>Flooring conditions</h3>
        <span className="rp-badge">{conditions.length}</span>
      </div>
      {conditions.length === 0 && <p className="rp-muted">Add a condition, then draw it on the plan.</p>}
      {conditions.length > 0 && (
        <ul className="rp-qty">
          {conditions.map((c) => (
            <li key={c.id} className={c.id === activeId ? "fl-on" : ""}>
              <i style={{ background: c.color }} aria-hidden="true" />
              <button type="button" className="fl-pick" onClick={() => onPick(c)} aria-pressed={c.id === activeId}
                title="Draw this condition">{c.name}</button>
              <button type="button" onClick={() => onDelete(c)} disabled={busy} aria-label={`Delete ${c.name}`}
                title="Delete this condition and every piece measured under it, on all sheets"><Icon name="trash" size={13} /></button>
            </li>
          ))}
        </ul>
      )}

      {active && (
        <div className="fl-add-form">
          <input key={`${active.id}:${active.name}`} className="fl-input" defaultValue={active.name} aria-label="Name of the selected condition"
            onBlur={(e) => { const v = e.target.value.trim(); if (v && v !== active.name) onEdit(active, { name: v }); }}
            onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); }} />
          {active.tag === "wall_tile" && (
            <select className="fl-input" aria-label="Tile height of the selected condition" value={tileHeights.find((h) => Math.abs(h.ft - active.height_ft) < 0.01)?.ft ?? ""}
              onChange={(e) => onEdit(active, { height_ft: Number(e.target.value) })}>
              <option value="" disabled>{active.height_ft} ft</option>
              {tileHeights.map((h) => <option key={h.label} value={h.ft}>{h.label}</option>)}
            </select>
          )}
        </div>
      )}

      <label className="rp-preset">
        <span>Add:</span>
        <select value={key} aria-label="Condition to add" disabled={busy || !types.length}
          onChange={(e) => { const t = types.find((x) => x.key === e.target.value) || null; setKey(e.target.value); setAdding(t); setName(""); setHeight(""); }}>
          <option value="">Choose a condition…</option>
          {types.map((t) => <option key={t.key} value={t.key}>{t.label} ({t.unit})</option>)}
        </select>
      </label>
      {adding && (
        <form className="fl-add-form" onSubmit={(e) => {
          e.preventDefault();
          onAdd(adding, name.trim() || adding.label, adding.key === "wall_tile" ? Number(height) : undefined);
          close();
        }}>
          <input className="fl-input" value={name} autoFocus placeholder={adding.label} aria-label={`${adding.label} name`}
            onChange={(e) => setName(e.target.value)} />
          {adding.key === "wall_tile" && (
            <select className="fl-input" required value={height} aria-label="Tile height" onChange={(e) => setHeight(e.target.value)}>
              <option value="" disabled>Choose a tile height</option>
              {tileHeights.map((h) => <option key={h.label} value={h.ft}>{h.label}</option>)}
            </select>
          )}
          <p className="rp-muted">{adding.hint}</p>
          <div className="rp-two">
            <button type="submit" className="rp-primary" disabled={busy}>Add</button>
            <button type="button" className="rp-ghost" onClick={close}>Cancel</button>
          </div>
        </form>
      )}
    </section>
  );
}
