"use client";

import { useState } from "react";
import { api, ApiError } from "@/lib/api";
import type { AssistantHeightOption, AssistantMeasureAction, SectionHeightVariant, SectionHeightsReply } from "@/lib/types";

const SOURCE_NAME: Record<AssistantHeightOption["source"], string> = {
  legend: "legend text",
  section: "section",
  traced: "traced walls",
  drawing: "drawing",
};

function where(sheet: string | null, page: number | null): string {
  return `${sheet ? `sheet ${sheet}` : "sheet not known"}${page ? `, page ${page}` : ""}`;
}

/** The words the estimator reads for a section measurement: the sheet and page, and the instruction to check it. */
export function measuredWords(v: SectionHeightVariant): string {
  return `measured by the system from the section on ${where(v.sheet || null, v.page)}, check it on the floor plan`;
}

/** The label a chosen section height carries on the traced runs it is saved to (source "section"). */
function savedLabel(v: SectionHeightVariant): string {
  return `measured by the system from the section on ${where(v.sheet || null, v.page)}, chosen by the estimator`;
}

/** Height chips for a reply, and for an editor the one-section measurement of a wall type with no height. */
export default function AssistantHeights({ options, measure }: {
  options: AssistantHeightOption[];
  measure: AssistantMeasureAction | null;
}) {
  if (options.length === 0 && !measure) return null;
  return (
    <div className="qa-heights" aria-label="Heights from the saved drawings">
      {options.length > 0 && (
        <ul className="qa-hlist">
          {options.map((o, i) => (
            <li key={`${o.source}-${o.tag}-${o.height_ft}-${o.sheet}-${o.page}-${i}`}>
              <span className="qa-cite is-static" title={`${o.label} · ${SOURCE_NAME[o.source]} · ${where(o.sheet, o.page)}`}>
                <b>{o.height_ft.toFixed(2)} ft</b> {o.label} <span className="xs muted">({SOURCE_NAME[o.source]}, {where(o.sheet, o.page)})</span>
              </span>
            </li>
          ))}
        </ul>
      )}
      {measure && <MeasureFromSection measure={measure} />}
    </div>
  );
}

type Stage = "idle" | "measuring" | "measured" | "saving" | "saved" | "failed";

/**
 * "Measure from the section with AI": one call for this wall type. The result is shown with its badge and is saved to
 * the traced runs only when the estimator presses "Use this height".
 */
function MeasureFromSection({ measure }: { measure: AssistantMeasureAction }) {
  const [stage, setStage] = useState<Stage>("idle");
  const [variant, setVariant] = useState<SectionHeightVariant | null>(null);
  const [notes, setNotes] = useState<string[]>([]);
  const [saved, setSaved] = useState(0);
  const [error, setError] = useState("");
  const runList = measure.runs?.length ? measure.runs : measure.item_ids.map((id) => ({ id, sheet: "", length_ft: null, height: "", split: false }));
  // A wall that has parts keeps them unless the estimator ticks it: one height would replace its parts.
  const [picked, setPicked] = useState<Record<string, boolean>>(() => Object.fromEntries(runList.map((r) => [r.id, !r.split])));
  const chosen = runList.filter((r) => picked[r.id]).map((r) => r.id);

  async function measureNow() {
    if (!measure.sheet_id) return;
    setStage("measuring"); setError(""); setSaved(0);
    try {
      // The estimator pressed the button: ask for one measurement even when a height is printed.
      const reply = await api<SectionHeightsReply>(`/sheets/${measure.sheet_id}/section-heights`, {
        method: "POST", body: { tag: measure.tag, measure: true },
      });
      // Only the system's own measurement is offered here (a printed height that it agrees with carries it as a source).
      const found = reply.variants.find((v) => v.method === "measured")
        ?? reply.variants.find((v) => v.sources.some((s) => s.method === "measured")) ?? null;
      setVariant(found);
      setNotes(reply.warnings || []);
      setStage(found ? "measured" : "failed");
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "The section could not be measured right now.");
      setStage("failed");
    }
  }

  async function useHeight() {
    if (!variant) return;
    setStage("saving"); setError("");
    let done = 0;
    try {
      for (const id of chosen) {
        await api(`/items/${id}/wall-heights`, {
          method: "PUT",
          body: { parts: [{ share: 1, height_ft: variant.height_ft, height_label: savedLabel(variant), source: "section" }] },
        });
        done += 1;
      }
      setSaved(done);
      setStage("saved");
    } catch (e) {
      setSaved(done);
      setError(`${done} of ${chosen.length} traced runs were saved. ${(e as Error).message}`);
      setStage("failed");
    }
  }

  const runs = chosen.length;
  return (
    <div className="qa-measure">
      {measure.reason && stage === "idle" && <p className="xs muted">{measure.reason} Measuring is optional and saves nothing by itself.</p>}
      {(stage === "idle" || stage === "measuring") && (
        <button type="button" className="qa-chip" disabled={stage === "measuring" || !measure.sheet_id}
          onClick={() => void measureNow()}>
          {stage === "measuring" ? "Measuring the section…" : "Measure from the section with AI"}
        </button>
      )}
      {variant && stage !== "idle" && stage !== "measuring" && (
        <div className="qa-note" role="status">
          <p><b>{variant.height_ft.toFixed(2)} ft</b>: {measuredWords(variant)}.</p>
          {variant.method === "measured" && <span className="sh-badge">measured by the system, check it yourself</span>}
          {stage !== "saved" && runList.length > 0 && (
            <ul className="qa-hlist">
              {runList.map((r) => (
                <li key={r.id}>
                  <label className="xs">
                    <input type="checkbox" checked={!!picked[r.id]} disabled={stage === "saving"}
                      onChange={(e) => setPicked((p) => ({ ...p, [r.id]: e.target.checked }))} />{" "}
                    {r.sheet || "sheet"}{r.length_ft != null ? `, ${r.length_ft} LF` : ""}, now {r.height || "no height set"}
                    {r.split ? " (its parts would be replaced)" : ""}
                  </label>
                </li>
              ))}
            </ul>
          )}
          {stage !== "saved" && runs > 0 && (
            <button type="button" className="qa-chip" disabled={stage === "saving"} onClick={() => void useHeight()}>
              {stage === "saving" ? "Saving…" : `Use this height on ${runs} traced ${runs === 1 ? "run" : "runs"}`}
            </button>
          )}
          {stage === "measured" && runList.length === 0 && (
            <p className="xs muted">No traced run of {measure.tag} yet. Trace it on a floor plan, then choose this height.</p>
          )}
          {stage === "saved" && <p className="xs">Saved to {saved} traced {saved === 1 ? "run" : "runs"} of {measure.tag}.</p>}
        </div>
      )}
      {!variant && stage === "failed" && (
        <p className="xs muted">No height could be measured from the section. Read it on the drawing and type it in the wall picker.</p>
      )}
      {notes.map((note, i) => <p key={i} className="xs muted">{note}</p>)}
      {error && <p className="xs warn" role="alert">{error}</p>}
    </div>
  );
}
