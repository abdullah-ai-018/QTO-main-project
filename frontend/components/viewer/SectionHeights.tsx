"use client";

import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { SectionHeightVariant, SectionHeightsReply, User } from "@/lib/types";

const METHOD_NAME: Record<SectionHeightVariant["method"], string> = {
  printed: "printed on the section",
  computed: "worked out from level marks",
  measured: "measured by the system",
};

/** The wall height a section chip stands for (the label says where it came from). */
export function variantHeight(v: SectionHeightVariant): { feet: number; label: string } {
  return { feet: v.height_ft, label: `Section ${v.label || v.top}: ${v.height_ft.toFixed(2)} ft (${METHOD_NAME[v.method]})` };
}

export interface SectionHeightsState {
  variants: SectionHeightVariant[];
  warnings: string[];
  /** True once the saved answer was looked up (so "nothing found" is not shown while it loads). */
  loaded: boolean;
  checking: boolean;
  error: string;
  canEdit: boolean;
  /** Asks the server to look at the sections (one cheap AI check at most). */
  check: (refresh?: boolean) => Promise<void>;
}

/**
 * The heights the sections show for one wall type. The saved answer is loaded by itself (no model call); the check
 * button asks for a new one. Viewers can see the saved answer but not ask.
 */
export function useSectionHeights(sheetId: string, tag: string | null): SectionHeightsState {
  const [reply, setReply] = useState<SectionHeightsReply | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState("");
  const [canEdit, setCanEdit] = useState(false);

  useEffect(() => {
    let live = true;
    api<User>("/auth/me").then((me) => { if (live) setCanEdit(me.role !== "viewer"); }).catch(() => {});
    return () => { live = false; };
  }, []);

  useEffect(() => {
    let live = true;
    setReply(null); setLoaded(false); setError("");
    if (!tag) return;
    api<SectionHeightsReply>(`/sheets/${sheetId}/section-heights?tag=${encodeURIComponent(tag)}`)
      .then((r) => { if (live) { setReply(r); setLoaded(true); } })
      .catch(() => { if (live) setLoaded(true); });
    return () => { live = false; };
  }, [sheetId, tag]);

  const check = useCallback(async (refresh = false) => {
    if (!tag) return;
    setChecking(true); setError("");
    try {
      const r = await api<SectionHeightsReply>(`/sheets/${sheetId}/section-heights`, { method: "POST", body: { tag, refresh } });
      setReply(r); setLoaded(true);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setChecking(false);
    }
  }, [sheetId, tag]);

  return { variants: reply?.variants || [], warnings: reply?.warnings || [], loaded, checking, error, canEdit, check };
}

interface ChipsProps {
  state: SectionHeightsState;
  tag: string | null;
  /** Whether a chip is the height now chosen. */
  isOn: (v: SectionHeightVariant) => boolean;
  onPick: (v: SectionHeightVariant) => void;
  /** Show the check button (the wall picker); the split dialog only lists what is already known. */
  withButton?: boolean;
}

/** Section heights as chips next to the floor heights, each with how it was found; measured ones carry a badge. */
export function SectionChips({ state, tag, isOn, onPick, withButton = true }: ChipsProps) {
  const { variants, warnings, loaded, checking, error, canEdit, check } = state;
  if (!tag) return null;
  const has = variants.length > 0;
  if (!withButton && !has && warnings.length === 0) return null;
  return (
    <div className="tp-hgroup sh">
      <span className="tp-hname">From the sections of {tag}</span>
      {withButton && canEdit && (
        <button type="button" className="ghost small" disabled={checking} onClick={() => void check(loaded && has)}
          title="Uses one cheap AI check. Printed and computed heights come from the drawing text; the AI only measures when a section does not print the height.">
          {checking ? <><span className="sh-spin" aria-hidden="true" /> Checking the sections…</> : has ? "Check the sections again" : "Check heights from the sections"}
        </button>
      )}
      {has && (
        <div className="tp-hchips" style={{ marginTop: 4 }}>
          {variants.map((v) => (
            <button key={`${v.top}-${v.height_ft}-${v.sheet}-${v.method}`} type="button" className={`tp-hchip ${isOn(v) ? "on" : ""}`}
              title={[v.note, `${METHOD_NAME[v.method]}`, v.sheet ? `sheet ${v.sheet}` : "", `confidence ${Math.round(v.confidence * 100)}%`].filter(Boolean).join(" · ")}
              onClick={() => onPick(v)}>
              <b>{v.height_ft.toFixed(2)} ft</b>
              <span className="xs"> {v.label || v.top} · {v.method}</span>
              {v.method === "measured" && <span className="sh-badge">measured by the system, check it yourself</span>}
            </button>
          ))}
        </div>
      )}
      {loaded && !has && !checking && warnings.length === 0 && !error && withButton && (
        <p className="xs muted" style={{ margin: "4px 0 0" }}>No section height was found yet for this wall type.</p>
      )}
      {warnings.map((w, i) => <p key={i} className="xs muted" style={{ margin: "4px 0 0" }}>{w}</p>)}
      {error && <p className="xs warn" style={{ margin: "4px 0 0" }}>{error}</p>}
    </div>
  );
}
