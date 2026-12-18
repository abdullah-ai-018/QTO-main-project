"use client";

import { useMemo, useState } from "react";
import Icon from "@/components/layout/Icon";
import { parseFeet } from "@/lib/geometry";
import { usePopup } from "@/lib/popup";
import type { Point, WallPart } from "@/lib/types";
import { LowWallHeight, SectionChips, useSectionHeights, variantHeight } from "./SectionHeights";
import { groupHeights, heightOf, isHeight, manualWallHeight, useFloorHeights, type WallHeight } from "./TagPicker";

interface Props {
  sheetId: string;
  tag: string;
  color: string;
  /** The traced length of the whole wall in feet. */
  lengthFt: number;
  points: Point[];
  /** The wall's parts today (none = one height for the whole wall) and the one height it has now. */
  parts: WallPart[];
  current: WallHeight | null;
  onSave: (parts: WallPart[]) => Promise<boolean>;
  /** Back to one height for the whole wall. */
  onClear: () => Promise<boolean>;
  onCancel: () => void;
}

interface Row {
  feet: number;
  text: string; // what is typed in the length box, which may be half-typed
  height: WallHeight | null;
  source: WallPart["source"];
}

const MAX_PARTS = 12;
const MIN_FT = 0.1;
const r2 = (v: number) => Math.round(v * 100) / 100;

/** The rows the dialog starts with: the saved parts as lengths, else the wall cut in two at the same height. */
function startRows(parts: WallPart[], length: number, current: WallHeight | null): Row[] {
  if (parts.length) {
    return parts.map((p) => ({ feet: r2(p.share * length), text: String(r2(p.share * length)), height: { feet: p.height_ft, label: p.height_label }, source: p.source }));
  }
  return [0, 1].map(() => ({ feet: r2(length / 2), text: String(r2(length / 2)), height: current, source: "estimator" as const }));
}

/**
 * Split a traced wall along its length into parts, each with its own height (one wall type often runs to the deck in
 * one place, to the ceiling in another and only 4 ft high in a third). The estimator types the length of each part;
 * the last part always takes the rest, so the parts always add up to the wall. Heights come from the same chips as
 * the wall picker, or are typed.
 */
export default function WallHeightsPopup({ sheetId, tag, color, lengthFt, points, parts, current, onSave, onClear, onCancel }: Props) {
  const box = usePopup<HTMLDivElement>(onCancel); // Escape or the X closes it; nothing is saved
  const floorHeights = useFloorHeights(sheetId);
  const groups = useMemo(() => groupHeights(floorHeights), [floorHeights]);
  const section = useSectionHeights(sheetId, tag);
  const [rows, setRows]= useState<Row[]>(() => startRows(parts, lengthFt, current));
  const [active, setActive] = useState(0);
  const [typed, setTyped] = useState("");
  const [saving, setSaving] = useState(false);
  const [checkingLow, setCheckingLow] = useState(false);

  const lastIndex = rows.length - 1;
  const usedBefore = rows.slice(0, lastIndex).reduce((sum, r) => sum + r.feet, 0);
  const lengths = rows.map((r, i) => (i === lastIndex ? r2(lengthFt - usedBefore) : r.feet));
  const rest = lengths[lastIndex];
  const problem = rest < MIN_FT ? "The parts are longer than the wall. Shorten one." : rows.some((r) => !r.height) ? "Choose a height for every part." : "";
  const area = rows.reduce((sum, r, i) => sum + lengths[i] * (r.height?.feet || 0), 0);

  function setLength(i: number, text: string) {
    const feet = parseFeet(text) ?? parseFloat(text);
    const ok = Number.isFinite(feet) && feet >= 0;
    setRows((rs) => rs.map((r, n) => (n === i ? { ...r, text, feet: ok ? Math.min(feet, lengthFt) : r.feet } : r)));
  }
  function setHeight(i: number, height: WallHeight | null, source: WallPart["source"] = "estimator") {
    setRows((rs) => rs.map((r, n) => (n === i ? { ...r, height, source } : r)));
  }
  function addPart() {
    if (rows.length >= MAX_PARTS) return;
    // The last part gives half of what it has to a new part at the end, with the same height to start from.
    const half = r2(Math.max(rest, 0) / 2);
    setRows((rs) => [...rs.slice(0, -1), { ...rs[rs.length - 1], feet: half, text: String(half) }, { ...rs[rs.length - 1], feet: 0, text: "0" }]);
    setActive(rows.length);
  }
  function removePart(i: number) {
    if (rows.length <= 1) return;
    setRows((rs) => rs.filter((_, n) => n !== i));
    setActive(0);
  }

  async function save() {
    if (problem || checkingLow || saving) return;
    setSaving(true);
    let given = 0;
    const out: WallPart[] = rows.map((r, i) => {
      const share = i === lastIndex ? Math.max(0, 1 - given) : lengths[i] / lengthFt;
      given += share;
      return { share: Math.round(share * 1e6) / 1e6, height_ft: r.height!.feet, height_label: r.height!.label, source: r.source };
    });
    const ok = await onSave(out);
    if (!ok) setSaving(false);
  }

  return (
    <div ref={box} className="tp wh" role="dialog" aria-label={`Split wall ${tag} into heights`} tabIndex={-1} data-modal>
      <button type="button" className="ghost icon small popup-x" onClick={onCancel} aria-label="Close without saving" title="Close without saving (Esc)">
        <Icon name="close" size={14} />
      </button>
      <div className="tp-head">
        <strong><span className="swatch" style={{ background: color, marginRight: 6 }} />{tag} wall: split into heights</strong>
        <span className="xs muted">{lengthFt.toFixed(1)} ft long</span>
      </div>
      <p className="xs muted" style={{ margin: 0 }}>
        Give each part its length and its height. The last part takes the rest of the wall, so the parts always add up.
      </p>
      <button type="button" className="ghost small" disabled={saving || checkingLow}
        onClick={() => { setRows([{ feet: lengthFt, text: String(lengthFt), height: current, source: "estimator" }]); setActive(0); setTyped(""); }}>
        One height for the whole wall
      </button>

      <ol className="wh-rows">
        {rows.map((r, i) => (
          <li key={i} className={`wh-row ${active === i ? "on" : ""}`} onClick={() => { setActive(i); setTyped(""); }}>
            <b className="wh-n">{i + 1}</b>
            {i === lastIndex ? (
              <span className="wh-len" title="The rest of the wall">{Math.max(lengths[i], 0).toFixed(1)} ft (the rest)</span>
            ) : (
              <label className="wh-len">
                <input value={r.text} inputMode="decimal" aria-label={`Length of part ${i + 1} in feet`}
                  onChange={(e) => setLength(i, e.target.value)} onFocus={() => setActive(i)} /> ft
              </label>
            )}
            <span className="wh-h">{r.height ? <>{r.height.feet.toFixed(2)} ft <span className="xs muted">{r.height.label}</span></> : <span className="warn xs">Pick a height</span>}</span>
            {rows.length > 1 && <button type="button" className="tk-ib" aria-label={`Remove part ${i + 1}`} onClick={(e) => { e.stopPropagation(); removePart(i); }}>×</button>}
          </li>
        ))}
      </ol>
      {rows.length < MAX_PARTS && <button type="button" className="ghost small" onClick={addPart}>+ Add a part</button>}

      <div className="tp-sec">
        <span className="xs muted">Height of part {active + 1}</span>
        {floorHeights === null ? <p className="xs muted" style={{ margin: 0 }}>Reading the heights of this floor…</p> : null}
        {floorHeights !== null && groups.length === 0 ? (
          <p className="xs muted" style={{ margin: 0 }}>No height is printed for this floor. Type it below.</p>
        ) : null}
        {groups.map((g) => (
          <div key={g.key} className="tp-hgroup">
            <span className="tp-hname">{g.label}</span>
            <div className="tp-hchips">
              {g.items.map((h) => {
                const mine = rows[active]?.height;
                const on = !!mine && isHeight(mine, h);
                return (
                  <button key={`${h.group}-${h.value}-${h.room}-${h.from}-${h.label}`} type="button" className={`tp-hchip ${on ? "on" : ""}`}
                    onClick={() => { setHeight(active, heightOf(h)); setTyped(""); }}>
                    <b>{h.value}</b>{h.room || h.label ? <span className="xs"> {h.room || h.label}</span> : null}
                  </button>
                );
              })}
            </div>
          </div>
        ))}
        <SectionChips state={section} sheetId={sheetId} tag={tag} withButton={false}
          isOn={(v) => { const mine = rows[active]?.height; return !!mine && mine.label === variantHeight(v).label && Math.abs(mine.feet - v.height_ft) < 0.01; }}
          onPick={(v) => { setHeight(active, variantHeight(v), "section"); setTyped(""); }} />
        {rows.length === 1 && <LowWallHeight sheetId={sheetId} tag={tag} points={points}
          onStart={() => { setTyped(""); setHeight(0, null); }} onChecking={setCheckingLow}
          onPick={(value) => { setTyped(""); setHeight(0, value, "section"); }} />}
        <div className="tp-typed">
          <label className="xs muted">Manual height
            <input value={typed} maxLength={40} placeholder={`4'-6", 4.5 ft, or 18"`} aria-label="Part height typed"
              onChange={(e) => { setTyped(e.target.value); setHeight(active, manualWallHeight(e.target.value)); }}
              onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); void save(); } }} />
          </label>
        </div>
      </div>

      <p className="xs" style={{ margin: 0 }}>
        {problem ? <span className="warn">{problem}</span> : <>Wall area: <b>{area.toFixed(0)} sq ft</b> over {lengthFt.toFixed(1)} ft</>}
      </p>
      {rows.some((r) => r.height?.label.includes("measured by the system")) ? (
        <p className="xs warn" role="note" style={{ margin: 0 }}>A part uses a height measured by the system from the section. Check it yourself on the floor plan.</p>
      ) : null}
      <div className="tp-actions">
        {parts.length > 0 && <button className="small" type="button" disabled={saving} onClick={() => { setSaving(true); void onClear().then((ok) => { if (!ok) setSaving(false); }); }}>Back to one height</button>}
        <button className="small" type="button" onClick={onCancel}>Cancel</button>
        <button className="small primary" type="button" disabled={!!problem || saving || checkingLow} onClick={save}>{saving ? "Saving…" : "Save"}</button>
      </div>
    </div>
  );
}
