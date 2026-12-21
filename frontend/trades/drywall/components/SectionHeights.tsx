"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import type { Point, SectionHeightVariant, SectionHeightsReply, User } from "@/lib/types";
import SectionPointPicker from "@/components/viewer/SectionPointPicker";

const METHOD_NAME: Record<SectionHeightVariant["method"], string> = {
  printed: "printed on the section",
  computed: "worked out from level marks",
  measured: "measured by the system",
};

/** The wall height a section chip stands for (the label says where it came from). */
export function variantHeight(v: SectionHeightVariant): { feet: number; label: string } {
  return { feet: v.height_ft, label: `Section ${v.label || v.top}: ${v.height_ft.toFixed(2)} ft (${METHOD_NAME[v.method]})` };
}

export function LowWallHeight({ sheetId, tag, points, onPick, onStart, onChecking }: {
  sheetId: string; tag: string; points: Point[];
  onPick: (height: { feet: number; label: string }) => void;
  onStart: () => void;
  onChecking: (busy: boolean) => void;
}) {
  const [open, setOpen] = useState(false);
  const [reference, setReference] = useState("");
  const [checking, setChecking] = useState(false);
  const [reply, setReply] = useState<SectionHeightsReply | null>(null);
  const [error, setError] = useState("");
  const controller = useRef<AbortController | null>(null);
  const checkingCallback = useRef(onChecking);
  checkingCallback.current = onChecking;
  useEffect(() => () => { controller.current?.abort(); checkingCallback.current(false); }, []);

  async function check() {
    if (!tag || checking) return;
    const request = new AbortController();
    controller.current = request;
    onStart();
    onChecking(true);
    setChecking(true);
    setReply(null);
    setError("");
    try {
      const result = await api<SectionHeightsReply>(`/sheets/${sheetId}/section-heights`, {
        method: "POST", body: { tag, trace_points: points, section_reference: reference.trim() || null },
        signal: request.signal,
      });
      if (!request.signal.aborted) setReply(result);
    } catch (error) {
      if (!request.signal.aborted) setError((error as Error).message);
    } finally {
      if (!request.signal.aborted) { setChecking(false); onChecking(false); }
    }
  }

  return <div className="tp-hgroup">
    <button type="button" className="small ghost" aria-expanded={open} onClick={() => setOpen((value) => !value)}>
      Low wall height from section or elevation
    </button>
    {open && <>
      <label className="xs muted">Drawing callout (optional)
        <input value={reference} maxLength={60} placeholder="Auto-detect, or enter 3/A-501" disabled={checking}
          onChange={(e) => { setReference(e.target.value); setReply(null); }}
          onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); void check(); } }} />
      </label>
      <button type="button" className="small" disabled={!tag || checking} onClick={() => void check()}>
        {checking ? "Checking drawing…" : "Check low wall height with Gemini"}
      </button>
      {error && <p className="xs warn" role="alert">{error}</p>}
      {reply?.warnings.map((warning) => <p key={warning} className="xs warn" role="status">{warning}</p>)}
      {reply?.variants.map((variant) => <div key={variant.label}>
        <button type="button" className="tp-hchip" onClick={() => onPick(variantHeight(variant))}>
          Use {variant.height_ft.toFixed(2)} ft · {variant.label}
        </button>
        <p className="xs muted">{variant.note}</p>
      </div>)}
    </>}
  </div>;
}

export interface SectionHeightsState {
  variants: SectionHeightVariant[];
  warnings: string[];
  /** True once the saved answer was looked up (so "nothing found" is not shown while it loads). */
  loaded: boolean;
  checking: boolean;
  error: string;
  canEdit: boolean;
  /** One line per named section: the height there and its accuracy. */
  statements: string[];
  /** Asks the server to look at the sections (one cheap AI check at most). Named sections are measured exactly. */
  check: (refresh?: boolean, sections?: string[], points?: Record<string, [number, number]>) => Promise<void>;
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
  const [statements, setStatements] = useState<string[]>([]);

  useEffect(() => {
    let live = true;
    api<User>("/auth/me").then((me) => { if (live) setCanEdit(me.role !== "viewer"); }).catch(() => {});
    return () => { live = false; };
  }, []);

  useEffect(() => {
    let live = true;
    setReply(null); setLoaded(false); setError(""); setStatements([]);
    if (!tag) return;
    api<SectionHeightsReply>(`/sheets/${sheetId}/section-heights?tag=${encodeURIComponent(tag)}`)
      .then((r) => { if (live) { setReply(r); setLoaded(true); } })
      .catch(() => { if (live) setLoaded(true); });
    return () => { live = false; };
  }, [sheetId, tag]);

  const check = useCallback(async (refresh = false, sections: string[] = [], points: Record<string, [number, number]> = {}) => {
    if (!tag) return;
    setChecking(true); setError("");
    try {
      const body = sections.length ? { tag, sections, points } : { tag, refresh };
      const r = await api<SectionHeightsReply>(`/sheets/${sheetId}/section-heights`, { method: "POST", body });
      setReply(r); setLoaded(true); setStatements(r.statements || []);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setChecking(false);
    }
  }, [sheetId, tag]);

  return { variants: reply?.variants || [], warnings: reply?.warnings || [], loaded, checking, error, canEdit, statements, check };
}

interface ChipsProps {
  state: SectionHeightsState;
  tag: string | null;
  /** Whether a chip is the height now chosen. */
  isOn: (v: SectionHeightVariant) => boolean;
  onPick: (v: SectionHeightVariant) => void;
  /** Show the check button (the wall picker); the split dialog only lists what is already known. */
  withButton?: boolean;
  /** The floor plan the estimator is on: the named sections are found in its project. */
  sheetId?: string;
}

/** Section heights as chips next to the floor heights, each with how it was found; measured ones carry a badge. */
export function SectionChips({ state, tag, isOn, onPick, withButton = true, sheetId = "" }: ChipsProps) {
  const { variants, warnings, loaded, checking, error, canEdit, statements, check } = state;
  const [first, setFirst] = useState("");
  const [second, setSecond] = useState("");
  const [points, setPoints] = useState<Record<string, [number, number]>>({});
  const [picking, setPicking] = useState<string | null>(null);
  if (!tag) return null;
  const has = variants.length > 0;
  if (!withButton && !has && warnings.length === 0) return null;
  const named = [first, second].map((n) => n.trim()).filter(Boolean);
  const keyOf = (n: string) => n.toLowerCase().replace(/[^a-z0-9]/g, "");
  const pickedPoints = Object.fromEntries(named.filter((n) => points[keyOf(n)]).map((n) => [n, points[keyOf(n)]]));
  return (
    <div className="tp-hgroup sh">
      <span className="tp-hname">From the sections of {tag}</span>
      {withButton && canEdit && (
        <div className="sh-named" style={{ display: "flex", gap: 6, flexWrap: "wrap", margin: "4px 0" }}>
          <input className="xs" placeholder="Section 1, e.g. A-501" value={first} maxLength={40}
            onChange={(e) => setFirst(e.target.value)} />
          <input className="xs" placeholder="Section 2 (optional)" value={second} maxLength={40}
            onChange={(e) => setSecond(e.target.value)} />
          {[first, second].map((n) => n.trim()).map((n) => n && (
            <button key={`pick-${n}`} type="button" className="ghost small"
              title="Opens the section sheet and takes one click where the wall is cut"
              onClick={() => setPicking(n)}>
              {points[keyOf(n)] ? `Cut point set on ${n}` : `Pick the cut on ${n}`}
            </button>
          ))}
          <button type="button" className="ghost small" disabled={checking || named.length === 0}
            title="Measures the height at each named section (one AI check per section). The result is saved for the chatbot."
            onClick={() => void check(false, named, pickedPoints)}>
            Measure at these sections
          </button>
        </div>
      )}
      {picking && (
        <SectionPointPicker sheetId={sheetId} name={picking} point={points[keyOf(picking)] ?? null}
          onPick={(point) => { setPoints((prev) => ({ ...prev, [keyOf(picking)]: point })); setPicking(null); }}
          onClose={() => setPicking(null)} />
      )}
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
      {statements.map((line, i) => <p key={`st${i}`} className="xs" style={{ margin: "4px 0 0" }}>{line}</p>)}
      {warnings.map((w, i) => <p key={i} className="xs muted" style={{ margin: "4px 0 0" }}>{w}</p>)}
      {error && <p className="xs warn" style={{ margin: "4px 0 0" }}>{error}</p>}
    </div>
  );
}
