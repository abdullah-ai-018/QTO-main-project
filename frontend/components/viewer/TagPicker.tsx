"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import type { WallTakeoffTag } from "@/lib/types";

interface Props {
  palette: string[];
  tags: WallTakeoffTag[];
  lengthFt: number | null;
  heightFt: number | null;
  onSave: (tag: string, color: string, custom?: { description: string }) => Promise<boolean>;
  onCancel: () => void;
}

/**
 * Opens right after the estimator finishes tracing a wall: pick the colour, then which legend wall type it is.
 * A wall type that already has a colour brings it back by itself, so the same wall type is always the same colour.
 */
export default function TagPicker({ palette, tags, lengthFt, heightFt, onSave, onCancel }: Props) {
  const [tag, setTag] = useState<string | null>(null);
  const [color, setColor] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [saving, setSaving] = useState(false);
  const [mine, setMine] = useState(false);
  const [mineName, setMineName] = useState("");
  const [mineNote, setMineNote] = useState("");
  const search = useRef<HTMLInputElement>(null);

  const chosen = tags.find((t) => t.tag === tag) || null;
  const visible = useMemo(() => {
    const q = query.trim().toLowerCase();
    return q ? tags.filter((t) => `${t.tag} ${t.description || ""} ${t.category || ""}`.toLowerCase().includes(q)) : tags;
  }, [tags, query]);
  const usedBy = (c: string) => tags.find((t) => t.color?.toLowerCase() === c.toLowerCase() && t.tag !== tag)?.tag;
  const recolours = !!(chosen?.color && color && chosen.color.toLowerCase() !== color.toLowerCase());
  const name = mine ? mineName.trim().slice(0, 30) : tag;
  const ready = !!name && !!color && !saving;

  useEffect(() => search.current?.focus(), []);

  function pick(t: WallTakeoffTag) {
    setMine(false);
    setTag(t.tag);
    if (t.color) setColor(t.color);
  }

  async function save() {
    if (!name || !color) return;
    setSaving(true);
    const ok = await onSave(name, color, mine ? { description: mineNote.trim() } : undefined);
    if (!ok) setSaving(false);
  }

  return (
    <div className="tp" role="dialog" aria-label="Which wall is this?"
      onKeyDown={(e) => { if (e.key === "Escape") onCancel(); if (e.key === "Enter" && ready) void save(); }}>
      <div className="tp-head">
        <strong>Which wall is this?</strong>
        <span className="xs muted">
          {lengthFt !== null ? `${lengthFt.toFixed(1)} ft` : ""}{lengthFt !== null && heightFt ? ` × ${heightFt.toFixed(1)} ft high = ${(lengthFt * heightFt).toFixed(0)} sq ft` : ""}
        </span>
      </div>

      <div className="tp-sec">
        <span className="xs muted">1. Colour</span>
        <div className="tp-palette" role="group" aria-label="Colour">
          {palette.map((c) => {
            const other = usedBy(c);
            return (
              <button key={c} type="button" className={`tp-swatch ${color?.toLowerCase() === c.toLowerCase() ? "on" : ""}`}
                style={{ background: c }} aria-pressed={color?.toLowerCase() === c.toLowerCase()} aria-label={`Colour ${c}`}
                title={other ? `Also used by ${other}` : c} onClick={() => setColor(c)}>
                {other ? <span className="tp-dot" /> : null}
              </button>
            );
          })}
        </div>
        {chosen?.color && !recolours && <p className="xs muted" style={{ margin: "4px 0 0" }}>{chosen.tag} already uses this colour, so it was filled in for you.</p>}
        {recolours && <p className="xs warn" style={{ margin: "4px 0 0" }}>This changes the colour of every {chosen?.tag} wall you traced before.</p>}
      </div>

      <div className="tp-sec">
        <span className="xs muted">2. Wall type from the legend</span>
        <input ref={search} value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search, for example 2A or concrete"
          aria-label="Search wall types" />
        <ul className="tp-tags">
          {visible.map((t) => (
            <li key={t.tag}>
              <button type="button" className={`cls-btn ${tag === t.tag ? "active" : ""}`} onClick={() => pick(t)} aria-pressed={tag === t.tag}>
                <span className="swatch" style={{ background: t.color || "transparent", border: t.color ? undefined : "1px dashed var(--rule)" }} />
                <span><b>{t.tag}</b>{t.custom ? <span className="xs"> (yours)</span> : null}
                  <span className="muted xs"> {(t.category || t.description || "").toString().slice(0, 60)}</span></span>
              </button>
            </li>
          ))}
          {visible.length === 0 && <li className="xs muted">No wall type matches.</li>}
        </ul>
      </div>

      <div className="tp-sec">
        {!mine ? (
          <button type="button" className="ghost small" onClick={() => { setMine(true); setTag(null); }}>
            + This wall is not in the legend: add my own wall type
          </button>
        ) : (
          <>
            <span className="xs muted">Your own wall type</span>
            <input value={mineName} onChange={(e) => setMineName(e.target.value)} maxLength={30} placeholder="Name, for example X1" aria-label="Wall type name" autoFocus />
            <input value={mineNote} onChange={(e) => setMineNote(e.target.value)} maxLength={300}
              placeholder="What it is, if you know (optional)" aria-label="Wall type description" />
            <p className="xs muted" style={{ margin: 0 }}>You can add its materials after you save it, or leave them for later.</p>
          </>
        )}
      </div>

      <div className="tp-actions">
        <button className="small" type="button" onClick={onCancel}>Cancel</button>
        <button className="small primary" type="button" disabled={!ready} onClick={save}>
          {saving ? "Saving…" : name ? `Save as ${name}` : mine ? "Name the wall type" : "Pick a wall type"}
        </button>
      </div>
    </div>
  );
}
