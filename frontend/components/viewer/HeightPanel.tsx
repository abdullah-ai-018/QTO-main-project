"use client";

import { SCALE_PRESETS } from "@/lib/geometry";
import type { Sheet } from "@/lib/types";

interface Props {
  sheet: Sheet;
  /** Scale changes wait for the processing of the PDF. */
  locked: boolean;
  onVerifyScale: () => void;
  /** Change scale, at any time: a preset from the list, or a line drawn over a known length. */
  onPresetScale: (preset: { label: string; inchesPerFoot: number }) => void;
  onDrawScale: () => void;
  /** Every floor plan of the project with its walls. */
  children?: React.ReactNode;
}

/**
 * The right panel: the scale of this floor (verify it, pick another or draw a known length), then the one list of floor
 * plans and walls. There is no floor height to type here: each wall gets its own height when it is traced.
 */
export default function HeightPanel({ sheet, locked, onVerifyScale, onPresetScale, onDrawScale, children }: Props) {
  const has = !!sheet.pixels_per_foot;
  const ok = sheet.scale_verified && has;
  return (
    <div className="hp">
      <section className={`hp-scale ${ok ? "ok" : "todo"}`}>
        <div className="hp-scale-head">
          <h3>Scale</h3>
          <span>{ok ? "Verified" : has ? "Not verified" : "Not set"}</span>
        </div>
        <p>{has ? sheet.scale_text || "Custom scale" : "No scale was found on this plan. Pick one, or draw a known length."}</p>
        <button type="button" className="hp-verify" disabled={locked || !has || ok} onClick={onVerifyScale}>
          {ok ? "✓ Scale verified" : has ? "Yes, this scale is correct" : "Verify scale"}
        </button>
        <div className="hp-scale-row">
          <select aria-label="Pick a scale" value="" disabled={locked}
            onChange={(e) => {
              const p = SCALE_PRESETS.find((x) => x.label === e.target.value);
              if (p) onPresetScale(p);
            }}>
            <option value="">{has ? "Change scale…" : "Pick a scale…"}</option>
            {SCALE_PRESETS.map((p) => <option key={p.label} value={p.label}>{p.label}</option>)}
          </select>
          <button type="button" disabled={locked} onClick={onDrawScale} title="Click two ends of a known length (K)">Draw length</button>
        </div>
      </section>
      {children}
    </div>
  );
}
