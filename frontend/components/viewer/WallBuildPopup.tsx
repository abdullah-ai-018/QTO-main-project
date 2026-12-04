"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import Icon from "@/components/layout/Icon";
import { SIDE_COLORS } from "@/lib/geometry";
import { usePopup } from "@/lib/popup";
import type { Classification, MaterialOptions, TakeoffItem, WallBuild, WallBuildSide } from "@/lib/types";

export interface BuildSave {
  sides: WallBuildSide[];
  include_framing: boolean;
  stud_spacing_in: number;
  scope: "type" | "run";
}

interface Props {
  item: TakeoffItem;
  condition: Classification;
  lengthFt: number | null;
  heightFt: number | null;
  activeSide: 0 | 1;
  onActiveSide: (side: 0 | 1) => void;
  onSave: (body: BuildSave) => Promise<boolean>;
  onClose: () => void;
}

const MATERIALS = [
  `5/8" Type X GWB`, `5/8" GWB`, `1/2" GWB`, `1/2" moisture-resistant GWB`, `5/8" fire-rated GWB`,
  `1/2" cement board`, `Plywood`, `Plaster`,
];

/** What goes on each side when the estimator has not chosen: the wall type's layers and sides. */
function startingBuild(item: TakeoffItem, c: Classification): WallBuild {
  const { build: own, face } = (item.evidence || {}) as { build?: WallBuild; face?: "A" | "B" };
  // One face of a double-traced wall shows its own build, also when it carries no board.
  if (own && (face || own.sides?.some((s) => s.material))) return own;
  if (c.build?.sides?.some((s) => s.material)) return c.build;
  // Nothing chosen yet: start from what the legend prints for each side (board, layers, one or two faces).
  if (c.legend_build?.sides?.length) return c.legend_build;
  if (own?.sides?.length) return own;
  if (c.build?.sides?.length) return c.build;
  return {
    sides: [0, 1].map((n) => ({ name: `Side ${"AB"[n]}`, material: null, layers: n < c.sides ? c.layers : 0 })),
    framing: { include: c.include_framing, spacing_in: c.stud_spacing_in },
  };
}

/**
 * Opens on the wall itself. The traced line becomes two faces (A and B) and the estimator says what goes on each;
 * the quantities are counted by the app from the wall's length and the floor's height.
 */
export default function WallBuildPopup({ item, condition, lengthFt, heightFt, activeSide, onActiveSide, onSave, onClose }: Props) {
  const box = usePopup<HTMLDivElement>(onClose);
  const start = startingBuild(item, condition);
  const hasOwn = !!(item.evidence as { build?: WallBuild } | null | undefined)?.build;
  const [sides, setSides] = useState<WallBuildSide[]>(() => [0, 1].map((n) => ({
    name: `Side ${"AB"[n]}`, material: start.sides[n]?.material ?? null, layers: start.sides[n]?.layers ?? 0,
  })));
  const [framed, setFramed] = useState(start.framing?.include ?? true);
  const [spacing, setSpacing] = useState(start.framing?.spacing_in ?? 16);
  const [scope, setScope] = useState<"type" | "run">(hasOwn ? "run" : "type");
  const [saving, setSaving] = useState(false);
  const [options, setOptions] = useState<MaterialOptions | null>(null);

  // The boards this PDF's wall types print come first; the standard list follows; anything else is "other".
  useEffect(() => {
    let live = true;
    api<MaterialOptions>(`/projects/${condition.project_id}/material-options`)
      .then((found) => { if (live) setOptions(found); })
      .catch(() => { /* offline or refused: the standard list below still works */ });
    return () => { live = false; };
  }, [condition.project_id]);
  const catalogBoards = options?.boards ?? [];
  const offered = [...catalogBoards, ...(options?.standard_boards ?? MATERIALS)];

  // One trace of a double wall carries one face only (A or B), for this wall only.
  const face = (item.evidence as { face?: "A" | "B" } | null | undefined)?.face;
  const only = face ? (face === "A" ? 0 : 1) : null;
  const faces = sides.reduce((sum, s, n) => sum + (only === null || n === only ? s.layers : 0), 0);
  const missing = sides.some((s, n) => (only === null || n === only) && s.layers > 0 && !s.material?.trim());
  const area = lengthFt !== null && heightFt ? lengthFt * heightFt : null;
  const undecided = condition.is_drywall === null && !condition.build && !hasOwn;
  const own = condition.source === "manual";

  const set = (n: 0 | 1, patch: Partial<WallBuildSide>) =>
    setSides((xs) => xs.map((s, i) => (i === n ? { ...s, ...patch } : s)));

  async function save() {
    setSaving(true);
    const ok = await onSave({
      sides: sides.map((s, n) => (only !== null && n !== only ? { ...s, layers: 0 } : s)).map((s) => ({ ...s, material: s.layers > 0 && s.material?.trim() ? s.material.trim() : null })),
      include_framing: framed, stud_spacing_in: spacing, scope: face ? "run" : scope,
    });
    if (!ok) setSaving(false);
  }

  return (
    <div ref={box} className="tp" role="dialog" aria-label={`Materials of wall ${condition.tag}`} tabIndex={-1}>
      <button type="button" className="ghost icon small popup-x" onClick={onClose} aria-label="Close" title="Close (Esc)">
        <Icon name="close" size={14} />
      </button>
      <div className="tp-head">
        <strong><span className="swatch" style={{ background: condition.color, marginRight: 6 }} />{condition.tag} wall — {face ? `side ${face} materials` : "materials"}</strong>
        <span className="xs muted">
          {lengthFt !== null ? `${lengthFt.toFixed(1)} ft` : ""}{area !== null ? ` · ${area.toFixed(0)} sq ft of wall` : ""}
        </span>
      </div>

      {missing && !undecided && (
        <p className="xs bp-note" role="note">
          <b>Needs estimator input.</b> The PDF does not print the material for every face. Pick the board for each face.
        </p>
      )}

      {(undecided || own) && (
        <p className="xs bp-note" role="note">
          {own
            ? `${condition.tag} is your own wall type. Say what goes on each side if you know it; you can leave it and add it later.`
            : "The legend does not say how this wall is built. Add what goes on each side. The app counts the quantities."}
        </p>
      )}

      {condition.notes ? (
        <details className="bp-legend">
          <summary className="xs">What the legend prints for {condition.tag}</summary>
          <p className="xs">{condition.notes}</p>
        </details>
      ) : null}

      <div className="bp-sides" style={only !== null ? { gridTemplateColumns: "1fr" } : undefined}>
        {([0, 1] as const).filter((n) => only === null || n === only).map((n) => (
          <div key={n} className={`bp-side ${activeSide === n ? "on" : ""}`} style={{ borderColor: activeSide === n ? SIDE_COLORS[n] : undefined }}
            onClick={() => onActiveSide(n)}>
            <div className="bp-side-head">
              <span className="bp-badge" style={{ background: SIDE_COLORS[n] }}>{"AB"[n]}</span>
              <span className="xs muted">{n === 0 ? "One face of the wall" : "The other face"}</span>
            </div>
            <label className="xs muted" htmlFor={`mat-${n}`}>Material</label>
            <input id={`mat-${n}`} list="wall-materials" value={sides[n].material ?? ""} placeholder="for example 5/8&quot; Type X GWB"
              disabled={sides[n].layers === 0} onChange={(e) => set(n, { material: e.target.value })} />
            {sides[n].material?.trim() && !offered.includes(sides[n].material!.trim()) && (
              <span className="xs muted">other: not a board this PDF prints</span>
            )}
            {sides[n].layers > 0 && (
              <div className="bp-chips" role="group" aria-label={`Boards for side ${"AB"[n]}, this PDF first`}>
                {offered.slice(0, 6).map((m) => (
                  <button key={m} type="button" className={`small ${sides[n].material === m ? "on" : ""}`}
                    onClick={(e) => { e.stopPropagation(); set(n, { material: m }); }}>{m}</button>
                ))}
              </div>
            )}
            {sides[n].layers > 0 && !sides[n].material?.trim() && (
              <p className="xs warn" style={{ margin: "4px 0 0" }}>Pick the board for this side.</p>
            )}
            <div className="bp-layers" role="group" aria-label={`Layers on side ${"AB"[n]}`}>
              <span className="xs muted">Layers</span>
              <button type="button" className="small" disabled={sides[n].layers === 0} onClick={() => set(n, { layers: sides[n].layers - 1 })} aria-label="Fewer layers">−</button>
              <b>{sides[n].layers === 0 ? "none" : sides[n].layers}</b>
              <button type="button" className="small" disabled={sides[n].layers >= 4} onClick={() => set(n, { layers: sides[n].layers + 1 })} aria-label="More layers">+</button>
            </div>
          </div>
        ))}
      </div>
      <datalist id="wall-materials">{offered.map((m) => <option key={m} value={m} />)}</datalist>

      <div className="bp-frame">
        <label className="check"><input type="checkbox" checked={framed} onChange={(e) => setFramed(e.target.checked)} />
          <span>Framed (studs and track)</span></label>
        {framed && (
          <label className="xs muted">Studs every{" "}
            <select value={spacing} onChange={(e) => setSpacing(Number(e.target.value))} aria-label="Stud spacing">
              {[12, 16, 24].map((n) => <option key={n} value={n}>{n} in</option>)}
            </select>
          </label>
        )}
      </div>

      {!face && <div className="bp-scope" role="radiogroup" aria-label="Where this applies">
        <label className="check"><input type="radio" name="scope" checked={scope === "type"} onChange={() => setScope("type")} />
          <span>Every {condition.tag} wall, on all floors</span></label>
        <label className="check"><input type="radio" name="scope" checked={scope === "run"} onChange={() => setScope("run")} />
          <span>Only this wall</span></label>
      </div>}

      <p className="xs muted" style={{ margin: 0 }}>
        {faces === 0 ? (face ? `No board on side ${face}.` : "No board on either side: the wall is measured only.")
          : area !== null ? `Each face is ${area.toFixed(0)} sq ft of wall. Board: ${sides.map((s, n) => (only === null || n === only) && s.layers ? `${"AB"[n]} ${s.layers} × ${area.toFixed(0)} = ${(s.layers * area).toFixed(0)}` : "").filter(Boolean).join(" + ")} = ${(area * faces).toFixed(0)} sq ft.` : ""}
      </p>

      <div className="tp-actions">
        <button className="small" type="button" onClick={onClose}>{undecided || own ? "Later" : "Close"}</button>
        <button className="small primary" type="button" disabled={saving} onClick={save}>{saving ? "Saving…" : "Save materials"}</button>
      </div>
    </div>
  );
}
