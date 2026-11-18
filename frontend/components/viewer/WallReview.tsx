"use client";

import { formatFeet } from "@/lib/geometry";
import type { AiWallDecision, Classification, Point, WallVerdict } from "@/lib/types";

export interface DetectedWall {
  points: Point[];
  length_ft: number;
  thickness_in: number;
  tag: string;
  tag_at?: Point | null;
  classification_id: string | null;
  source?: "vector" | "raster";
  drawn_as?: string;
  stroke_pt?: number | null; // pen width of the faces, vector sheets
  reason?: "ladder" | "isolated" | "dashed"; // only on walls the cleanup removed
}

export interface WallCheckState {
  runId: string;
  status: "queued" | "running" | "done" | "failed" | "applied";
  error?: string | null;
  providers?: string[];
  models?: Record<string, string>;
  errors?: Record<string, string>;
  traced?: number; // tagged drywall walls traced by Gemini and checked by Claude
  traceNote?: string | null; // why tagged walls were not traced
}

export interface WallReviewState {
  runId: string;
  walls: DetectedWall[];
  assign: (string | null)[]; // classification per wall (from its tag), null = use default
  excluded: boolean[];
  defaultId: string | null;
  stats: Record<string, number | string>;
  notes?: string;
  check?: WallCheckState;
  ai?: (AiWallDecision | null)[]; // per wall, once the AI check is done
  rejected?: DetectedWall[]; // removed by the cleanup, can be added back
  restored?: boolean[]; // per rejected wall: the reviewer added it back
  showStyle?: string | null; // drawing style highlighted on the sheet
}

/** How a wall is drawn. On fit-outs new and existing walls often differ only in this (see the legend). */
export function wallStyle(w: DetectedWall): string {
  if (w.drawn_as === "filled") return "Solid fill";
  if (w.source === "raster" || w.stroke_pt == null) return "From the scan";
  return `${w.stroke_pt.toFixed(2)} pt pen`;
}

const REASON: Record<string, string> = {
  ladder: "Stair or hatch run",
  isolated: "Touches no other wall",
  dashed: "Dashed line",
};

const UNTAGGED = "__untagged__";

const VERDICT: Record<WallVerdict, { label: string; color: string }> = {
  wall: { label: "Wall, AI agrees", color: "#16a34a" },
  not_wall: { label: "Not a wall", color: "#6b7280" },
  not_drywall: { label: "Not drywall", color: "#6b7280" },
  review: { label: "Needs your review", color: "#d97706" },
};

/** Apply AI decisions to the review: skip what the models agree is not a wall, fill in wall types. */
export function applyAiDecisions(state: WallReviewState, decisions: AiWallDecision[]): WallReviewState {
  const ai: (AiWallDecision | null)[] = state.walls.map(() => null);
  decisions.forEach((d) => { if (d.index >= 0 && d.index < ai.length) ai[d.index] = d; });
  return {
    ...state,
    ai,
    excluded: state.excluded.map((x, i) => {
      const v = ai[i]?.verdict;
      return v === "not_wall" || v === "not_drywall" ? true : v === "wall" ? false : x;
    }),
    assign: state.assign.map((a, i) => a || ai[i]?.classification_id || null),
  };
}

/** Sidebar panel to review detected walls before they become takeoff. */
export default function WallReview({ state, classes, busy, aiProviders, onChange, onAccept, onDiscard, onCheck }: {
  state: WallReviewState;
  classes: Classification[];
  busy: boolean;
  aiProviders: string[];
  onChange: (s: WallReviewState) => void;
  onAccept: () => void;
  onDiscard: () => void;
  onCheck: () => void;
}) {
  const walls = classes.filter((c) => c.kind === "linear");
  const name = (id: string | null) => walls.find((c) => c.id === id)?.name || "Untagged";

  // Group by the wall type each wall is assigned to (by tag), untagged together.
  const groups = new Map<string, { n: number; lf: number; skipped: number }>();
  state.walls.forEach((w, i) => {
    const key = state.assign[i] || UNTAGGED;
    const g = groups.get(key) || { n: 0, lf: 0, skipped: 0 };
    if (state.excluded[i]) g.skipped += 1;
    else {
      g.n += 1;
      g.lf += w.length_ft;
    }
    groups.set(key, g);
  });

  const rejected = state.rejected || [];
  const restored = rejected.filter((_, i) => state.restored?.[i]);
  const kept = [...state.walls.filter((_, i) => !state.excluded[i]), ...restored];
  const keptLf = kept.reduce((s, w) => s + w.length_ft, 0);
  const untaggedKept = state.walls.some((_, i) => !state.excluded[i] && !state.assign[i])
    || restored.some((w) => !w.classification_id);
  const skippedCount = state.excluded.filter(Boolean).length;
  // All skipped is still worth saving: those become "not a wall" training labels.
  const canAccept = (kept.length > 0 || skippedCount > 0) && (!untaggedKept || !!state.defaultId);
  const raster = state.stats.source === "raster";

  const reassign = (from: string, to: string | null) =>
    onChange({ ...state, assign: state.assign.map((a) => ((a || UNTAGGED) === from ? to : a)) });
  const setRestored = (i: number, v: boolean) =>
    onChange({ ...state, restored: rejected.map((_, j) => (j === i ? v : !!state.restored?.[j])) });
  // Walls grouped by how they are drawn, longest first.
  const byStyle = new Map<string, { idx: number[]; lf: number; skipped: number }>();
  state.walls.forEach((w, i) => {
    const g = byStyle.get(wallStyle(w)) || { idx: [], lf: 0, skipped: 0 };
    g.idx.push(i);
    g.lf += w.length_ft;
    if (state.excluded[i]) g.skipped += 1;
    byStyle.set(wallStyle(w), g);
  });
  const styles = [...byStyle.entries()].sort((a, b) => b[1].lf - a[1].lf);
  const setStyleExcluded = (idx: number[], v: boolean) =>
    onChange({ ...state, excluded: state.excluded.map((x, j) => (idx.includes(j) ? v : x)) });
  const setExcluded = (i: number, v: boolean) =>
    onChange({ ...state, excluded: state.excluded.map((x, j) => (j === i ? v : x)) });

  const counts: Partial<Record<WallVerdict, number>> = {};
  state.ai?.forEach((d) => { if (d) counts[d.verdict] = (counts[d.verdict] || 0) + 1; });
  const toReview = (state.ai || []).map((d, i) => ({ d, i })).filter((x) => x.d?.verdict === "review");
  const checking = state.check && (state.check.status === "queued" || state.check.status === "running");

  return (
    <div>
      <h3 style={{ marginTop: 0 }}>Detected walls</h3>
      <div className="card" style={{ padding: 10, marginBottom: 10 }}>
        <div><strong>{kept.length}</strong> walls · <strong>{formatFeet(keptLf)}</strong> LF</div>
        <div className="small muted">
          {raster ? "Read from the scanned image" : `${Number(state.stats.lines || 0).toLocaleString()} lines read`}
          {" · "}{state.stats.ladder_removed || 0} stair/hatch runs skipped
          {state.stats.tagged ? ` · ${state.stats.tagged} tags matched` : ""}
        </div>
        {state.notes && <div className="small" style={{ color: "#b45309" }}>{state.notes}</div>}
      </div>

      <div className="card" style={{ padding: 10, marginBottom: 10 }}>
        <div className="row small" style={{ flexWrap: "wrap" }}>
          <strong style={{ flex: 1 }}>AI check</strong>
          {!state.check && aiProviders.length > 0 && (
            <button onClick={onCheck} disabled={busy}>Check with {aiProviders.map(cap).join(" + ")}</button>
          )}
        </div>
        {!state.check && aiProviders.length === 0 && (
          <div className="small muted">Add ANTHROPIC_API_KEY (and optionally GEMINI_API_KEY) to .env to let AI check each wall.</div>
        )}
        {!state.check && aiProviders.length > 0 && (
          <div className="small muted">Each model looks at the numbered walls and says: wall or not, drywall or not, which type, and why. Where they disagree, you decide.</div>
        )}
        {checking && <div className="small muted">Checking {state.walls.length} walls...</div>}
        {state.check?.status === "failed" && <div className="small error">{state.check.error || "AI check failed"}</div>}
        {state.ai && (
          <>
            <div className="small" style={{ marginTop: 4 }}>
              {(Object.keys(VERDICT) as WallVerdict[]).filter((v) => counts[v]).map((v) => (
                <div key={v}><span style={{ color: VERDICT[v].color }}>●</span> {VERDICT[v].label}: <strong>{counts[v]}</strong></div>
              ))}
            </div>
            {state.check?.models && (
              <div className="small muted">By {Object.values(state.check.models).join(" + ")}</div>
            )}
            {!!state.check?.traced && (
              <div className="small muted">{state.check.traced} tagged drywall wall{state.check.traced === 1 ? "" : "s"} traced end to end</div>
            )}
            {state.check?.traceNote && <div className="small muted">{state.check.traceNote}</div>}
            {state.check?.errors && Object.keys(state.check.errors).length > 0 && (
              <div className="small error">{Object.entries(state.check.errors).map(([p, e]) => `${cap(p)}: ${e}`).join(" ")}</div>
            )}
          </>
        )}
      </div>

      {toReview.length > 0 && (
        <div className="card" style={{ padding: 10, marginBottom: 10, borderColor: "#f59e0b" }}>
          <strong className="small">Needs your review ({toReview.length})</strong>
          <p className="small muted" style={{ margin: "2px 0 6px" }}>Orange walls on the drawing, numbered.</p>
          {toReview.slice(0, 40).map(({ d, i }) => (
            <div key={i} className="small" style={{ borderTop: "1px solid #eee", padding: "6px 0" }}>
              <div className="row">
                <strong style={{ flex: 1 }}>#{i} · {formatFeet(state.walls[i].length_ft)}</strong>
                <button className={!state.excluded[i] ? "active" : ""} onClick={() => setExcluded(i, false)}>Keep</button>
                <button className={state.excluded[i] ? "active" : ""} onClick={() => setExcluded(i, true)}>Skip</button>
              </div>
              <div style={{ color: "#b45309" }}>{d!.why}</div>
              {d!.votes.map((v) => (
                <div key={v.provider} className="muted">
                  {cap(v.provider)}: {v.is_wall ? (v.is_drywall ? "drywall wall" : "wall, not drywall") : "not a wall"}
                  {v.type_tag ? `, ${v.type_tag}` : ""} ({v.confidence}). {v.reason}
                </div>
              ))}
            </div>
          ))}
          {toReview.length > 40 && <div className="small muted">...and {toReview.length - 40} more on the drawing.</div>}
        </div>
      )}

      <p className="small muted" style={{ marginTop: 0 }}>
        Dashed lines on the drawing are the detected walls. Click one to skip it (grey), click again to keep it.
        Check doors, windows and stairs closely.
      </p>

      {styles.length > 1 && (
        <details className="card" style={{ padding: 10, marginBottom: 8 }}>
          <summary className="small"><strong>By drawing style ({styles.length})</strong></summary>
          <p className="small muted" style={{ margin: "4px 0 6px" }}>
            On fit-outs, new and existing walls are often drawn differently (pen weight, solid fill). Check the
            plan legend, then skip the styles that are existing work. Tip: box only the work area with Pick area
            before finding walls.
          </p>
          {styles.map(([style, g]) => (
            <div key={style} className="row small" style={{ borderTop: "1px solid #eee", padding: "4px 0", gap: 6 }}>
              <span style={{ flex: 1 }}>{style} · {g.idx.length} · {formatFeet(g.lf)}
                {g.skipped > 0 && <span className="muted"> · {g.skipped} skipped</span>}</span>
              <button className={state.showStyle === style ? "active" : ""} aria-pressed={state.showStyle === style}
                onClick={() => onChange({ ...state, showStyle: state.showStyle === style ? null : style })}>Show</button>
              <button onClick={() => setStyleExcluded(g.idx, g.skipped < g.idx.length)}>
                {g.skipped < g.idx.length ? "Skip all" : "Keep all"}
              </button>
            </div>
          ))}
        </details>
      )}

      {[...groups.entries()].map(([key, g]) => (
        <div key={key} className="card" style={{ padding: 10, marginBottom: 8 }}>
          <div className="row small">
            <span className="swatch" style={{ background: walls.find((c) => c.id === key)?.color || "#6b7280" }} />
            <strong style={{ flex: 1 }}>{key === UNTAGGED ? "No type yet" : name(key)}</strong>
            <span className="muted">{g.n} · {formatFeet(g.lf)}</span>
          </div>
          {g.skipped > 0 && <div className="small muted">{g.skipped} skipped</div>}
          {key === UNTAGGED ? (
            <label className="field" style={{ marginTop: 6 }}>
              Use wall type
              <select value={state.defaultId || ""} onChange={(e) => onChange({ ...state, defaultId: e.target.value || null })}>
                <option value="">Pick a wall type...</option>
                {walls.map((c) => <option key={c.id} value={c.id}>{c.name.slice(0, 60)}</option>)}
              </select>
            </label>
          ) : (
            <label className="field" style={{ marginTop: 6 }}>
              Change to
              <select value={key} onChange={(e) => reassign(key, e.target.value || null)}>
                {walls.map((c) => <option key={c.id} value={c.id}>{c.name.slice(0, 60)}</option>)}
                <option value="">Treat as untagged</option>
              </select>
            </label>
          )}
        </div>
      ))}

      {rejected.length > 0 && (
        <details className="card" style={{ padding: 10, marginBottom: 8 }}>
          <summary className="small"><strong>Removed by cleanup ({rejected.length})</strong>
            {restored.length > 0 && <span className="muted"> · {restored.length} added back</span>}</summary>
          <p className="small muted" style={{ margin: "4px 0 6px" }}>
            The cleanup dropped these as stairs, hatching, dashed lines or stray pieces. Add back any that are real walls.
          </p>
          {rejected.slice(0, 200).map((w, i) => (
            <div key={i} className="row small" style={{ borderTop: "1px solid #eee", padding: "4px 0" }}>
              <span style={{ flex: 1 }}>{REASON[w.reason || ""] || w.reason} · {formatFeet(w.length_ft)}</span>
              <button className={state.restored?.[i] ? "active" : ""} aria-pressed={!!state.restored?.[i]}
                onClick={() => setRestored(i, !state.restored?.[i])}>
                {state.restored?.[i] ? "Added back" : "Add back"}
              </button>
            </div>
          ))}
          {rejected.length > 200 && <div className="small muted">...and {rejected.length - 200} more.</div>}
        </details>
      )}

      <div className="row" style={{ marginTop: 12, flexWrap: "wrap" }}>
        <button className="primary" disabled={!canAccept || busy || !!checking} onClick={onAccept}>
          {busy ? "Saving..." : kept.length ? `Add ${kept.length} walls` : `Save ${skippedCount} as not walls`}
        </button>
        <button onClick={() => onChange({ ...state, excluded: state.excluded.map(() => false) })}>Keep all</button>
        <button className="ghost danger" onClick={onDiscard}>Discard</button>
      </div>
      {untaggedKept && !state.defaultId && <p className="small error">Pick a wall type for the untagged walls.</p>}
    </div>
  );
}

function cap(s: string) {
  return s.charAt(0).toUpperCase() + s.slice(1);
}
