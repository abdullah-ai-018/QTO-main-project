"use client";

import { useMemo, useState } from "react";
import { askAssistant, describeFailure } from "@/lib/assistant";
import { parseFeet } from "@/lib/geometry";
import type { AssistantReply, Sheet, WallTakeoff, WallWorkflow, WorkflowWall } from "@/lib/types";
import TakeoffPanel from "./TakeoffPanel";

interface Props {
  projectId: string;
  sheet: Sheet;
  workflow: WallWorkflow | null;
  busy: boolean;
  onVerifyScale: () => void;
  onSaveHeight: (feet: number | null, note: string | null) => Promise<boolean>;
  onLocate: (wall: WorkflowWall) => void;
  takeoff: WallTakeoff | null;
  onRemoveRun: (id: string) => void;
  floorName: string;
  selectedId: string | null;
  onSelectRun: (id: string) => void;
  onShowMaterials: (id: string) => void;
}

/** "14'-10 3/4\"", "10'-0\"", "12'6", "9.5" -> feet. Null when the text is not a length. */
export function parseHeight(raw: string): number | null {
  const m = /^\s*(\d{1,3})\s*['′]\s*-?\s*(?:(\d{1,2})(?:\s+(\d{1,2})\s*\/\s*(\d{1,2}))?\s*["″]?)?\s*$/.exec(raw);
  if (m) {
    const inches = (m[2] ? Number(m[2]) : 0) + (m[3] && m[4] && Number(m[4]) ? Number(m[3]) / Number(m[4]) : 0);
    return Number(m[1]) + inches / 12;
  }
  return parseFeet(raw);
}

/** The assistant writes light Markdown; the panel shows plain text, so drop the ** marks and turn * bullets into dots. */
export function plain(text: string): string {
  return text.replace(/\*\*/g, "").replace(/^[ \t]*[*-][ \t]+/gm, "• ").replace(/\n{3,}/g, "\n\n");
}

/** Every plausible storey height the assistant printed, as chips the estimator can pick (6 to 40 ft). */
export function heightChips(answer: string): { label: string; feet: number }[] {
  const seen = new Set<string>();
  const chips: { label: string; feet: number }[] = [];
  for (const m of answer.matchAll(/\d{1,3}\s*['′]\s*-?\s*\d{0,2}(?:\s+\d{1,2}\s*\/\s*\d{1,2})?\s*["″]?/g)) {
    const label = m[0].trim();
    const feet = parseHeight(label);
    if (feet !== null && feet >= 6 && feet <= 40 && !seen.has(label)) {
      seen.add(label);
      chips.push({ label, feet });
    }
  }
  return chips.slice(0, 8);
}

const formatFeet = (feet: number) => {
  const whole = Math.floor(feet);
  const inches = Math.round((feet - whole) * 12);
  return inches === 12 ? `${whole + 1}'-0"` : `${whole}'-${inches}"`;
};

export default function HeightPanel({ projectId, sheet, workflow, busy, onVerifyScale, onSaveHeight, onLocate, takeoff, onRemoveRun, floorName, selectedId, onSelectRun, onShowMaterials }: Props) {
  const [reply, setReply] = useState<AssistantReply | null>(null);
  const [asking, setAsking] = useState(false);
  const [problem, setProblem] = useState("");
  const [entry, setEntry] = useState(sheet.wall_height_ft ? formatFeet(sheet.wall_height_ft) : "");
  const [saving, setSaving] = useState(false);

  const scaleOk = sheet.scale_verified && !!sheet.pixels_per_foot;
  const chips = useMemo(() => (reply ? heightChips(reply.answer) : []), [reply]);
  const parsed = parseHeight(entry);
  const saved = sheet.wall_height_ft;

  const groups = useMemo(() => {
    const byTag = new Map<string, { tag: string; color: string; walls: WorkflowWall[] }>();
    for (const wall of workflow?.walls || []) {
      if (wall.review_status === "removed") continue;
      const tag = wall.review_tag || wall.wall_type?.tag || wall.tag || "?";
      const color = workflow?.wall_types.find((t) => t.tag === tag)?.color || wall.color || "#16a34a";
      const group = byTag.get(tag) || { tag, color, walls: [] };
      group.walls.push(wall);
      byTag.set(tag, group);
    }
    return [...byTag.values()].sort((a, b) => a.tag.localeCompare(b.tag, undefined, { numeric: true }));
  }, [workflow]);

  async function ask() {
    setAsking(true);
    setProblem("");
    try {
      const what = sheet.title?.trim() || `sheet ${sheet.number}`;
      setReply(await askAssistant(projectId, `What is the wall height of the ${what}?`, sheet.id, []));
    } catch (error) {
      setProblem(describeFailure(error).message);
    } finally {
      setAsking(false);
    }
  }

  async function save() {
    if (parsed === null) return;
    setSaving(true);
    const picked = chips.find((c) => Math.abs(c.feet - parsed) < 0.01);
    const note = picked ? `Chosen from the QTO Assistant answer (${picked.label})` : "Entered by the estimator";
    if (await onSaveHeight(parsed, note)) setEntry(formatFeet(parsed));
    setSaving(false);
  }

  return (
    <div className="hp">
      <section className="hp-step">
        <h3>1. Scale</h3>
        {sheet.pixels_per_foot ? (
          <p className="xs" style={{ margin: "0 0 8px" }}>
            <b>{sheet.scale_text || "Custom scale"}</b>{" "}
            <span className={scaleOk ? "" : "warn"}>({scaleOk ? "verified" : "not verified yet"})</span>
          </p>
        ) : (
          <p className="xs muted" style={{ margin: "0 0 8px" }}>
            No scale was found on this plan. Pick one from the Scale list in the toolbar, or use Calibrate.
          </p>
        )}
        {!scaleOk && sheet.pixels_per_foot ? (
          <button className="small primary" disabled={busy} onClick={onVerifyScale}>Yes, this scale is correct</button>
        ) : null}
      </section>

      <section className={`hp-step ${scaleOk ? "" : "hp-off"}`}>
        <h3>2. Wall height</h3>
        {!scaleOk ? <p className="xs muted" style={{ margin: 0 }}>Verify the scale first.</p> : (<>
          <button className="small" disabled={asking} onClick={ask}>
            {asking ? "Asking the assistant…" : reply ? "Ask again" : "Ask the assistant for the height"}
          </button>
          {problem && <p className="xs warn" role="alert" style={{ margin: "8px 0 0" }}>{problem}</p>}
          {reply && (
            <div className="hp-reply">
              <p style={{ whiteSpace: "pre-wrap", margin: "0 0 8px" }}>{plain(reply.answer)}</p>
              {reply.citations.length > 0 && (
                <p className="xs muted" style={{ margin: "0 0 8px" }}>
                  Source: {[...new Set(reply.citations.map((c) => c.label))].slice(0, 4).join(" · ")}
                </p>
              )}
              {chips.length > 0 && (
                <div className="hp-chips" aria-label="Heights found by the assistant">
                  {chips.map((chip) => (
                    <button key={chip.label} className="small" onClick={() => setEntry(chip.label)}>{chip.label}</button>
                  ))}
                </div>
              )}
            </div>
          )}
          <label className="xs muted" htmlFor="wall-height" style={{ display: "block", marginTop: 10 }}>
            Wall height for this floor (feet, for example 10'-0" or 9.5)
          </label>
          <div className="hp-row">
            <input id="wall-height" value={entry} onChange={(e) => setEntry(e.target.value)} placeholder={`10'-0"`}
              onKeyDown={(e) => { if (e.key === "Enter") void save(); }} aria-invalid={entry !== "" && parsed === null} />
            <button className="small primary" disabled={parsed === null || saving} onClick={save}>Save height</button>
          </div>
          {entry !== "" && parsed === null && <p className="xs warn" style={{ margin: "6px 0 0" }}>That is not a length I can read.</p>}
          {saved ? (
            <p className="xs" style={{ margin: "8px 0 0" }}>
              Saved: <b>{formatFeet(saved)}</b>
              <button className="ghost small" style={{ marginLeft: 8 }} disabled={saving} onClick={() => onSaveHeight(null, null).then(() => setEntry(""))}>Clear</button>
            </p>
          ) : null}
        </>)}
      </section>

      <section className={`hp-step ${saved ? "" : "hp-off"}`}>
        <h3>3. Wall tags marked on this plan</h3>
        {!saved ? (
          <p className="xs muted" style={{ margin: 0 }}>
            {workflow?.red_ready || workflow?.walls.length
              ? "Save the height to show the green tag marks on the plan."
              : "Tag marks appear here once the height is saved."}
          </p>
        ) : groups.length === 0 ? (
          <p className="xs muted" style={{ margin: 0 }}>
            No wall tags were found printed on this plan{workflow?.status === "running" ? " yet; the analysis is still running" : ""}.
          </p>
        ) : (
          <ul className="hp-tags">
            {groups.map((group) => {
              const type = workflow?.wall_types.find((t) => t.tag === group.tag);
              const detail = [type?.category, type?.material, type?.thickness].filter(Boolean).join(" · ");
              return (
                <li key={group.tag}>
                  <button className="cls-btn" onClick={() => onLocate(group.walls[0])} title="Show the first mark on the plan">
                    <span className="swatch" style={{ background: "#16a34a" }} />
                    <span><b>{group.tag}</b>{detail ? <span className="muted xs"> — {detail}</span> : null}</span>
                    <span className="qty">{group.walls.length}×</span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      <TakeoffPanel takeoff={takeoff} hasHeight={!!saved} floorName={floorName} selectedId={selectedId}
        onRemoveRun={onRemoveRun} onSelectRun={onSelectRun} onShowMaterials={onShowMaterials} />
    </div>
  );
}
