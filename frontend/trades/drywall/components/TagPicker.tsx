"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import Icon from "@/components/layout/Icon";
import { api } from "@/lib/api";
import { parseFeet } from "@/lib/geometry";
import { usePopup } from "@/lib/popup";
import type { Point, WallTakeoffTag } from "@/lib/types";
import { LowWallHeight, SectionChips, useSectionHeights, variantHeight } from "./SectionHeights";

/** The heights the drawings print for this floor (GET /sheets/{id}/heights). */
export interface FloorHeight {
  group: string;
  group_label: string;
  label: string;
  value: string;
  feet: number;
  from: string;
  to: string;
  room: string;
  line: string;
  sources: { sheet: string; page: number }[];
  for_this_floor: boolean;
}

/** How high this wall goes: the label says what it is (floor to floor, to deck, to ceiling...). */
export interface WallHeight {
  feet: number;
  label: string;
}

export function manualWallHeight(value: string): WallHeight | null {
  const text = value.trim();
  const inches = /^(\d+(?:\.\d+)?)\s*(?:"|″|in)$/i.exec(text);
  const feet = inches ? Number(inches[1]) / 12 : parseFeet(text);
  return feet && feet <= 200 ? { feet, label: `Manual: ${text}` } : null;
}

const GROUP_ORDER = ["floor_to_floor", "ceiling", "deck", "labeled", "ceiling_note", "other_vertical"];

/** The heights the drawings print for this floor, or null while they load. Shared with the wall-heights dialog. */
export function useFloorHeights(sheetId: string): FloorHeight[] | null {
  const [list, setList] = useState<FloorHeight[] | null>(null);
  useEffect(() => {
    let live = true;
    api<{ heights: FloorHeight[] }>(`/sheets/${sheetId}/heights`)
      .then((data) => { if (live) setList(data.heights || []); })
      .catch(() => { if (live) setList([]); });
    return () => { live = false; };
  }, [sheetId]);
  return list;
}

/** The heights grouped for display (floor to floor, ceiling, deck...), in the order an estimator looks for them. */
export function groupHeights(list: FloorHeight[] | null) {
  const out: { key: string; label: string; items: FloorHeight[] }[] = [];
  const sorted = [...(list || [])].sort((a, b) => GROUP_ORDER.indexOf(a.group) - GROUP_ORDER.indexOf(b.group));
  for (const h of sorted) {
    const found = out.find((g) => g.key === h.group);
    if (found) found.items.push(h); else out.push({ key: h.group, label: h.group_label, items: [h] });
  }
  return out;
}

/** The wall height a printed height chip stands for. */
export function heightOf(h: FloorHeight): WallHeight {
  return { feet: h.feet, label: `${h.group_label}: ${h.value}${h.room ? ` (${h.room})` : ""}` };
}

/** Whether a printed height chip is the one chosen. The same figure can be printed under two headings, so the heading
 *  has to match too ("Floor to floor 14'-10\"" is the label of the height chosen by default). */
export function isHeight(height: WallHeight, h: FloorHeight): boolean {
  return Math.abs(height.feet - h.feet) < 0.01
    && (height.label === heightOf(h).label || (h.group === "floor_to_floor" && height.label === `Floor to floor ${h.value}`));
}

/** The printed height that matches what a wall type's legend says ("deck" or "ceiling"), if the floor has one. */
export function hintedHeight(hint: string | null | undefined, list: FloorHeight[] | null): FloorHeight | null {
  if (!list || (hint !== "deck" && hint !== "ceiling")) return null;
  const matches = (h: FloorHeight) => h.group === hint || `${h.group_label} ${h.label}`.toLowerCase().includes(hint);
  return list.find((h) => matches(h) && h.for_this_floor) || list.find(matches) || null;
}

interface Props {
  sheetId: string;
  palette: string[];
  tags: WallTakeoffTag[];
  lengthFt: number | null;
  points: Point[];
  onSave: (tag: string, color: string, custom: { description: string } | undefined, height: WallHeight) => Promise<boolean>;
  onCancel: () => void;
  /** The wall type read from the tag printed nearest to the traced wall (or the last one used): already chosen, so
   * the estimator only presses Enter. */
  suggested?: { tag: string; why: string } | null;
}

/**
 * Opens right after the estimator finishes tracing a wall: pick the colour, then which legend wall type it is.
 * A wall type that already has a colour brings it back by itself, so the same wall type is always the same colour.
 */
export default function TagPicker({ sheetId, palette, tags, lengthFt, points, onSave, onCancel, suggested }: Props) {
  const box = usePopup<HTMLDivElement>(onCancel); // Escape or the X closes it; nothing is saved
  const floorHeights = useFloorHeights(sheetId);
  const [selectedHeight, setHeight] = useState<WallHeight | null>(null);
  const [typed, setTyped] = useState("");
  const [checkingLow, setCheckingLow] = useState(false);
  const chosenByHand = useRef(false);
  const heightGroups = useMemo(() => groupHeights(floorHeights), [floorHeights]);
  const first = suggested ? tags.find((t) => t.tag === suggested.tag) || null : null;
  // A wall type with no colour yet gets the first colour no other wall type uses.
  const freeColor = palette.find((c) => !tags.some((t) => t.color?.toLowerCase() === c.toLowerCase())) || palette[0] || null;
  const [tag, setTag] = useState<string | null>(first ? first.tag : null);
  const [color, setColor] = useState<string | null>(first ? first.color || freeColor : null);
  const [query, setQuery] = useState("");
  const [saving, setSaving] = useState(false);
  const [mine, setMine] = useState(false);
  const [mineName, setMineName] = useState("");
  const [mineNote, setMineNote] = useState("");
  const search = useRef<HTMLInputElement>(null);

  const chosen = tags.find((t) => t.tag === tag) || null;
  const hint = chosen?.height_hint || null;
  const hinted = hintedHeight(hint, floorHeights);
  // Until the estimator picks a height, the usual answer is chosen: what the legend says for this wall type (deck or
  // ceiling) when the floor prints it, else the floor-to-floor height. The estimator only confirms it.
  useEffect(() => {
    if (chosenByHand.current || floorHeights === null) return;
    const usual = floorHeights.find((h) => h.group === "floor_to_floor" && h.for_this_floor) || floorHeights.find((h) => h.group === "floor_to_floor");
    if (hinted) setHeight(heightOf(hinted));
    else if (usual) setHeight({ feet: usual.feet, label: `Floor to floor ${usual.value}` });
  }, [floorHeights, hinted?.value, hinted?.group]); // eslint-disable-line react-hooks/exhaustive-deps
  const visible = useMemo(() => {
    const q = query.trim().toLowerCase();
    return q ? tags.filter((t) => `${t.tag} ${t.description || ""} ${t.category || ""}`.toLowerCase().includes(q)) : tags;
  }, [tags, query]);
  const usedBy = (c: string) => tags.find((t) => t.color?.toLowerCase() === c.toLowerCase() && t.tag !== tag)?.tag;
  const recolours = !!(chosen?.color && color && chosen.color.toLowerCase() !== color.toLowerCase());
  const name = mine ? mineName.trim().slice(0, 30) : tag;
  const height = typed.trim() ? manualWallHeight(typed) : selectedHeight;
  const ready = !!name && !!color && !!height && !saving && !checkingLow;
  const section = useSectionHeights(sheetId, mine ? null : tag);

  useEffect(() => search.current?.focus(), []);

  const heightStep = useRef<HTMLDivElement>(null);

  function pick(t: WallTakeoffTag) {
    setMine(false);
    setTag(t.tag);
    setColor(t.color || color || freeColor);
    // Step 3 (the height) is below the list: bring it into view so the estimator sees what is still missing before Save.
    requestAnimationFrame(() => heightStep.current?.scrollIntoView({ block: "nearest" }));
  }

  async function save() {
    if (!ready || !height || !name || !color) return;
    setSaving(true);
    const ok = await onSave(name, color, mine ? { description: mineNote.trim() } : undefined, height);
    if (!ok) setSaving(false);
  }

  return (
    <div ref={box} className="tp" role="dialog" aria-label="Which wall is this?" tabIndex={-1} data-modal
      onKeyDown={(e) => {
        if (e.key === "Enter" && ready && !(e.target instanceof HTMLButtonElement) && !e.nativeEvent.isComposing) {
          e.preventDefault();
          void save();
        }
      }}>
      <button type="button" className="ghost icon small popup-x" onClick={onCancel} aria-label="Close without saving" title="Close without saving (Esc)">
        <Icon name="close" size={14} />
      </button>
      <div className="tp-head">
        <strong>Which wall is this?</strong>
        <span className="xs muted">
          {lengthFt !== null ? `${lengthFt.toFixed(1)} ft` : ""}{lengthFt !== null && height ? ` × ${height.feet.toFixed(1)} ft = ${(lengthFt * height.feet).toFixed(0)} sq ft` : ""}
        </span>
      </div>

      {first && (
        <p className="tp-auto">
          <b>{first.tag}</b> was chosen for you ({suggested?.why}). Press <kbd>Enter</kbd> to save, or pick another type below.
          {first.sides && first.sides.kind !== "unknown" ? <span className="xs"> {first.sides.label}.</span> : null}
        </p>
      )}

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
                  <span className="muted xs"> {(t.category || t.description || "").toString().slice(0, 60)}</span>
                  {t.sides && t.sides.kind !== "unknown" ? (
                    <span className={`xs tp-sides ${t.sides.kind === "different" ? "tp-sides-diff" : ""}`}>{t.sides.label}</span>
                  ) : null}</span>
              </button>
            </li>
          ))}
          {visible.length === 0 && (
            <li className="xs muted">{tags.length ? "No wall type matches the search." : "No wall type was read from the legend. Add your own below."}</li>
          )}
        </ul>
      </div>

      <div className="tp-sec" ref={heightStep}>
        <span className="xs muted">3. How high does this wall go?</span>
        {hint === "deck" || hint === "ceiling" ? (
          <p className="tp-auto" role="note">
            The legend says this wall goes to the {hint}.{" "}
            {hinted ? `${hinted.value} is chosen for you (worked out from the legend, check it).` : `This floor prints no ${hint} height: pick or type one below.`}
          </p>
        ) : hint === "partial" ? (
          <p className="tp-auto" role="note">The legend says this is a partial-height wall (worked out from its text, check it). Type its height below.</p>
        ) : null}
        {/* The wall type's own heights come first: its sections, then the heights the floor prints for every wall. */}
        <SectionChips state={section} sheetId={sheetId} tag={name && !mine ? name : null}
          isOn={(v) => height !== null && height.label === variantHeight(v).label && Math.abs(height.feet - v.height_ft) < 0.01}
          onPick={(v) => { chosenByHand.current = true; setHeight(variantHeight(v)); setTyped(""); }} />
        <LowWallHeight key={name || "custom"} sheetId={sheetId} tag={name || ""} points={points}
          onStart={() => { chosenByHand.current = true; setTyped(""); setHeight(null); }}
          onChecking={setCheckingLow} onPick={(value) => { setTyped(""); setHeight(value); }} />
        {floorHeights === null ? <p className="xs muted" style={{ margin: "4px 0 0" }}>Reading the heights of this floor…</p> : null}
        {floorHeights !== null && heightGroups.length === 0 ? (
          <p className="xs muted" style={{ margin: "4px 0 0" }}>No height is printed for this floor. Type it below.</p>
        ) : null}
        {heightGroups.map((g) => (
          <div key={g.key} className="tp-hgroup">
            <span className="tp-hname">{g.label}</span>
            <div className="tp-hchips">
              {g.items.map((h) => {
                const what = [h.label, h.room, h.from && h.to ? `${h.from} to ${h.to}` : ""].filter(Boolean).join(" · ");
                const where = h.sources.map((x) => x.sheet).filter(Boolean).slice(0, 3).join(", ");
                const on = height !== null && isHeight(height, h);
                return (
                  <button key={`${h.group}-${h.value}-${h.room}-${h.from}-${h.label}`} type="button" className={`tp-hchip ${on ? "on" : ""}`}
                    title={`${what}${h.line ? ` · "${h.line}"` : ""} · sheet ${where}`}
                    onClick={() => { chosenByHand.current = true; setHeight(heightOf(h)); setTyped(""); }}>
                    <b>{h.value}</b>{h.room || h.label ? <span className="xs"> {h.room || h.label}</span> : null}
                  </button>
                );
              })}
            </div>
          </div>
        ))}
        <div className="tp-typed">
          <label className="xs muted">Manual wall height
            <input value={typed} maxLength={40} placeholder={`4'-6", 4.5 ft, or 18"`}
              onChange={(e) => setTyped(e.target.value)} aria-invalid={!!typed.trim() && !height} />
          </label>
          {!!typed.trim() && !height && <span className="xs warn">Enter a height greater than 0 and up to 200 ft.</span>}
        </div>
        {height ? <p className="xs" style={{ margin: "4px 0 0" }}>This wall: <b>{height.feet.toFixed(2)} ft</b> · {height.label}</p> : null}
        {height?.label.includes("measured by the system") ? (
          <p className="xs warn" role="note" style={{ margin: "4px 0 0" }}>Measured by the system from the section, not printed. Check it yourself on the floor plan.</p>
        ) : null}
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
          {saving ? "Saving…"
            : !color ? "Pick a colour"
            : !name ? (mine ? "Name the wall type" : "Pick a wall type")
            : !height ? "Pick a height"
            : `Save as ${name}`}
        </button>
      </div>
    </div>
  );
}
